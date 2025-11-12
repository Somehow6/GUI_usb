FT2232H Oscilloscope - 使用说明
===============================================

项目目录结构：
D:\senhaowang\project\GUI_usb\
├── ftdi_sdk\                    # FTDI驱动库（项目内置）
│   ├── ftd2xx.h
│   └── amd64\
│       └── ftd2xx.lib
└── python_version\              # 主程序目录
    ├── oscilloscope_gui.py      # 主GUI程序
    ├── ft2232_device.py         # Python设备接口
    ├── ft2232_wrapper.c         # C包装器源码
    ├── ft2232_wrapper.dll       # C包装器（已编译）
    ├── ftd2xx.dll               # FTDI驱动DLL
    ├── requirements.txt         # Python依赖清单
    ├── build_wrapper.ps1        # 编译脚本（使用相对路径）
    ├── run.cmd                  # 启动脚本 ⭐
    └── venv\                    # Python虚拟环境

快速开始：
1. 双击运行 run.cmd 启动程序
2. 连接FT2232H设备
3. 点击"连接设备"开始采集数据

特点：
✅ 所有路径使用相对路径，完全独立可移植
✅ FTDI SDK已内置到项目中
✅ 可以整体复制到任何目录使用
✅ 不依赖外部路径配置

开发说明：
- 如需重新编译C包装器，运行 build_wrapper.ps1
- 编译脚本会自动使用项目内的 ftdi_sdk
- 虚拟环境已配置，可直接使用

移植说明：
- 本项目可直接复制到其他目录或计算机
- 复制后无需修改任何配置
- 只需确保已安装Python 3.8+和Visual Studio（如需编译）


