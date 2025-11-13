"""
Serial Control Widget for FPGA UART Communication

This module provides the GUI control panel for serial port
communication with FPGA, including connection management,
preset commands, custom commands, and receive log display.
"""

from PyQt5 import QtWidgets, QtCore, QtGui
from datetime import datetime
from serial_manager import SerialManager


class SerialControlWidget(QtWidgets.QWidget):
    """
    Serial control panel widget
    
    Features:
    - Serial port selection and connection
    - Preset command buttons (Start Test, Set Frequency, etc.)
    - Custom command input (hex command code and parameter)
    - Receive log display (parsed text + raw hex)
    """
    
    # Signals
    start_test_clicked = QtCore.pyqtSignal()  # Critical signal for TDMS sync
    
    def __init__(self, serial_manager):
        super().__init__()
        
        self.serial_manager = serial_manager
        self.is_connected = False
        
        self.setup_ui()
        self.connect_signals()
        self.update_port_list()
    
    def setup_ui(self):
        """Create user interface"""
        
        # Main horizontal layout: Log (left) | Controls (right)
        main_layout = QtWidgets.QHBoxLayout(self)
        main_layout.setContentsMargins(5, 5, 5, 5)
        main_layout.setSpacing(10)
        
        # ===== Left Side: Receive Log (占大部分空间) =====
        log_group = QtWidgets.QGroupBox("接收日志")
        log_layout = QtWidgets.QVBoxLayout()
        
        self.log_text = QtWidgets.QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QtGui.QFont("Courier New", 9))
        log_layout.addWidget(self.log_text)
        
        # Log control buttons
        log_control_layout = QtWidgets.QHBoxLayout()
        self.clear_log_btn = QtWidgets.QPushButton("清除日志")
        self.clear_log_btn.setMaximumWidth(80)
        self.clear_log_btn.clicked.connect(self.clear_log)
        log_control_layout.addWidget(self.clear_log_btn)
        log_control_layout.addStretch()
        log_layout.addLayout(log_control_layout)
        
        log_group.setLayout(log_layout)
        main_layout.addWidget(log_group, stretch=3)  # 左侧占3份
        
        # ===== Right Side: Control Panel (垂直排列) =====
        control_layout = QtWidgets.QVBoxLayout()
        control_layout.setSpacing(5)
        
        # ===== Connection Section =====
        connection_group = QtWidgets.QGroupBox("串口连接")
        connection_layout = QtWidgets.QHBoxLayout()
        
        connection_layout.addWidget(QtWidgets.QLabel("端口:"))
        
        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setMinimumWidth(120)
        connection_layout.addWidget(self.port_combo)
        
        self.refresh_btn = QtWidgets.QPushButton("刷新")
        self.refresh_btn.setMaximumWidth(60)
        self.refresh_btn.clicked.connect(self.update_port_list)
        connection_layout.addWidget(self.refresh_btn)
        
        self.connect_btn = QtWidgets.QPushButton("连接")
        self.connect_btn.setCheckable(True)
        self.connect_btn.setMaximumWidth(80)
        self.connect_btn.clicked.connect(self.on_connect_clicked)
        connection_layout.addWidget(self.connect_btn)
        
        self.status_indicator = QtWidgets.QLabel("●")
        self.status_indicator.setStyleSheet("color: gray; font-size: 16px;")
        self.status_indicator.setToolTip("未连接")
        connection_layout.addWidget(self.status_indicator)
        
        connection_layout.addStretch()
        connection_group.setLayout(connection_layout)
        control_layout.addWidget(connection_group)
        
        # ===== Preset Commands Section =====
        preset_group = QtWidgets.QGroupBox("预设命令")
        preset_layout = QtWidgets.QVBoxLayout()
        
        # Row 1: Start Test
        row1_layout = QtWidgets.QHBoxLayout()
        self.start_test_btn = QtWidgets.QPushButton("开始测试")
        self.start_test_btn.setEnabled(False)
        self.start_test_btn.clicked.connect(self.on_start_test_clicked)
        row1_layout.addWidget(self.start_test_btn)
        row1_layout.addStretch()
        preset_layout.addLayout(row1_layout)
        
        # Row 2: Frequency
        row2_layout = QtWidgets.QHBoxLayout()
        row2_layout.addWidget(QtWidgets.QLabel("DA频率:"))
        self.freq_input = QtWidgets.QLineEdit()
        self.freq_input.setText("1")
        self.freq_input.setPlaceholderText("addr_step (1-65535)")
        self.freq_input.setMaximumWidth(120)
        row2_layout.addWidget(self.freq_input)
        self.set_freq_btn = QtWidgets.QPushButton("设置")
        self.set_freq_btn.setEnabled(False)
        self.set_freq_btn.setMaximumWidth(60)
        self.set_freq_btn.clicked.connect(self.on_set_frequency_clicked)
        row2_layout.addWidget(self.set_freq_btn)
        row2_layout.addStretch()
        preset_layout.addLayout(row2_layout)
        
        # Row 3: Filter and Data Mode
        row3_layout = QtWidgets.QHBoxLayout()
        row3_layout.addWidget(QtWidgets.QLabel("滤波级别:"))
        self.filter_combo = QtWidgets.QComboBox()
        for i in range(10):
            self.filter_combo.addItem(str(i), i)
        self.filter_combo.setMaximumWidth(60)
        row3_layout.addWidget(self.filter_combo)
        self.set_filter_btn = QtWidgets.QPushButton("设置")
        self.set_filter_btn.setEnabled(False)
        self.set_filter_btn.setMaximumWidth(60)
        self.set_filter_btn.clicked.connect(self.on_set_filter_clicked)
        row3_layout.addWidget(self.set_filter_btn)
        
        row3_layout.addSpacing(20)
        row3_layout.addWidget(QtWidgets.QLabel("数据模式:"))
        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.addItem("ADC数据", 0)
        self.mode_combo.addItem("相位数据", 1)
        self.mode_combo.setMaximumWidth(100)
        row3_layout.addWidget(self.mode_combo)
        self.set_mode_btn = QtWidgets.QPushButton("设置")
        self.set_mode_btn.setEnabled(False)
        self.set_mode_btn.setMaximumWidth(60)
        self.set_mode_btn.clicked.connect(self.on_set_mode_clicked)
        row3_layout.addWidget(self.set_mode_btn)
        
        row3_layout.addStretch()
        preset_layout.addLayout(row3_layout)
        
        preset_group.setLayout(preset_layout)
        control_layout.addWidget(preset_group)
        
        # ===== Custom Command Section =====
        custom_group = QtWidgets.QGroupBox("自定义命令")
        custom_layout = QtWidgets.QHBoxLayout()
        
        custom_layout.addWidget(QtWidgets.QLabel("命令码:"))
        self.custom_cmd_input = QtWidgets.QLineEdit()
        self.custom_cmd_input.setPlaceholderText("0x__")
        self.custom_cmd_input.setMaximumWidth(60)
        custom_layout.addWidget(self.custom_cmd_input)
        
        custom_layout.addSpacing(10)
        custom_layout.addWidget(QtWidgets.QLabel("参数:"))
        self.custom_param_input = QtWidgets.QLineEdit()
        self.custom_param_input.setPlaceholderText("0x________")
        self.custom_param_input.setMaximumWidth(120)
        custom_layout.addWidget(self.custom_param_input)
        
        self.send_custom_btn = QtWidgets.QPushButton("发送")
        self.send_custom_btn.setEnabled(False)
        self.send_custom_btn.setMaximumWidth(60)
        self.send_custom_btn.clicked.connect(self.on_send_custom_clicked)
        custom_layout.addWidget(self.send_custom_btn)
        
        custom_layout.addStretch()
        custom_group.setLayout(custom_layout)
        control_layout.addWidget(custom_group)
        
        # Add stretch to push controls to top
        control_layout.addStretch()
        
        # Add control panel to main layout (右侧占1份)
        main_layout.addLayout(control_layout, stretch=1)
    
    def connect_signals(self):
        """Connect serial manager signals"""
        self.serial_manager.connection_changed.connect(self.on_connection_changed)
        self.serial_manager.command_sent.connect(self.on_command_sent)
        self.serial_manager.response_received.connect(self.on_response_received)
        self.serial_manager.test_done_received.connect(self.on_test_done_received)
        self.serial_manager.error_occurred.connect(self.on_error)
        self.serial_manager.raw_data_received.connect(self.on_raw_data_received)
    
    def update_port_list(self):
        """Refresh serial port list"""
        self.port_combo.clear()
        ports = SerialManager.list_ports()
        
        if not ports:
            self.port_combo.addItem("无可用端口", "")
            self.connect_btn.setEnabled(False)
        else:
            for port_name, description in ports:
                display_text = f"{port_name} - {description}"
                self.port_combo.addItem(display_text, port_name)
            self.connect_btn.setEnabled(True)
        
        self.append_log("已刷新串口列表")
    
    def on_connect_clicked(self, checked):
        """Handle connect/disconnect button"""
        if checked:
            # Connect
            port_name = self.port_combo.currentData()
            if not port_name:
                self.connect_btn.setChecked(False)
                QtWidgets.QMessageBox.warning(self, "错误", "请选择有效的串口")
                return
            
            if self.serial_manager.connect(port_name):
                self.connect_btn.setText("断开")
                self.append_log(f"已连接到 {port_name}")
            else:
                self.connect_btn.setChecked(False)
        else:
            # Disconnect
            self.serial_manager.disconnect()
            self.connect_btn.setText("连接")
    
    def on_connection_changed(self, is_connected):
        """Handle connection state change"""
        self.is_connected = is_connected
        
        # Update UI
        self.port_combo.setEnabled(not is_connected)
        self.refresh_btn.setEnabled(not is_connected)
        
        # Enable/disable command buttons
        self.start_test_btn.setEnabled(is_connected)
        self.set_freq_btn.setEnabled(is_connected)
        self.set_filter_btn.setEnabled(is_connected)
        self.set_mode_btn.setEnabled(is_connected)
        self.send_custom_btn.setEnabled(is_connected)
        
        # Update status indicator
        if is_connected:
            self.status_indicator.setStyleSheet("color: green; font-size: 16px;")
            self.status_indicator.setToolTip("已连接")
        else:
            self.status_indicator.setStyleSheet("color: gray; font-size: 16px;")
            self.status_indicator.setToolTip("未连接")
    
    def on_start_test_clicked(self):
        """Handle Start Test button - Critical for TDMS sync"""
        if self.serial_manager.send_start_test():
            self.append_log("命令已发送: START_TEST (0x02)")
            # Emit signal for main window to prepare TDMS recording
            self.start_test_clicked.emit()
        else:
            self.append_log("发送失败: START_TEST", error=True)
    
    def on_set_frequency_clicked(self):
        """Handle Set Frequency button"""
        try:
            freq_text = self.freq_input.text().strip()
            
            # Parse input (support decimal and hex)
            if freq_text.startswith('0x') or freq_text.startswith('0X'):
                addr_step = int(freq_text, 16)
            else:
                addr_step = int(freq_text)
            
            # Validate range
            if addr_step < 1 or addr_step > 65535:
                raise ValueError("addr_step must be between 1 and 65535")
            
            if self.serial_manager.send_set_frequency(addr_step):
                self.append_log(f"命令已发送: SET_FREQUENCY (0x10), addr_step={addr_step}")
            else:
                self.append_log("发送失败: SET_FREQUENCY", error=True)
                
        except ValueError as e:
            QtWidgets.QMessageBox.warning(self, "输入错误", f"无效的频率值: {e}")
    
    def on_set_filter_clicked(self):
        """Handle Set Filter button"""
        level = self.filter_combo.currentData()
        if self.serial_manager.send_set_filter(level):
            self.append_log(f"命令已发送: SET_FILTER (0x11), level={level}")
        else:
            self.append_log("发送失败: SET_FILTER", error=True)
    
    def on_set_mode_clicked(self):
        """Handle Set Data Mode button"""
        mode = self.mode_combo.currentData()
        mode_name = "相位数据" if mode else "ADC数据"
        if self.serial_manager.send_set_data_mode(mode):
            self.append_log(f"命令已发送: SET_DATA_MODE (0x12), mode={mode_name}")
        else:
            self.append_log("发送失败: SET_DATA_MODE", error=True)
    
    def on_send_custom_clicked(self):
        """Handle Send Custom Command button"""
        try:
            # Parse command code
            cmd_text = self.custom_cmd_input.text().strip()
            if not cmd_text:
                raise ValueError("请输入命令码")
            
            if cmd_text.startswith('0x') or cmd_text.startswith('0X'):
                cmd_code = int(cmd_text, 16)
            else:
                cmd_code = int(cmd_text)
            
            if cmd_code < 0 or cmd_code > 255:
                raise ValueError("命令码必须在0-255之间")
            
            # Parse parameter (optional)
            param_text = self.custom_param_input.text().strip()
            if param_text:
                if param_text.startswith('0x') or param_text.startswith('0X'):
                    param = int(param_text, 16)
                else:
                    param = int(param_text)
            else:
                param = 0
            
            if self.serial_manager.send_command(cmd_code, param):
                self.append_log(f"自定义命令已发送: cmd=0x{cmd_code:02X}, param=0x{param:08X}")
            else:
                self.append_log("发送失败: 自定义命令", error=True)
                
        except ValueError as e:
            QtWidgets.QMessageBox.warning(self, "输入错误", f"无效的命令参数: {e}")
    
    def on_command_sent(self, cmd_code, param):
        """Handle command sent notification (from serial manager)"""
        # Already logged in specific command handlers
        pass
    
    def on_response_received(self, cmd_code, data):
        """Handle response received"""
        # Format: parsed text + raw hex
        cmd_names = {
            0x01: "ECHO_TEST",
            0x02: "TEST_DONE",
            0x10: "SET_FREQUENCY",
            0x11: "SET_FILTER",
            0x12: "SET_DATA_MODE"
        }
        
        cmd_name = cmd_names.get(cmd_code, f"CMD_0x{cmd_code:02X}")
        value = data['value']
        hex_str = data['hex']
        
        # Don't duplicate TEST_DONE (handled separately)
        if cmd_code != 0x02:
            self.append_log(f"响应: {cmd_name}, value=0x{value:08X}")
            self.append_log(f"  原始: {hex_str}", indent=True)
    
    def on_test_done_received(self, sample_count):
        """Handle TEST_DONE response"""
        self.append_log(f"测试完成: {sample_count} 样本", highlight=True)
    
    def on_raw_data_received(self, hex_str):
        """Handle raw data received"""
        # Already displayed in on_response_received
        pass
    
    def on_error(self, error_msg):
        """Handle error from serial manager"""
        self.append_log(f"错误: {error_msg}", error=True)
    
    def append_log(self, text, error=False, highlight=False, indent=False):
        """
        Append text to log display with timestamp
        
        Args:
            text: Text to append
            error: If True, display in red
            highlight: If True, display in bold
            indent: If True, indent without timestamp
        """
        timestamp = datetime.now().strftime("%H:%M:%S")
        
        if indent:
            formatted_text = f"           {text}"
        else:
            formatted_text = f"[{timestamp}] {text}"
        
        # Apply formatting
        cursor = self.log_text.textCursor()
        cursor.movePosition(QtGui.QTextCursor.End)
        
        char_format = QtGui.QTextCharFormat()
        if error:
            char_format.setForeground(QtGui.QColor("red"))
        elif highlight:
            char_format.setForeground(QtGui.QColor("green"))
            char_format.setFontWeight(QtGui.QFont.Bold)
        
        cursor.insertText(formatted_text + "\n", char_format)
        
        # Auto-scroll to bottom
        self.log_text.setTextCursor(cursor)
        self.log_text.ensureCursorVisible()
    
    def clear_log(self):
        """Clear log display"""
        self.log_text.clear()
        self.append_log("日志已清除")


# Test code
if __name__ == '__main__':
    import sys
    from PyQt5.QtWidgets import QApplication, QMainWindow
    
    app = QApplication(sys.argv)
    
    # Create serial manager
    manager = SerialManager()
    
    # Create main window
    window = QMainWindow()
    window.setWindowTitle("Serial Control Widget Test")
    window.resize(600, 600)
    
    # Create and set widget
    widget = SerialControlWidget(manager)
    window.setCentralWidget(widget)
    
    # Show window
    window.show()
    
    sys.exit(app.exec_())

