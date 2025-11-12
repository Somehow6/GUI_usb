"""
FT2232H Device Interface for Python

This module provides a Python interface to the FT2232H device through
the C wrapper library using ctypes.
"""

import ctypes
from ctypes import c_void_p, c_char_p, c_int, c_uint8, c_uint16, c_uint64, POINTER
import numpy as np
import platform
import os


# Determine library name based on platform
if platform.system() == 'Windows':
    LIB_NAME = 'ft2232_wrapper.dll'
elif platform.system() == 'Darwin':
    LIB_NAME = 'libft2232_wrapper.dylib'
else:
    LIB_NAME = 'libft2232_wrapper.so'


class FT2232Device:
    """
    Python wrapper for FT2232H device.
    
    This class provides high-level access to the FT2232H device through
    the C wrapper library. Receives 12-bit ADC samples as uint16.
    """
    
    @staticmethod
    def get_device_list():
        """
        Get list of all FT2232H devices.
        
        Returns:
            List of dicts: [{'index': 0, 'serial': 'FT123', 'description': '...'}]
        """
        # Determine library name
        script_dir = os.path.dirname(os.path.abspath(__file__))
        lib_path = os.path.join(script_dir, LIB_NAME)
        
        try:
            lib = ctypes.CDLL(lib_path)
        except OSError as e:
            raise RuntimeError(f"Failed to load wrapper library '{lib_path}': {e}")
        
        # Define function signatures
        lib.ft_get_device_count.restype = c_int
        lib.ft_get_device_info.argtypes = [c_int, c_char_p, c_int, c_char_p, c_int]
        lib.ft_get_device_info.restype = c_int
        
        # Get device count
        count = lib.ft_get_device_count()
        devices = []
        
        # Get info for each device
        for i in range(count):
            serial = ctypes.create_string_buffer(64)
            desc = ctypes.create_string_buffer(64)
            
            if lib.ft_get_device_info(i, serial, 64, desc, 64) == 0:
                devices.append({
                    'index': i,
                    'serial': serial.value.decode('utf-8', errors='ignore'),
                    'description': desc.value.decode('utf-8', errors='ignore')
                })
        
        return devices
    
    def __init__(self, serial_number="", lib_path=None):
        """
        Initialize FT2232H device.
        
        Args:
            serial_number: Device serial number (empty string for first device)
            lib_path: Path to wrapper library (auto-detect if None)
        """
        # Load library
        if lib_path is None:
            # Try to find library in current directory
            script_dir = os.path.dirname(os.path.abspath(__file__))
            lib_path = os.path.join(script_dir, LIB_NAME)
        
        try:
            self.lib = ctypes.CDLL(lib_path)
        except OSError as e:
            raise RuntimeError(f"Failed to load wrapper library '{lib_path}': {e}\n"
                             f"Make sure to compile the C wrapper first using build_wrapper script.")
        
        # Define function signatures
        self._define_functions()
        
        # Open device (C layer now handles all bytes without filtering)
        serial_bytes = serial_number.encode('utf-8') if serial_number else None
        print(f"[DEBUG] ft2232_device: Opening device, all bytes will be streamed")
        self.handle = self.lib.ft_open_device(serial_bytes)
        
        if not self.handle:
            raise RuntimeError("Failed to open FT2232H device. "
                             "Check USB connection and FTDI drivers.")
        
        print(f"FT2232H device opened successfully")
    
    def _define_functions(self):
        """Define ctypes function signatures"""
        
        # ft_open_device
        self.lib.ft_open_device.argtypes = [c_char_p]
        self.lib.ft_open_device.restype = c_void_p
        
        # ft_close_device
        self.lib.ft_close_device.argtypes = [c_void_p]
        self.lib.ft_close_device.restype = None
        
        # ft_poll_device
        self.lib.ft_poll_device.argtypes = [c_void_p]
        self.lib.ft_poll_device.restype = c_int
        
        # ft_read_samples - now returns uint16_t samples
        self.lib.ft_read_samples.argtypes = [c_void_p, POINTER(c_uint16), c_int]
        self.lib.ft_read_samples.restype = c_int
        
        # ft_samples_available
        self.lib.ft_samples_available.argtypes = [c_void_p]
        self.lib.ft_samples_available.restype = c_int
        
        # ft_write_data - simplified write
        self.lib.ft_write_data.argtypes = [c_void_p, POINTER(c_uint8), c_int]
        self.lib.ft_write_data.restype = c_int
        
        # ft_send_command
        self.lib.ft_send_command.argtypes = [c_void_p, c_uint8]
        self.lib.ft_send_command.restype = c_int
        
        # ft_get_stats - simplified signature (no sync_losses)
        self.lib.ft_get_stats.argtypes = [c_void_p, POINTER(c_uint64), POINTER(c_uint64)]
        self.lib.ft_get_stats.restype = None
        
        # ft_clear_buffer
        self.lib.ft_clear_buffer.argtypes = [c_void_p]
        self.lib.ft_clear_buffer.restype = None
    
    def __del__(self):
        """Cleanup when object is destroyed"""
        self.close()
    
    def close(self):
        """Close device and free resources"""
        if hasattr(self, 'handle') and self.handle:
            self.lib.ft_close_device(self.handle)
            self.handle = None
    
    def poll(self):
        """
        Poll USB for new data and parse ADC stream with sync detection.
        
        Returns:
            Number of bytes read from USB
        """
        return self.lib.ft_poll_device(self.handle)
    
    def read_samples(self, max_samples=8192):
        """
        Read 12-bit ADC samples from internal ring buffer.
        
        Args:
            max_samples: Maximum number of samples to read
            
        Returns:
            NumPy array of uint16 samples (12-bit ADC values, 0-4095)
        """
        buffer = np.zeros(max_samples, dtype=np.uint16)
        samples_read = self.lib.ft_read_samples(
            self.handle,
            buffer.ctypes.data_as(POINTER(c_uint16)),
            max_samples
        )
        
        if samples_read > 0:
            return buffer[:samples_read]
        else:
            return np.array([], dtype=np.uint16)
    
    def samples_available(self):
        """
        Get number of samples available in buffer.
        
        Returns:
            Number of samples
        """
        return self.lib.ft_samples_available(self.handle)
    
    def write_data(self, data):
        """
        Send raw data to device (no framing).
        
        Args:
            data: List or array of bytes
            
        Returns:
            Number of bytes sent, or -1 on error
        """
        data_arr = np.asarray(data, dtype=np.uint8)
        return self.lib.ft_write_data(
            self.handle,
            data_arr.ctypes.data_as(POINTER(c_uint8)),
            len(data_arr)
        )
    
    def send_command(self, cmd):
        """
        Send a single command byte.
        
        Args:
            cmd: Command byte (0-255)
            
        Returns:
            Number of bytes sent, or -1 on error
        """
        return self.lib.ft_send_command(self.handle, cmd)
    
    def get_statistics(self):
        """
        Get device statistics.
        
        Returns:
            Dict with keys: rx_samples, bytes_received
        """
        rx_samples = c_uint64()
        bytes_rx = c_uint64()
        
        self.lib.ft_get_stats(
            self.handle,
            ctypes.byref(rx_samples),
            ctypes.byref(bytes_rx)
        )
        
        return {
            'rx_samples': rx_samples.value,
            'bytes_received': bytes_rx.value
        }
    
    def clear_buffer(self):
        """Clear internal ring buffer"""
        self.lib.ft_clear_buffer(self.handle)
    
    def adc_to_voltage(self, adc_values, vmin=-5.0, vmax=5.0):
        """
        Convert 12-bit ADC values to voltages.
        
        Args:
            adc_values: NumPy array of uint16 ADC values (0-4095)
            vmin: Minimum voltage (default -5.0V)
            vmax: Maximum voltage (default +5.0V)
            
        Returns:
            NumPy array of voltages
        """
        voltage_range = vmax - vmin
        return (adc_values / 4095.0) * voltage_range + vmin


# Simple test
if __name__ == '__main__':
    import time
    
    print("Testing FT2232H device interface...")
    print("Looking for devices...")
    
    devices = FT2232Device.get_device_list()
    if not devices:
        print("No FT2232H devices found!")
        exit(1)
    
    print(f"Found {len(devices)} device(s):")
    for dev in devices:
        print(f"  {dev['serial']} - {dev['description']}")
    
    try:
        # Open first device
        device = FT2232Device(devices[0]['serial'])
        
        # Poll and read for a few seconds
        print("\nPolling for 12-bit ADC data (5 seconds)...")
        for i in range(50):
            device.poll()
            samples = device.read_samples()
            if len(samples) > 0:
                voltages = device.adc_to_voltage(samples[:10])
                print(f"Received {len(samples)} samples. First 10 ADC values: {samples[:10]}")
                print(f"  As voltages: {voltages}")
            time.sleep(0.1)
        
        # Show statistics
        stats = device.get_statistics()
        print(f"\nStatistics:")
        print(f"  RX samples: {stats['rx_samples']}")
        print(f"  Sync losses: {stats['sync_losses']}")
        print(f"  Bytes received: {stats['bytes_received']}")
        
        # Close
        device.close()
        print("\nTest complete!")
        
    except Exception as e:
        print(f"Error: {e}")
        import traceback
        traceback.print_exc()

