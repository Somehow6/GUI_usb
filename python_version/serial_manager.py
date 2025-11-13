"""
Serial Manager for FPGA UART Communication

This module provides serial port management, UART command framing,
CRC8 calculation, and response parsing for FPGA communication.
"""

import serial
import serial.tools.list_ports
import threading
import time
from PyQt5 import QtCore


class SerialManager(QtCore.QObject):
    """
    Serial port manager for FPGA UART communication
    
    Protocol:
    - Command frame: [0x55][cmd][param[3:0]][crc8][0xAA] (8 bytes)
    - Response frame: [0x55][cmd][data[3:0]][crc8][0xAA] (8 bytes)
    - CRC8: Polynomial 0x07, initial 0x00, covers bytes 1-5
    """
    
    # Signals
    command_sent = QtCore.pyqtSignal(int, int)  # (cmd_code, param)
    response_received = QtCore.pyqtSignal(int, dict)  # (cmd_code, data_dict)
    test_done_received = QtCore.pyqtSignal(int)  # (sample_count)
    connection_changed = QtCore.pyqtSignal(bool)  # (is_connected)
    error_occurred = QtCore.pyqtSignal(str)  # (error_msg)
    raw_data_received = QtCore.pyqtSignal(str)  # (hex_string)
    
    # Command codes (must match FPGA uart_command_parser.v)
    CMD_ECHO_TEST = 0x01
    CMD_START_TEST = 0x02
    CMD_SET_FREQUENCY = 0x10
    CMD_SET_FILTER = 0x11
    CMD_SET_DATA_MODE = 0x12
    
    # Frame markers
    FRAME_START_BYTE = 0x55
    FRAME_END_BYTE = 0xAA
    FRAME_LENGTH = 8
    
    def __init__(self):
        super().__init__()
        self.serial_port = None
        self.is_connected = False
        self.receive_thread = None
        self.stop_thread = False
        
    @staticmethod
    def list_ports():
        """
        List all available serial ports
        
        Returns:
            List of tuples: [(port_name, description), ...]
        """
        ports = serial.tools.list_ports.comports()
        return [(port.device, port.description) for port in ports]
    
    def connect(self, port, baudrate=115200):
        """
        Connect to serial port
        
        Args:
            port: Serial port name (e.g., 'COM3', '/dev/ttyUSB0')
            baudrate: Baud rate (default 115200)
            
        Returns:
            True if successful, False otherwise
        """
        if self.is_connected:
            self.disconnect()
        
        try:
            self.serial_port = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.1,  # 100ms read timeout
                write_timeout=1.0
            )
            
            self.is_connected = True
            self.stop_thread = False
            
            # Start receive thread
            self.receive_thread = threading.Thread(
                target=self._receive_thread_func,
                daemon=True
            )
            self.receive_thread.start()
            
            self.connection_changed.emit(True)
            print(f"[Serial] Connected to {port} at {baudrate} bps")
            return True
            
        except Exception as e:
            error_msg = f"Failed to connect to {port}: {e}"
            self.error_occurred.emit(error_msg)
            print(f"[Serial] {error_msg}")
            return False
    
    def disconnect(self):
        """Disconnect from serial port"""
        if not self.is_connected:
            return
        
        # Stop receive thread
        self.stop_thread = True
        if self.receive_thread and self.receive_thread.is_alive():
            self.receive_thread.join(timeout=2.0)
        
        # Close port
        if self.serial_port and self.serial_port.is_open:
            self.serial_port.close()
        
        self.is_connected = False
        self.serial_port = None
        self.connection_changed.emit(False)
        print("[Serial] Disconnected")
    
    def send_command(self, cmd_code, param=0):
        """
        Send UART command to FPGA
        
        Args:
            cmd_code: Command code (1 byte)
            param: Parameter (32-bit integer)
            
        Returns:
            True if successful, False otherwise
        """
        if not self.is_connected or not self.serial_port:
            self.error_occurred.emit("Serial port not connected")
            return False
        
        try:
            # Build frame: [0x55][cmd][param[31:24]][param[23:16]][param[15:8]][param[7:0]][crc8][0xAA]
            frame = bytearray([
                self.FRAME_START_BYTE,
                cmd_code & 0xFF,
                (param >> 24) & 0xFF,
                (param >> 16) & 0xFF,
                (param >> 8) & 0xFF,
                param & 0xFF,
                0x00,  # CRC placeholder
                self.FRAME_END_BYTE
            ])
            
            # Calculate CRC8 for bytes 1-5 (cmd + param)
            crc_data = frame[1:6]
            frame[6] = self._calculate_crc8(crc_data)
            
            # Send frame
            self.serial_port.write(frame)
            self.serial_port.flush()
            
            # Emit signal
            self.command_sent.emit(cmd_code, param)
            
            hex_str = ' '.join([f'{b:02X}' for b in frame])
            print(f"[Serial] TX: {hex_str}")
            
            return True
            
        except Exception as e:
            error_msg = f"Failed to send command: {e}"
            self.error_occurred.emit(error_msg)
            print(f"[Serial] {error_msg}")
            return False
    
    def _calculate_crc8(self, data):
        """
        Calculate CRC8 checksum
        
        Polynomial: 0x07
        Initial value: 0x00
        
        Args:
            data: Byte array to calculate CRC for
            
        Returns:
            CRC8 value (0-255)
        """
        crc = 0x00
        for byte in data:
            crc ^= byte
            for _ in range(8):
                if crc & 0x80:
                    crc = (crc << 1) ^ 0x07
                else:
                    crc = crc << 1
                crc &= 0xFF
        return crc
    
    def _receive_thread_func(self):
        """
        Background thread for receiving UART responses
        
        Continuously reads from serial port and parses response frames
        """
        print("[Serial] Receive thread started")
        
        buffer = bytearray()
        
        while not self.stop_thread and self.is_connected:
            try:
                # Read available bytes
                if self.serial_port and self.serial_port.in_waiting > 0:
                    data = self.serial_port.read(self.serial_port.in_waiting)
                    buffer.extend(data)
                    
                    # Try to parse frames
                    while len(buffer) >= self.FRAME_LENGTH:
                        # Look for frame start
                        start_idx = buffer.find(self.FRAME_START_BYTE)
                        
                        if start_idx == -1:
                            # No start byte found, clear buffer
                            buffer.clear()
                            break
                        
                        # Remove bytes before start
                        if start_idx > 0:
                            buffer = buffer[start_idx:]
                        
                        # Check if we have a complete frame
                        if len(buffer) < self.FRAME_LENGTH:
                            break
                        
                        # Extract potential frame
                        frame = buffer[:self.FRAME_LENGTH]
                        
                        # Validate frame
                        if frame[7] == self.FRAME_END_BYTE:
                            # Verify CRC
                            crc_data = frame[1:6]
                            calculated_crc = self._calculate_crc8(crc_data)
                            received_crc = frame[6]
                            
                            if calculated_crc == received_crc:
                                # Valid frame, parse it
                                self._parse_frame(frame)
                            else:
                                print(f"[Serial] CRC mismatch: calculated={calculated_crc:02X}, received={received_crc:02X}")
                            
                            # Remove parsed frame from buffer
                            buffer = buffer[self.FRAME_LENGTH:]
                        else:
                            # Invalid frame end, skip first byte and continue
                            buffer = buffer[1:]
                
                # Small sleep to prevent busy waiting
                time.sleep(0.01)
                
            except Exception as e:
                if self.is_connected:
                    print(f"[Serial] Receive error: {e}")
                    self.error_occurred.emit(f"Receive error: {e}")
        
        print("[Serial] Receive thread stopped")
    
    def _parse_frame(self, frame):
        """
        Parse received response frame
        
        Args:
            frame: 8-byte frame [0x55][cmd][data[3:0]][crc8][0xAA]
        """
        cmd_code = frame[1]
        data_bytes = frame[2:6]
        
        # Reconstruct 32-bit value
        data_value = (data_bytes[0] << 24) | (data_bytes[1] << 16) | \
                     (data_bytes[2] << 8) | data_bytes[3]
        
        hex_str = ' '.join([f'{b:02X}' for b in frame])
        print(f"[Serial] RX: {hex_str}")
        
        # Emit raw data signal
        self.raw_data_received.emit(hex_str)
        
        # Parse specific command responses
        if cmd_code == self.CMD_START_TEST:
            # TEST_DONE response: data_value is sample count
            print(f"[Serial] TEST_DONE received: {data_value} samples")
            self.test_done_received.emit(data_value)
        
        # Emit general response signal
        response_data = {
            'value': data_value,
            'bytes': list(data_bytes),
            'hex': hex_str
        }
        self.response_received.emit(cmd_code, response_data)
    
    # Convenience methods for specific commands
    
    def send_echo_test(self, test_value=0x12345678):
        """Send ECHO_TEST command"""
        return self.send_command(self.CMD_ECHO_TEST, test_value)
    
    def send_start_test(self):
        """Send START_TEST command"""
        return self.send_command(self.CMD_START_TEST, 0)
    
    def send_set_frequency(self, addr_step):
        """
        Send SET_FREQUENCY command
        
        Args:
            addr_step: Frequency step value (16-bit, 1-65535)
        """
        addr_step = max(1, min(65535, addr_step))  # Clamp to valid range
        return self.send_command(self.CMD_SET_FREQUENCY, addr_step)
    
    def send_set_filter(self, level):
        """
        Send SET_FILTER command
        
        Args:
            level: Filter level (0-9)
        """
        level = max(0, min(9, level))  # Clamp to 0-9
        return self.send_command(self.CMD_SET_FILTER, level)
    
    def send_set_data_mode(self, mode):
        """
        Send SET_DATA_MODE command
        
        Args:
            mode: Data mode (0=ADC, 1=Phase)
        """
        mode = 1 if mode else 0
        return self.send_command(self.CMD_SET_DATA_MODE, mode)


# Test code
if __name__ == '__main__':
    import sys
    from PyQt5.QtWidgets import QApplication
    
    app = QApplication(sys.argv)
    
    manager = SerialManager()
    
    # List available ports
    ports = manager.list_ports()
    print("Available ports:")
    for port, desc in ports:
        print(f"  {port}: {desc}")
    
    # Example signal connections
    manager.command_sent.connect(
        lambda cmd, param: print(f"Command sent: 0x{cmd:02X}, param=0x{param:08X}")
    )
    manager.test_done_received.connect(
        lambda count: print(f"Test done: {count} samples")
    )
    manager.error_occurred.connect(
        lambda msg: print(f"Error: {msg}")
    )
    
    print("\nSerial Manager ready")

