/**
 * FT2232H Wrapper Library for Python
 * 
 * This C library wraps the FTDI D2XX API and provides a simple interface
 * for Python through ctypes. It handles USB I/O, frame parsing, and buffering.
 * 
 * Features dedicated high-priority read thread for continuous USB polling.
 */

#include "ftd2xx.h"
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

#ifdef _WIN32
    #include <windows.h>
    #include <process.h>
#else
    #include <pthread.h>
    #include <unistd.h>
#endif

// Ring buffer size (8MB) - stores uint16_t ADC samples
// Increased to handle Python GIL delays and processing overhead
#define RING_SIZE (1 << 22)  // 4M samples = 8MB
#define RING_MASK (RING_SIZE - 1)

// Read buffer size
#define READ_CHUNK (128 * 1024)

// Debug mode: set to 0 to disable real-time diagnostics for maximum performance
// When disabled, parse_byte becomes extremely fast (just stores data)
#define ENABLE_REALTIME_DIAGNOSTICS 0

// Export macro for cross-platform
#ifdef _WIN32
    #define EXPORT __declspec(dllexport)
#else
    #define EXPORT __attribute__((visibility("default")))
#endif

/**
 * Device structure to hold all state
 */
typedef struct {
    FT_HANDLE handle;
    uint16_t* ring_buffer;  // Stores 12-bit ADC samples as uint16_t
    volatile size_t head;
    volatile size_t tail;
    volatile int is_running;
    
    // Dual-thread pipelined reading for maximum throughput
#ifdef _WIN32
    HANDLE read_thread1;
    HANDLE read_thread2;
    CRITICAL_SECTION buffer_lock;  // Protect ring buffer access
#else
    pthread_t read_thread1;
    pthread_t read_thread2;
    pthread_mutex_t buffer_lock;
#endif
    
    // Statistics
    volatile uint64_t samples_received;
    volatile uint64_t bytes_received;
} FTDevice;

/**
 * Forward declarations
 */
#ifdef _WIN32
static unsigned int __stdcall usb_read_thread(void* arg);
#else
static void* usb_read_thread(void* arg);
#endif

/**
 * Push ADC sample to ring buffer
 */
static void ring_push_sample(FTDevice* dev, uint16_t sample) {
    size_t h = dev->head;
    size_t t = dev->tail;
    
    // Check if buffer is full
    if ((h - t) >= RING_SIZE) {
        // Overwrite oldest data
        dev->tail = t + 1;
    }
    
    dev->ring_buffer[h & RING_MASK] = sample;
    dev->head = h + 1;
}

/**
 * Open FT2232H device
 * @param serial_number Device serial number (NULL for first available)
 */
EXPORT FTDevice* ft_open_device(const char* serial_number) {
    printf("[DEBUG] ft_open_device called\n");
    
    FTDevice* dev = (FTDevice*)calloc(1, sizeof(FTDevice));
    if (!dev) {
        printf("Failed to allocate device structure\n");
        return NULL;
    }
    
    FT_STATUS status;
    
    // Open device
    if (serial_number && strlen(serial_number) > 0) {
        status = FT_OpenEx((void*)serial_number, FT_OPEN_BY_SERIAL_NUMBER, &dev->handle);
    } else {
        status = FT_Open(0, &dev->handle);
    }
    
    if (status != FT_OK) {
        printf("Failed to open FT2232H device: status=%d\n", status);
        free(dev);
        return NULL;
    }
    
    /* ATK FUSB-compatible configuration for 30MB/s+ throughput */
    FT_SetBitMode(dev->handle, 0xFF, 0x40);  // Sync FIFO mode
    
    /* Critical: Set LatencyTimer to 0 or 1 for absolute minimum latency */
    FT_SetLatencyTimer(dev->handle, 1);  // 1ms minimum
    
    /* NO flow control - let data flow freely */
    FT_SetFlowControl(dev->handle, FT_FLOW_NONE, 0, 0);
    
    FT_Purge(dev->handle, FT_PURGE_RX | FT_PURGE_TX);
    
    /* Non-blocking reads - critical for dual-thread */
    FT_SetTimeouts(dev->handle, 0, 0);
    
    /* Large USB buffer (64KB) to allow driver to batch transfers efficiently
     * Contrary to intuition, LARGER buffer may help at extreme speeds */
    FT_SetUSBParameters(dev->handle, 65536, 65536);
    
    /* Disable special character checking */
    FT_SetChars(dev->handle, 0, 0, 0, 0);
    
    /* Try to set deadman timeout to disabled */
    FT_SetDeadmanTimeout(dev->handle, 0);
    
    // Allocate ring buffer (stores uint16_t samples)
    dev->ring_buffer = (uint16_t*)malloc(RING_SIZE * sizeof(uint16_t));
    if (!dev->ring_buffer) {
        printf("Failed to allocate ring buffer\n");
        FT_Close(dev->handle);
        free(dev);
        return NULL;
    }
    
    dev->is_running = 1;
    
    /* Initialize buffer lock for dual-thread access */
#ifdef _WIN32
    InitializeCriticalSection(&dev->buffer_lock);
#else
    pthread_mutex_init(&dev->buffer_lock, NULL);
#endif
    
    printf("FT2232H device opened successfully - streaming all bytes to ring buffer\n");
    
    /* Start TWO high-priority read threads for parallel reading */
#ifdef _WIN32
    dev->read_thread1 = (HANDLE)_beginthreadex(NULL, 0, usb_read_thread, dev, 0, NULL);
    if (dev->read_thread1 == 0) {
        printf("Failed to create read thread 1\n");
        FT_Close(dev->handle);
        free(dev->ring_buffer);
        free(dev);
        return NULL;
    }
    
    dev->read_thread2 = (HANDLE)_beginthreadex(NULL, 0, usb_read_thread, dev, 0, NULL);
    if (dev->read_thread2 == 0) {
        printf("Failed to create read thread 2\n");
        dev->is_running = 0;
        WaitForSingleObject(dev->read_thread1, 2000);
        CloseHandle(dev->read_thread1);
        FT_Close(dev->handle);
        free(dev->ring_buffer);
        free(dev);
        return NULL;
    }
    printf("Dual-thread reading initialized (2x parallel FT_Read)\n");
#else
    if (pthread_create(&dev->read_thread1, NULL, usb_read_thread, dev) != 0) {
        printf("Failed to create read thread 1\n");
        FT_Close(dev->handle);
        free(dev->ring_buffer);
        free(dev);
        return NULL;
    }
    
    if (pthread_create(&dev->read_thread2, NULL, usb_read_thread, dev) != 0) {
        printf("Failed to create read thread 2\n");
        dev->is_running = 0;
        pthread_join(dev->read_thread1, NULL);
        FT_Close(dev->handle);
        free(dev->ring_buffer);
        free(dev);
        return NULL;
    }
    printf("Dual-thread reading initialized (2x parallel FT_Read)\n");
#endif
    
    return dev;
}

/**
 * Close device and free resources
 */
EXPORT void ft_close_device(FTDevice* dev) {
    if (!dev) return;
    
    /* Signal thread to stop */
    dev->is_running = 0;
    
    /* Wait for BOTH read threads to finish */
#ifdef _WIN32
    if (dev->read_thread1) {
        WaitForSingleObject(dev->read_thread1, 2000);
        CloseHandle(dev->read_thread1);
    }
    if (dev->read_thread2) {
        WaitForSingleObject(dev->read_thread2, 2000);
        CloseHandle(dev->read_thread2);
    }
    DeleteCriticalSection(&dev->buffer_lock);
#else
    if (dev->read_thread1) {
        pthread_join(dev->read_thread1, NULL);
    }
    if (dev->read_thread2) {
        pthread_join(dev->read_thread2, NULL);
    }
    pthread_mutex_destroy(&dev->buffer_lock);
#endif
    
    if (dev->handle) {
        FT_Close(dev->handle);
    }
    
    if (dev->ring_buffer) {
        free(dev->ring_buffer);
    }
    
    printf("Device closed. Stats - RX samples: %llu, Bytes: %llu\n",
           (unsigned long long)dev->samples_received, 
           (unsigned long long)dev->bytes_received);
    
    free(dev);
}

/**
 * Dedicated high-priority USB read thread
 * Continuously reads from USB and writes to ring buffer
 */
#ifdef _WIN32
static unsigned int __stdcall usb_read_thread(void* arg) {
#else
static void* usb_read_thread(void* arg) {
#endif
    FTDevice* dev = (FTDevice*)arg;
    
    /* Set thread priority to highest */
#ifdef _WIN32
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL);
#else
    struct sched_param param;
    param.sched_priority = sched_get_priority_max(SCHED_FIFO);
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &param);
#endif
    
    printf("USB read thread started with high priority\n");
    
    /* Allocate read buffer */
    uint8_t* temp_buf = (uint8_t*)malloc(READ_CHUNK);
    if (!temp_buf) {
        printf("Failed to allocate read buffer in thread\n");
        return 0;
    }
    
    /* Dual-thread with 8KB reads - balance between latency and efficiency
     * At 30MB/s, 8KB fills in ~267 microseconds
     * Two threads = effective poll rate ~133us
     */
    const DWORD OPTIMAL_READ_SIZE = 8192;  /* 8KB per read */
    uint8_t* current_buf = temp_buf;
    
    while (dev->is_running) {
        
        DWORD bytes_read = 0;
        
        /* Read 8KB chunks with dual-thread parallelism */
        FT_STATUS status = FT_Read(dev->handle, current_buf, OPTIMAL_READ_SIZE, &bytes_read);
        
        if (status == FT_OK && bytes_read > 0) {
            /* Thread-safe buffer write with critical section */
#ifdef _WIN32
            EnterCriticalSection(&dev->buffer_lock);
#else
            pthread_mutex_lock(&dev->buffer_lock);
#endif
            
            /* Direct batch copy to ring buffer - all bytes pushed without filtering */
            size_t h = dev->head;
            for (DWORD i = 0; i < bytes_read; i++) {
                if ((h - dev->tail) >= RING_SIZE) {
                    dev->tail = dev->tail + 1;
                }
                dev->ring_buffer[h & RING_MASK] = (uint16_t)current_buf[i];
                h++;
            }
            dev->head = h;
            dev->samples_received += bytes_read;
            dev->bytes_received += bytes_read;
            
#ifdef _WIN32
            LeaveCriticalSection(&dev->buffer_lock);
#else
            pthread_mutex_unlock(&dev->buffer_lock);
#endif
        }
    }
    
    free(temp_buf);
    printf("USB read thread stopped\n");
    
#ifdef _WIN32
    return 0;
#else
    return NULL;
#endif
}

/* parse_byte function removed - all bytes now pushed directly in usb_read_thread */

/**
 * Legacy poll function - now obsolete (read thread does this automatically)
 * Kept for backward compatibility, always returns 0
 */
EXPORT int ft_poll_device(FTDevice* dev) {
    /* Read thread handles all USB polling automatically */
    return 0;
}

/**
 * Read ADC samples from ring buffer (returns uint16_t samples)
 */
EXPORT int ft_read_samples(FTDevice* dev, uint16_t* out_buffer, int max_samples) {
    if (!dev || !out_buffer || max_samples <= 0) return -1;
    
    size_t h = dev->head;
    size_t t = dev->tail;
    size_t available = h - t;
    
    if (available == 0) return 0;
    
    size_t to_read = (available > (size_t)max_samples) ? (size_t)max_samples : available;
    
#if ENABLE_REALTIME_DIAGNOSTICS
    // Debug: log every 32768-sample read
    static uint64_t total_read = 0;
    if (to_read >= 32768 || (total_read % 32768 < 100 && to_read > 0)) {
        printf("[READ] head=%llu tail=%llu available=%llu to_read=%llu total_so_far=%llu\n",
               (unsigned long long)h, (unsigned long long)t, 
               (unsigned long long)available, (unsigned long long)to_read,
               (unsigned long long)total_read);
    }
    total_read += to_read;
#endif
    
    for (size_t i = 0; i < to_read; i++) {
        out_buffer[i] = dev->ring_buffer[(t + i) & RING_MASK];
    }
    
    dev->tail = t + to_read;
    return (int)to_read;
}

/**
 * Get number of samples available in buffer
 */
EXPORT int ft_samples_available(FTDevice* dev) {
    if (!dev) return 0;
    return (int)(dev->head - dev->tail);
}

/**
 * Write raw data to device (simplified, no framing)
 */
EXPORT int ft_write_data(FTDevice* dev, const uint8_t* data, int len) {
    if (!dev || !data || len <= 0) return -1;
    
    DWORD written = 0;
    FT_STATUS status = FT_Write(dev->handle, (void*)data, (DWORD)len, &written);
    
    if (status == FT_OK) {
        return (int)written;
    }
    
    return -1;
}

/**
 * Get device statistics
 */
EXPORT void ft_get_stats(FTDevice* dev, uint64_t* rx_samples, uint64_t* bytes_rx) {
    if (!dev) return;
    if (rx_samples) *rx_samples = dev->samples_received;
    if (bytes_rx) *bytes_rx = dev->bytes_received;
}

/**
 * Clear ring buffer
 */
EXPORT void ft_clear_buffer(FTDevice* dev) {
    if (!dev) return;
    dev->head = 0;
    dev->tail = 0;
}

/**
 * Send command bytes (simplified - no framing protocol)
 * These are example commands - adjust based on your FPGA requirements
 */
EXPORT int ft_send_command(FTDevice* dev, uint8_t cmd) {
    return ft_write_data(dev, &cmd, 1);
}

/**
 * Get number of FTDI devices
 */
EXPORT int ft_get_device_count(void) {
    DWORD num_devs = 0;
    FT_STATUS status = FT_CreateDeviceInfoList(&num_devs);
    return (status == FT_OK) ? (int)num_devs : 0;
}

/**
 * Get device information by index
 */
EXPORT int ft_get_device_info(int index, char* serial, int serial_len, 
                               char* description, int desc_len) {
    DWORD num_devs = 0;
    FT_STATUS status = FT_CreateDeviceInfoList(&num_devs);
    
    if (status != FT_OK || index >= (int)num_devs || index < 0) {
        return -1;
    }
    
    FT_DEVICE_LIST_INFO_NODE* dev_info = 
        (FT_DEVICE_LIST_INFO_NODE*)calloc(num_devs, sizeof(FT_DEVICE_LIST_INFO_NODE));
    
    if (!dev_info) {
        return -1;
    }
    
    status = FT_GetDeviceInfoList(dev_info, &num_devs);
    
    if (status == FT_OK && index < (int)num_devs) {
        strncpy(serial, dev_info[index].SerialNumber, serial_len - 1);
        serial[serial_len - 1] = '\0';
        strncpy(description, dev_info[index].Description, desc_len - 1);
        description[desc_len - 1] = '\0';
        free(dev_info);
        return 0;
    }
    
    free(dev_info);
    return -1;
}

