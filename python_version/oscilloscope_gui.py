"""
FT2232H Oscilloscope GUI using PyQtGraph

Professional oscilloscope interface with real-time plotting,
FFT analysis, and HDF5 data logging.
"""

import sys
import numpy as np
from enum import Enum
from PyQt5 import QtWidgets, QtCore, QtGui
import pyqtgraph as pg
from datetime import datetime
import h5py
from collections import deque
import time
import os

from ft2232_device import FT2232Device
from serial_manager import SerialManager
from serial_control_widget import SerialControlWidget


class ADCMode(Enum):
    """ADC采样模式"""
    ADC_12BIT_PACKET = 0    # 12位ADC模式（数据包格式）
    ADC_12BIT_STREAMING = 1  # 12位ADC模式（流式过滤）
    ADC_8BIT_PHASE = 2       # 8位相位模式

# 尝试导入TDMS库
try:
    from nptdms import TdmsWriter, RootObject, GroupObject, ChannelObject
    TDMS_AVAILABLE = True
except ImportError:
    TDMS_AVAILABLE = False
    print("警告: nptdms库未安装，TDMS保存功能不可用")

# Configure PyQtGraph for best performance
pg.setConfigOptions(
    antialias=False,
    useOpenGL=True,
    enableExperimental=True
)


class PacketParser:
    """
    解析260字节数据包格式：
    [帧头2B: 0xAA 0x55] [数据256B] [帧尾2B: 0x55 0xAA]
    """
    def __init__(self):
        self.buffer = bytearray()
        self.total_frames = 0
        self.bad_frames = 0
        
    def parse(self, raw_bytes):
        """
        解析数据包，返回数据字节列表
        
        Args:
            raw_bytes: numpy array or list of uint16 (representing bytes 0-255)
            
        Returns:
            list of extracted data bytes (uint16)
        """
        # 转换为bytearray
        if isinstance(raw_bytes, np.ndarray):
            self.buffer.extend(raw_bytes.astype(np.uint8))
        else:
            self.buffer.extend([int(b) & 0xFF for b in raw_bytes])
        
        data_bytes = []
        
        i = 0
        while i < len(self.buffer) - 1:
            # 搜索帧头 0xAA 0x55
            if self.buffer[i] == 0xAA and self.buffer[i+1] == 0x55:
                # 检查是否有完整帧（260字节）
                if i + 260 <= len(self.buffer):
                    # 检查帧尾
                    if self.buffer[i+258] == 0x55 and self.buffer[i+259] == 0xAA:
                        # 提取256字节数据
                        data_bytes.extend(self.buffer[i+2:i+258])
                        self.total_frames += 1
                        i += 260  # 跳到下一帧
                    else:
                        # 帧尾错误，记录但继续处理数据
                        print(f"[WARN] Frame tail mismatch at byte {i} (expected 0x55 0xAA, got 0x{self.buffer[i+258]:02X} 0x{self.buffer[i+259]:02X})")
                        data_bytes.extend(self.buffer[i+2:i+258])
                        self.bad_frames += 1
                        self.total_frames += 1
                        i += 260
                else:
                    # 等待更多数据
                    break
            else:
                i += 1
        
        # 清理已处理的数据
        self.buffer = self.buffer[i:]
        
        return data_bytes
    
    def get_stats(self):
        """返回统计信息"""
        return {
            'total_frames': self.total_frames,
            'bad_frames': self.bad_frames,
            'buffer_size': len(self.buffer)
        }


class StreamingFrameFilter:
    """
    流式过滤帧头(0xAA 0x55)和帧尾(0x55 0xAA)
    使用状态机避免重复扫描，优化性能
    """
    def __init__(self):
        self.prev_byte = None  # 上一个字节
        self.filtered_count = 0
        self.pending_output = []  # 暂存可能是帧标记的字节
        
    def filter(self, raw_bytes):
        """
        过滤帧头和帧尾，返回纯数据字节
        
        Args:
            raw_bytes: numpy array (uint16, 0-255范围)
        Returns:
            list of data bytes (过滤后的数据)
        """
        result = []
        
        # 先输出上一批次暂存的字节（如果有）
        if self.pending_output:
            result.extend(self.pending_output)
            self.pending_output = []
        
        for b in raw_bytes:
            b = int(b) & 0xFF
            
            # 检测并过滤帧头: 0xAA 0x55
            if self.prev_byte == 0xAA and b == 0x55:
                # 移除上一个0xAA（可能在result中，也可能还没输出）
                if result and result[-1] == 0xAA:
                    result.pop()
                self.filtered_count += 2
                self.prev_byte = None  # 重置，避免误判
                continue
            
            # 检测并过滤帧尾: 0x55 0xAA
            if self.prev_byte == 0x55 and b == 0xAA:
                # 移除上一个0x55
                if result and result[-1] == 0x55:
                    result.pop()
                self.filtered_count += 2
                self.prev_byte = None
                continue
            
            result.append(b)
            self.prev_byte = b
        
        # 如果最后一个字节是0xAA或0x55，暂时不输出，等待下一批次判断
        if result and result[-1] in [0xAA, 0x55]:
            self.pending_output = [result.pop()]
        
        return result


class AcquisitionThread(QtCore.QThread):
    """Background thread for USB data acquisition"""
    
    # Signals
    new_data = QtCore.pyqtSignal(np.ndarray)  # Raw data
    statistics = QtCore.pyqtSignal(dict)       # Stats update
    error = QtCore.pyqtSignal(str)            # Error message
    
    def __init__(self, device):
        super().__init__()
        self.device = device
        self.running = True
        self.paused = False
        
        # Statistics
        self.sample_count = 0
        self.last_stat_time = time.time()
        
    def run(self):
        """Main acquisition loop - C thread handles continuous USB polling"""
        
        while self.running:
            try:
                if not self.paused and self.device:
                    # C thread continuously reads USB, we must aggressively consume to prevent overflow
                    available = self.device.samples_available()
                    
                    # Warning if buffer is getting full (>50% = >500K samples)
                    if available > 524288:
                        print(f"[WARNING] Ring buffer high: {available} samples ({available/10485.76:.1f}%)")
                    
                    if available > 0:
                        # Read ALL available data to prevent ring buffer overflow
                        # Use smaller chunks to avoid blocking GUI too long
                        chunk_size = min(available, 65536)  # 64K at a time
                        samples = self.device.read_samples(chunk_size)
                        
                        if len(samples) > 0:
                            self.sample_count += len(samples)
                            self.new_data.emit(samples)
                    
                    # Update statistics every second
                    now = time.time()
                    if now - self.last_stat_time >= 1.0:
                        elapsed = now - self.last_stat_time
                        rate_mbps = (self.sample_count * 16) / (elapsed * 1e6)  # 16 bits per sample
                        
                        stats = self.device.get_statistics()
                        stats['rate_mbps'] = rate_mbps
                        stats['buffer_level'] = self.device.samples_available()
                        
                        self.statistics.emit(stats)
                        
                        self.sample_count = 0
                        self.last_stat_time = now
                
                # Much shorter sleep to keep ring buffer from filling
                self.msleep(1)  # 1ms instead of 10ms
                
            except Exception as e:
                self.error.emit(f"Acquisition error: {e}")
                self.running = False
    
    def stop(self):
        """Stop acquisition thread"""
        self.running = False
    
    def set_paused(self, paused):
        """Pause/resume acquisition"""
        self.paused = paused


# WaveformGenerator类已删除 - 不再需要向FPGA发送测试波形功能


class OscilloscopeWindow(QtWidgets.QMainWindow):
    """Main oscilloscope GUI window - Single Channel 12-bit ADC"""
    
    # Sampling parameters
    SAMPLE_RATE = 769230.0  # Hz (60MHz / 3 / 26)
    VMIN = -5.0  # ADC最小电压 (V)
    VMAX = 5.0   # ADC最大电压 (V)
    ADC_MAX = 4095.0  # 12-bit ADC maximum value (reconstructed from byte pairs)
    VOLTAGE_RANGE = VMAX - VMIN  # 10V
    VOLTS_PER_COUNT = VOLTAGE_RANGE / ADC_MAX  # 约0.00244 V/count
    VOLTAGE_OFFSET = VMIN  # -5V偏移
    
    def __init__(self):
        super().__init__()
        
        self.setWindowTitle("FT2232H Oscilloscope - 12-bit ADC (2 bytes/sample)")
        self.resize(1600, 1000)
        
        # Data buffers
        self.max_points = 10000
        self.data_buffer = deque(maxlen=self.max_points)
        self.paused = False
        
        # HDF5 recording
        self.recording = False
        self.hdf5_file = None
        self.hdf5_dataset_counter = 0
        
        # TDMS录制相关
        self.tdms_recording = False
        self.tdms_file = None
        self.tdms_writer = None
        # 设置TDMS保存目录为相对路径 ../output
        script_dir = os.path.dirname(os.path.abspath(__file__))
        self.tdms_save_directory = os.path.join(script_dir, '..', 'output')
        # 确保output目录存在
        os.makedirs(self.tdms_save_directory, exist_ok=True)
        self.tdms_sample_count = 0
        
        # Serial Manager for FPGA UART control
        self.serial_manager = SerialManager()
        
        # Serial-USB coordination flags
        self.wait_for_first_usb_data = False
        self.test_number = self._load_test_number()
        
        # Device - 初始化为 None
        self.device = None
        self.acq_thread = None
        self.device_connected = False
        
        # ADC模式设置（连接前配置）
        self.adc_mode = ADCMode.ADC_12BIT_PACKET  # 默认12位ADC数据包模式
        self.packet_parser = None  # 按需创建
        self.frame_filter = None  # 流式帧标记过滤器
        self.current_y_axis_mode = None  # 追踪当前Y轴显示模式，避免重复设置
        
        # Setup UI
        self.setup_ui()
        
        # Connect serial-USB coordination signals
        self.serial_control.start_test_clicked.connect(self.on_start_test_requested)
        self.serial_manager.test_done_received.connect(self.on_test_done_received)
        
        # 显示未连接提示
        self.show_no_device_message()
        
        print("GUI initialized - ready to connect device")
    
    def setup_ui(self):
        """Create user interface"""
        
        # 创建菜单栏
        self.create_menu_bar()
        
        # Central widget
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_layout = QtWidgets.QVBoxLayout(central)
        
        # Create toolbar
        toolbar = self.create_toolbar()
        main_layout.addLayout(toolbar)
        
        # Create plots
        plots_widget = self.create_plots()
        main_layout.addWidget(plots_widget, stretch=1)
        
        # Status bar
        status_bar = QtWidgets.QStatusBar()
        self.setStatusBar(status_bar)
        self.status_label = QtWidgets.QLabel("Ready")
        self.stats_label = QtWidgets.QLabel("Rate: -- Mbit/s")
        self.buffer_label = QtWidgets.QLabel("Buffer: --")
        
        status_bar.addWidget(self.status_label)
        status_bar.addPermanentWidget(self.buffer_label)
        status_bar.addPermanentWidget(self.stats_label)
    
    def create_menu_bar(self):
        """创建菜单栏"""
        menubar = self.menuBar()
        
        # 设备菜单
        device_menu = menubar.addMenu("设备(&D)")
        
        self.connect_action = QtWidgets.QAction("连接设备(&C)...", self)
        self.connect_action.setShortcut("Ctrl+O")
        self.connect_action.triggered.connect(self.on_connect_device)
        device_menu.addAction(self.connect_action)
        
        self.disconnect_action = QtWidgets.QAction("断开设备(&D)", self)
        self.disconnect_action.setEnabled(False)
        self.disconnect_action.triggered.connect(self.on_disconnect_device)
        device_menu.addAction(self.disconnect_action)
        
        device_menu.addSeparator()
        
        refresh_action = QtWidgets.QAction("刷新设备列表(&R)", self)
        refresh_action.setShortcut("F5")
        refresh_action.triggered.connect(self.on_connect_device)
        device_menu.addAction(refresh_action)
        
        # 配置菜单
        config_menu = menubar.addMenu("配置(&C)")
        
        set_dir_action = QtWidgets.QAction("设置TDMS保存目录(&D)...", self)
        set_dir_action.triggered.connect(self.on_set_tdms_directory)
        config_menu.addAction(set_dir_action)
    
    def create_toolbar(self):
        """Create control toolbar"""
        
        toolbar = QtWidgets.QHBoxLayout()
        
        # Control buttons
        controls_group = QtWidgets.QGroupBox("Controls")
        controls_layout = QtWidgets.QHBoxLayout()
        
        self.pause_btn = QtWidgets.QPushButton("⏸ Pause")
        self.pause_btn.setCheckable(True)
        self.pause_btn.clicked.connect(self.on_pause_clicked)
        controls_layout.addWidget(self.pause_btn)
        
        self.clear_btn = QtWidgets.QPushButton("🗑 Clear")
        self.clear_btn.clicked.connect(self.on_clear_clicked)
        controls_layout.addWidget(self.clear_btn)
        
        self.record_btn = QtWidgets.QPushButton("⏺ Record HDF5")
        self.record_btn.setCheckable(True)
        self.record_btn.clicked.connect(self.on_record_clicked)
        controls_layout.addWidget(self.record_btn)
        
        self.record_tdms_btn = QtWidgets.QPushButton("⏺ Record TDMS")
        self.record_tdms_btn.setCheckable(True)
        self.record_tdms_btn.clicked.connect(self.on_record_tdms_clicked)
        if not TDMS_AVAILABLE:
            self.record_tdms_btn.setEnabled(False)
            self.record_tdms_btn.setToolTip("nptdms库未安装")
        controls_layout.addWidget(self.record_tdms_btn)
        
        controls_group.setLayout(controls_layout)
        toolbar.addWidget(controls_group)
        
        # ADC Mode selection
        mode_group = QtWidgets.QGroupBox("ADC模式")
        mode_layout = QtWidgets.QHBoxLayout()
        
        mode_layout.addWidget(QtWidgets.QLabel("模式:"))
        self.adc_mode_combo = QtWidgets.QComboBox()
        self.adc_mode_combo.addItem("12位ADC（数据包格式）", ADCMode.ADC_12BIT_PACKET)
        self.adc_mode_combo.addItem("12位ADC（流式过滤）", ADCMode.ADC_12BIT_STREAMING)
        self.adc_mode_combo.addItem("8位相位模式", ADCMode.ADC_8BIT_PHASE)
        self.adc_mode_combo.setCurrentIndex(0)  # 默认第一个
        self.adc_mode_combo.setToolTip(
            "选择ADC采样模式（连接前设置）:\n"
            "• 12位ADC（数据包格式）: 解析260字节帧，12位重构\n"
            "• 12位ADC（流式过滤）: 过滤帧头/帧尾，12位重构\n"
            "• 8位相位模式: 直接显示8位原始值(0-360度)"
        )
        self.adc_mode_combo.currentIndexChanged.connect(self.on_adc_mode_changed)
        mode_layout.addWidget(self.adc_mode_combo)
        
        mode_group.setLayout(mode_layout)
        toolbar.addWidget(mode_group)
        
        # Scale controls
        scale_group = QtWidgets.QGroupBox("Time Scale")
        scale_layout = QtWidgets.QHBoxLayout()
        
        scale_layout.addWidget(QtWidgets.QLabel("Points:"))
        self.points_spin = QtWidgets.QSpinBox()
        self.points_spin.setRange(100, 100000)
        self.points_spin.setValue(self.max_points)
        self.points_spin.setSingleStep(1000)
        self.points_spin.valueChanged.connect(self.on_points_changed)
        scale_layout.addWidget(self.points_spin)
        
        scale_group.setLayout(scale_layout)
        toolbar.addWidget(scale_group)
        
        toolbar.addStretch()
        
        return toolbar
    
    def create_plots(self):
        """Create plot widgets"""
        
        # Create splitter for resizable plots
        splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        
        # Time domain plot - Single channel
        self.plot_time = pg.PlotWidget(title="CH1 Time Domain (±5V, 12-bit ADC)")
        self.plot_time.setLabel('left', 'Voltage', units='V')
        self.plot_time.setLabel('bottom', 'Time', units='ms')
        self.plot_time.showGrid(x=True, y=True, alpha=0.3)
        self.plot_time.setYRange(self.VMIN, self.VMAX)  # -5V to +5V
        
        self.curve_time = self.plot_time.plot(
            pen=pg.mkPen(color=(0, 255, 0), width=1.5),
            skipFiniteCheck=True
        )
        
        splitter.addWidget(self.plot_time)
        
        # Serial control panel (replaces FFT)
        self.serial_control = SerialControlWidget(self.serial_manager)
        splitter.addWidget(self.serial_control)
        
        # Set initial sizes (time domain 60%, serial control 40%)
        splitter.setSizes([600, 400])
        
        return splitter
    
    def on_new_data(self, samples):
        """Handle new data from acquisition thread"""
        
        print(f"on_new_data called: received {len(samples)} raw bytes")
        
        if self.paused:
            return
        
        # Auto-start TDMS recording when first USB data arrives after START_TEST
        if self.wait_for_first_usb_data:
            self.wait_for_first_usb_data = False
            self.start_tdms_recording_auto()
            print("[AUTO] First USB data received, TDMS recording started")
        
        # 流式写入TDMS（保存原始字节流，未解析）
        if self.tdms_recording and self.tdms_writer:
            try:
                from nptdms import GroupObject, ChannelObject
                
                # 写入原始字节流（包含帧头/帧尾）
                group = GroupObject("ADC_Data")
                ch_raw = ChannelObject("ADC_Data", "CH1_Raw_Bytes", samples)
                
                self.tdms_writer.write_segment([group, ch_raw])
                self.tdms_sample_count += len(samples)
                
            except Exception as e:
                print(f"Error writing TDMS data: {e}")
                self.stop_tdms_recording()
        
        # 根据ADC模式处理数据
        if self.packet_parser:
            # 12位ADC（数据包格式）：解析260字节帧，提取数据部分
            data_bytes = self.packet_parser.parse(samples)
            if len(data_bytes) > 0:
                print(f"Parsed {len(data_bytes)} data bytes from {self.packet_parser.total_frames} frames")
                self.data_buffer.extend(data_bytes)
        elif self.frame_filter:
            # 12位ADC（流式过滤）：流式过滤帧头/帧尾
            filtered_bytes = self.frame_filter.filter(samples)
            if len(filtered_bytes) > 0:
                print(f"Filtered mode: added {len(filtered_bytes)} bytes (total filtered: {self.frame_filter.filtered_count})")
                self.data_buffer.extend(filtered_bytes)
        else:
            # 8位相位模式：直接使用原始字节，不做任何处理
            self.data_buffer.extend(samples)
            print(f"Phase mode: added {len(samples)} raw bytes to buffer")
        
        # Record to HDF5 (使用data_buffer中的数据)
        if self.recording and self.hdf5_file and len(self.data_buffer) > 0:
            # HDF5记录的是解析后的数据
            recent_data = list(self.data_buffer)[-len(samples):] if len(self.data_buffer) >= len(samples) else list(self.data_buffer)
            if len(recent_data) > 0:
                self.record_samples(np.array(recent_data, dtype=np.uint16))
        
        # Update plots (throttled)
        self.update_plots()
    
    def update_plots(self):
        """Update time and frequency domain plots"""
        
        print(f"update_plots called, buffer length: {len(self.data_buffer)}")
        
        if len(self.data_buffer) == 0:
            print("Buffer empty, returning")
            return
        
        # Convert to numpy array
        raw_data = np.array(list(self.data_buffer), dtype=np.uint16)
        print(f"Raw data shape: {raw_data.shape}, dtype: {raw_data.dtype}")
        
        # 根据ADC模式处理数据
        if self.adc_mode == ADCMode.ADC_8BIT_PHASE:
            # 8位相位模式：直接使用原始字节，映射到0-360度
            data = raw_data.astype(np.uint16)
            # 将8位值(0-255)映射到0-360度
            phase_degrees = (data.astype(np.float32) / 255.0) * 360.0
            voltage = phase_degrees  # 直接作为"电压"显示
            y_label = "相位 (度)"
            y_range = (-10, 370)  # 稍微扩展显示范围
            
            print(f"Phase mode data shape: {data.shape}, range: [{data.min()}, {data.max()}]")
            print(f"Phase degrees range: [{phase_degrees.min():.1f}°, {phase_degrees.max():.1f}°]")
            print(f"First 10 samples - Raw: {data[:10]}, Phase: {phase_degrees[:10]}")
        else:
            # 12位ADC模式（数据包或流式过滤）：执行12位重构
            # Format: byte[0]=adc[11:4], byte[1]={4'b0000, adc[3:0]}
            if len(raw_data) % 2 != 0:
                raw_data = raw_data[:-1]  # Drop last unpaired byte
            
            if len(raw_data) < 2:
                print("Not enough data for reconstruction")
                return
            
            # Reshape into pairs and combine
            byte_pairs = raw_data.reshape(-1, 2)
            high_byte = byte_pairs[:, 0]  # adc[11:4]
            low_byte = byte_pairs[:, 1]   # {4'b0000, adc[3:0]}
            
            # Reconstruct 12-bit values: (high << 4) | (low & 0x0F)
            data = ((high_byte << 4) | (low_byte & 0x0F)).astype(np.uint16)
            
            print(f"12-bit ADC data shape: {data.shape}, range: [{data.min()}, {data.max()}]")
            
            # Convert to voltage (12-bit: 0-4095 → -5V to +5V)
            adc_max = 4095.0
            volts_per_count = 10.0 / adc_max
            voltage = data.astype(np.float32) * volts_per_count + self.VOLTAGE_OFFSET
            y_label = "电压 (V)"
            y_range = None  # 自动范围
            
            print(f"Voltage range: [{voltage.min():.3f}V, {voltage.max():.3f}V]")
            print(f"First 10 samples - ADC: {data[:10]}, Voltage: {voltage[:10]}")
        
        # Time axis (milliseconds)
        time_axis = np.arange(len(voltage)) / self.SAMPLE_RATE * 1000.0
        print(f"Time axis range: [{time_axis[0]:.3f}, {time_axis[-1]:.3f}] ms")
        
        # Update Y轴标签（仅在模式改变时，避免重复设置造成性能损失）
        if self.current_y_axis_mode != self.adc_mode:
            if self.adc_mode == ADCMode.ADC_8BIT_PHASE:
                self.plot_time.setLabel('left', y_label)
                if y_range:
                    self.plot_time.setYRange(y_range[0], y_range[1])
                print(f"[DEBUG] Y轴切换到相位模式: {y_label}")
            else:
                self.plot_time.setLabel('left', 'Voltage', units='V')
                self.plot_time.enableAutoRange(axis='y')
                print("[DEBUG] Y轴切换到电压模式")
            self.current_y_axis_mode = self.adc_mode
        
        # Update time domain plot
        print("Calling curve_time.setData...")
        self.curve_time.setData(time_axis, voltage)
        print("curve_time.setData completed")
    
    def on_statistics(self, stats):
        """Update statistics display"""
        
        self.stats_label.setText(f"Rate: {stats['rate_mbps']:.2f} Mbit/s")
        self.buffer_label.setText(f"Buffer: {stats['buffer_level']} samples")
        
        # Check for sync losses
        if stats.get('sync_losses', 0) > 0:
            self.status_label.setText(f"⚠ Sync Losses: {stats['sync_losses']}")
            self.status_label.setStyleSheet("color: red;")
        else:
            self.status_label.setText(f"✓ RX: {stats.get('rx_samples', 0)} samples")
            self.status_label.setStyleSheet("color: green;")
    
    def on_error(self, error_msg):
        """Handle acquisition errors"""
        QtWidgets.QMessageBox.warning(self, "Acquisition Error", error_msg)
        self.statusBar().showMessage(f"Error: {error_msg}", 5000)
    
    def on_adc_mode_changed(self, index):
        """Handle ADC mode selection change"""
        self.adc_mode = self.adc_mode_combo.itemData(index)
        mode_names = {
            ADCMode.ADC_12BIT_PACKET: "12位ADC（数据包格式）",
            ADCMode.ADC_12BIT_STREAMING: "12位ADC（流式过滤）",
            ADCMode.ADC_8BIT_PHASE: "8位相位模式"
        }
        print(f"[DEBUG] ADC模式设置: {mode_names[self.adc_mode]}")
        self.statusBar().showMessage(f"ADC模式已设置为{mode_names[self.adc_mode]}（下次连接生效）", 3000)
    
    def on_pause_clicked(self, checked):
        """Handle pause button"""
        self.paused = checked
        self.acq_thread.set_paused(checked)
        
        if checked:
            self.pause_btn.setText("▶ Run")
            self.statusBar().showMessage("Acquisition paused")
        else:
            self.pause_btn.setText("⏸ Pause")
            self.statusBar().showMessage("Acquisition running")
    
    def on_clear_clicked(self):
        """Clear data buffers and plots"""
        self.data_buffer.clear()
        self.device.clear_buffer()
        self.curve_time.setData([], [])
        self.statusBar().showMessage("Buffers cleared", 2000)
    
    def on_record_clicked(self, checked):
        """Handle record button"""
        if checked:
            # Start recording
            filename, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save HDF5 File", "", "HDF5 Files (*.h5 *.hdf5)"
            )
            
            if filename:
                try:
                    self.hdf5_file = h5py.File(filename, 'w')
                    
                    # Add metadata
                    self.hdf5_file.attrs['device'] = 'FT2232H'
                    self.hdf5_file.attrs['sample_rate'] = self.SAMPLE_RATE
                    self.hdf5_file.attrs['volts_per_count'] = self.VOLTS_PER_COUNT
                    self.hdf5_file.attrs['start_time'] = datetime.now().isoformat()
                    
                    self.recording = True
                    self.hdf5_dataset_counter = 0
                    self.record_btn.setText("⏹ Stop Recording")
                    self.statusBar().showMessage(f"Recording to {filename}")
                    
                except Exception as e:
                    QtWidgets.QMessageBox.critical(
                        self, "Recording Error",
                        f"Failed to create HDF5 file:\n{e}"
                    )
                    self.record_btn.setChecked(False)
            else:
                self.record_btn.setChecked(False)
        else:
            # Stop recording
            self.stop_recording()
    
    def stop_recording(self):
        """Stop HDF5 recording"""
        if self.hdf5_file:
            try:
                self.hdf5_file.attrs['end_time'] = datetime.now().isoformat()
                self.hdf5_file.attrs['total_datasets'] = self.hdf5_dataset_counter
                self.hdf5_file.close()
                self.statusBar().showMessage(
                    f"Recording stopped. Saved {self.hdf5_dataset_counter} datasets",
                    3000
                )
            except Exception as e:
                print(f"Error closing HDF5 file: {e}")
            finally:
                self.hdf5_file = None
                self.recording = False
                self.record_btn.setText("⏺ Record HDF5")
    
    def record_samples(self, samples):
        """Record samples to HDF5 file"""
        if not self.hdf5_file:
            return
        
        try:
            dataset_name = f'capture_{self.hdf5_dataset_counter:06d}'
            self.hdf5_file.create_dataset(
                dataset_name,
                data=samples,
                compression='gzip',
                compression_opts=4
            )
            self.hdf5_dataset_counter += 1
        except Exception as e:
            print(f"Error recording to HDF5: {e}")
    
    def on_record_tdms_clicked(self, checked):
        """开始/停止TDMS流式录制"""
        if checked:
            # 开始录制
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"stream_{timestamp}.tdms"
            filepath = os.path.join(self.tdms_save_directory, filename)
            
            try:
                from nptdms import TdmsWriter, RootObject, GroupObject, ChannelObject
                
                # 创建TDMS文件并写入元数据
                root = RootObject(properties={
                    "Device": "FT2232H",
                    "Sample_Rate_Hz": self.SAMPLE_RATE,
                    "ADC_Resolution_bits": 8,
                    "Voltage_Min_V": self.VMIN,
                    "Voltage_Max_V": self.VMAX,
                    "Start_Time": datetime.now().isoformat(),
                })
                
                self.tdms_file = open(filepath, 'wb')
                self.tdms_writer = TdmsWriter(self.tdms_file)
                self.tdms_writer.write_segment([root])
                
                self.tdms_recording = True
                self.tdms_sample_count = 0
                self.record_tdms_btn.setText("⏹ Stop TDMS")
                self.statusBar().showMessage(f"Recording to {filepath}")
                
            except Exception as e:
                QtWidgets.QMessageBox.critical(
                    self, "录制错误", f"无法创建TDMS文件:\n{e}"
                )
                self.record_tdms_btn.setChecked(False)
                if self.tdms_file:
                    self.tdms_file.close()
                    self.tdms_file = None
        else:
            # 停止录制
            self.stop_tdms_recording()
    
    def stop_tdms_recording(self):
        """停止TDMS录制"""
        if self.tdms_recording:
            try:
                if self.tdms_writer:
                    self.tdms_writer.close()
                if self.tdms_file:
                    self.tdms_file.close()
                
                self.statusBar().showMessage(
                    f"TDMS录制已停止，共{self.tdms_sample_count}个样本", 5000
                )
            except Exception as e:
                print(f"Error stopping TDMS recording: {e}")
            finally:
                self.tdms_recording = False
                self.tdms_writer = None
                self.tdms_file = None
                self.record_tdms_btn.setText("⏺ Record TDMS")
                self.record_tdms_btn.setChecked(False)
    
    def on_points_changed(self, value):
        """Handle points spinbox change"""
        self.max_points = value
        new_buffer = deque(self.data_buffer, maxlen=value)
        self.data_buffer = new_buffer
        self.statusBar().showMessage(f"Buffer size changed to {value} points", 2000)
    
    def on_connect_device(self):
        """显示设备选择对话框"""
        try:
            devices = FT2232Device.get_device_list()
            
            if not devices:
                QtWidgets.QMessageBox.warning(
                    self, "未找到设备",
                    "未找到 FT2232H 设备。\n\n请检查：\n"
                    "1. USB 连接\n"
                    "2. FTDI 驱动已安装\n"
                    "3. 设备未被其他程序占用"
                )
                return
            
            # 显示设备选择对话框
            dialog = DeviceSelectionDialog(devices, self)
            if dialog.exec_() == QtWidgets.QDialog.Accepted:
                selected_serial = dialog.get_selected_serial()
                self.connect_to_device(selected_serial)
                
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "错误",
                f"无法枚举设备：\n{e}"
            )
    
    def connect_to_device(self, serial_number):
        """连接到指定设备"""
        try:
            mode_names = {
                ADCMode.ADC_12BIT_PACKET: "12位ADC（数据包格式）",
                ADCMode.ADC_12BIT_STREAMING: "12位ADC（流式过滤）",
                ADCMode.ADC_8BIT_PHASE: "8位相位模式"
            }
            print(f"[DEBUG] 正在连接设备，ADC模式: {mode_names[self.adc_mode]}")
            self.device = FT2232Device(serial_number=serial_number)
            self.device_connected = True
            
            # 根据模式创建对应的处理器
            if self.adc_mode == ADCMode.ADC_12BIT_PACKET:
                self.packet_parser = PacketParser()
                self.frame_filter = None
                print("[DEBUG] PacketParser已创建，将解析260字节数据包")
            elif self.adc_mode == ADCMode.ADC_12BIT_STREAMING:
                self.packet_parser = None
                self.frame_filter = StreamingFrameFilter()
                print("[DEBUG] StreamingFrameFilter已创建，流式过滤帧头/帧尾")
            else:  # ADC_8BIT_PHASE
                self.packet_parser = None
                self.frame_filter = None
                print("[DEBUG] 8位相位模式，直接显示原始数据")
            
            # 启动采集线程
            self.acq_thread = AcquisitionThread(self.device)
            self.acq_thread.new_data.connect(self.on_new_data)
            self.acq_thread.statistics.connect(self.on_statistics)
            self.acq_thread.error.connect(self.on_error)
            self.acq_thread.start()
            
            # 更新UI
            self.connect_action.setEnabled(False)
            self.disconnect_action.setEnabled(True)
            self.adc_mode_combo.setEnabled(False)
            self.hide_no_device_message()
            self.statusBar().showMessage(f"已连接到设备: {serial_number}", 3000)
            
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self, "连接失败",
                f"无法连接到设备：\n{e}"
            )
    
    def on_disconnect_device(self):
        """断开设备"""
        if self.acq_thread:
            self.acq_thread.stop()
            self.acq_thread.wait()
            self.acq_thread = None
        
        if self.device:
            self.device.close()
            self.device = None
        
        self.device_connected = False
        
        # 更新UI
        self.connect_action.setEnabled(True)
        self.disconnect_action.setEnabled(False)
        self.adc_mode_combo.setEnabled(True)
        self.show_no_device_message()
        self.statusBar().showMessage("设备已断开", 2000)
    
    def on_set_tdms_directory(self):
        """设置TDMS保存目录"""
        directory = QtWidgets.QFileDialog.getExistingDirectory(
            self, "选择TDMS保存目录", self.tdms_save_directory
        )
        if directory:
            self.tdms_save_directory = directory
            self.statusBar().showMessage(f"TDMS保存目录: {directory}", 3000)
    
    def show_no_device_message(self):
        """显示未连接设备提示"""
        if not hasattr(self, 'no_device_label'):
            self.no_device_label = QtWidgets.QLabel(
                "📡 未连接设备\n\n"
                "请从菜单栏选择：设备 → 连接设备\n"
                "或按 Ctrl+O",
                self.centralWidget()
            )
            self.no_device_label.setAlignment(QtCore.Qt.AlignCenter)
            self.no_device_label.setStyleSheet(
                "font-size: 18px; color: #888; padding: 50px;"
            )
            # 设置为独立的浮动窗口样式
            self.no_device_label.setGeometry(
                self.centralWidget().width() // 4,
                self.centralWidget().height() // 4,
                self.centralWidget().width() // 2,
                200
            )
        
        self.no_device_label.show()
        self.no_device_label.raise_()
    
    def hide_no_device_message(self):
        """隐藏未连接设备提示"""
        if hasattr(self, 'no_device_label'):
            self.no_device_label.hide()
    
    def on_start_test_requested(self):
        """Handle START_TEST command from serial control - prepare for auto TDMS recording"""
        # Set flag to wait for first USB data
        self.wait_for_first_usb_data = True
        self.statusBar().showMessage("等待FPGA开始发送数据...", 5000)
        print("[SERIAL] START_TEST command sent, waiting for USB data...")
    
    def start_tdms_recording_auto(self):
        """Automatically start TDMS recording when USB data arrives"""
        if self.tdms_recording:
            # Already recording
            return
        
        try:
            from nptdms import TdmsWriter, RootObject, GroupObject, ChannelObject
            
            # Generate filename: test_001_20250112_143025.tdms
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"test_{self.test_number:03d}_{timestamp}.tdms"
            filepath = os.path.join(self.tdms_save_directory, filename)
            
            # Create TDMS file and write metadata
            root = RootObject(properties={
                "Device": "FT2232H",
                "Sample_Rate_Hz": self.SAMPLE_RATE,
                "ADC_Resolution_bits": 12,
                "Voltage_Min_V": self.VMIN,
                "Voltage_Max_V": self.VMAX,
                "Start_Time": datetime.now().isoformat(),
                "Test_Number": self.test_number
            })
            
            self.tdms_file = open(filepath, 'wb')
            self.tdms_writer = TdmsWriter(self.tdms_file)
            self.tdms_writer.write_segment([root])
            
            self.tdms_recording = True
            self.tdms_sample_count = 0
            self.record_tdms_btn.setChecked(True)
            self.record_tdms_btn.setText("⏹ Stop TDMS")
            
            self.statusBar().showMessage(f"自动录制: {filename}")
            print(f"[AUTO] TDMS recording started: {filepath}")
            
        except Exception as e:
            error_msg = f"无法自动启动TDMS录制: {e}"
            print(f"[ERROR] {error_msg}")
            self.statusBar().showMessage(error_msg, 5000)
            if self.tdms_file:
                self.tdms_file.close()
                self.tdms_file = None
    
    def on_test_done_received(self, sample_count):
        """Handle TEST_DONE response from FPGA"""
        print(f"[SERIAL] TEST_DONE received: {sample_count} samples")
        
        # Auto-stop TDMS recording
        if self.tdms_recording:
            self.stop_tdms_recording()
            print("[AUTO] TDMS recording stopped")
        
        # Increment test number and save
        self.test_number += 1
        self._save_test_number(self.test_number)
        
        # Show completion message
        QtWidgets.QMessageBox.information(
            self,
            "测试完成",
            f"数据采集已完成！\n\n"
            f"FPGA报告样本数: {sample_count}\n"
            f"TDMS文件已保存\n"
            f"测试编号已递增至: {self.test_number:03d}"
        )
        
        self.statusBar().showMessage(f"测试完成: {sample_count} 样本", 5000)
    
    def _load_test_number(self):
        """
        Load test number from configuration file
        
        Returns:
            Test number (default 1 if file doesn't exist)
        """
        config_file = os.path.join(self.tdms_save_directory, '.test_number')
        try:
            if os.path.exists(config_file):
                with open(config_file, 'r') as f:
                    number = int(f.read().strip())
                    print(f"[CONFIG] Loaded test number: {number}")
                    return number
        except Exception as e:
            print(f"[CONFIG] Failed to load test number: {e}")
        
        print("[CONFIG] Using default test number: 1")
        return 1
    
    def _save_test_number(self, number):
        """
        Save test number to configuration file
        
        Args:
            number: Test number to save
        """
        config_file = os.path.join(self.tdms_save_directory, '.test_number')
        try:
            with open(config_file, 'w') as f:
                f.write(str(number))
            print(f"[CONFIG] Saved test number: {number}")
        except Exception as e:
            print(f"[CONFIG] Failed to save test number: {e}")
    
    def closeEvent(self, event):
        """Handle window close"""
        
        # Stop TDMS recording
        if self.tdms_recording:
            self.stop_tdms_recording()
        
        # Stop HDF5 recording
        if self.recording:
            self.stop_recording()
        
        # Stop acquisition
        if self.acq_thread:
            self.acq_thread.stop()
            self.acq_thread.wait(2000)
        
        # Close USB device
        if hasattr(self, 'device') and self.device:
            self.device.close()
        
        # Close serial port
        if hasattr(self, 'serial_manager') and self.serial_manager:
            self.serial_manager.disconnect()
            print("[CLEANUP] Serial port closed")
        
        event.accept()


class DeviceSelectionDialog(QtWidgets.QDialog):
    """设备选择对话框"""
    
    def __init__(self, devices, parent=None):
        super().__init__(parent)
        self.devices = devices
        self.selected_serial = None
        
        self.setWindowTitle("选择 FT2232H 设备")
        self.setModal(True)
        self.resize(500, 300)
        
        layout = QtWidgets.QVBoxLayout(self)
        
        # 说明文字
        label = QtWidgets.QLabel(f"找到 {len(devices)} 个设备，请选择：")
        layout.addWidget(label)
        
        # 设备列表
        self.device_list = QtWidgets.QListWidget()
        for dev in devices:
            item_text = f"{dev['serial']} - {dev['description']}"
            self.device_list.addItem(item_text)
        
        if devices:
            self.device_list.setCurrentRow(0)
        
        self.device_list.itemDoubleClicked.connect(self.accept)
        layout.addWidget(self.device_list)
        
        # 按钮
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)
    
    def get_selected_serial(self):
        """获取选中的设备序列号"""
        current_row = self.device_list.currentRow()
        if current_row >= 0 and current_row < len(self.devices):
            return self.devices[current_row]['serial']
        return ""


def main():
    """Main entry point"""
    
    # Set high DPI scaling
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
    QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
    
    # Create application
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("FT2232H Oscilloscope")
    
    # Set style
    app.setStyle('Fusion')
    
    # Dark palette (optional)
    palette = QtGui.QPalette()
    palette.setColor(QtGui.QPalette.Window, QtGui.QColor(53, 53, 53))
    palette.setColor(QtGui.QPalette.WindowText, QtCore.Qt.white)
    palette.setColor(QtGui.QPalette.Base, QtGui.QColor(25, 25, 25))
    palette.setColor(QtGui.QPalette.AlternateBase, QtGui.QColor(53, 53, 53))
    palette.setColor(QtGui.QPalette.ToolTipBase, QtCore.Qt.white)
    palette.setColor(QtGui.QPalette.ToolTipText, QtCore.Qt.white)
    palette.setColor(QtGui.QPalette.Text, QtCore.Qt.white)
    palette.setColor(QtGui.QPalette.Button, QtGui.QColor(53, 53, 53))
    palette.setColor(QtGui.QPalette.ButtonText, QtCore.Qt.white)
    palette.setColor(QtGui.QPalette.BrightText, QtCore.Qt.red)
    palette.setColor(QtGui.QPalette.Link, QtGui.QColor(42, 130, 218))
    palette.setColor(QtGui.QPalette.Highlight, QtGui.QColor(42, 130, 218))
    palette.setColor(QtGui.QPalette.HighlightedText, QtCore.Qt.black)
    app.setPalette(palette)
    
    # Create and show window
    window = OscilloscopeWindow()
    window.show()
    
    # Run
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()

