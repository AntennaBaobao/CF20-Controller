# CF20 Controller

在 Windows 上通过蓝牙使用华为 CF20 手柄。连接一次后可以在模拟 Vive、模拟 Xbox 360、飞鼠和触摸板鼠标之间切换。方向、灵敏度和按键映射按模式保存。

Vive 模式的朝向来自 CF20 的 3DoF 姿态。控制器显示在按头显朝向估算的右手位置，适合用射线点选 SteamVR 面板以及支持该输入的应用。

## 参考项目

- **CF20 飞鼠。** 参考用 CF20 的姿态控制光标、手柄回正，以及用触摸板控制鼠标的交互方式。 [stardust324/hwvr-cf20-mouse](https://gitee.com/stardust324/hwvr-cf20-mouse)
- **Google Daydream 手柄模拟 Vive。** 参考把蓝牙 3DoF 手柄接入 OpenVR，并在 SteamVR 中呈现为 Vive Wand 的驱动设计。这个项目的手柄是 Google Daydream。CF20 Controller 使用自己的 CF20 蓝牙输入和输出映射。 [krnelpan1c/Daydream-Controller-SteamVR](https://github.com/krnelpan1c/Daydream-Controller-SteamVR)

## 从源码运行

使用 Windows x64、支持 BLE 的蓝牙适配器和带 Tk 的 Python 3.11 或以上版本。先在 PowerShell 中运行以下命令。飞鼠和触摸板鼠标可以直接使用。

```powershell
git clone https://github.com/Antennaa/CF20-Controller.git
cd CF20-Controller
py -3 -m venv .venv
$python = Join-Path $PWD '.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python .\src\main.py
```

1. 退出占用 CF20 的其他工具，按手柄任意键唤醒。
2. 在程序里点「扫描」，选中手柄并点「连接」。如果没有显示 CF20 名称，可勾选「显示其他 BLE 设备」。
3. 看到「收到有效数据」后选择输出模式。点「设置」可为当前模式调整左右翻转、上下翻转、灵敏度和六个按键。点「应用并保存」立即生效。
4. 需要暂时让出鼠标或控制器时，点「暂停输出」。

## 模拟 Vive

先准备 Zig 0.15.2 的 Windows x64 版本。假设已把它加入 PATH，沿用前面设置的 `$python`。 [Zig 下载](https://ziglang.org/download/)

```powershell
& $python .\tools\fetch_deps.py openvr
$zig = (Get-Command zig.exe).Source
.\tools\Build-Driver.ps1 -Zig $zig -Python $python
```

打开 CF20 Controller，点「登记 Vive 驱动」并重启 SteamVR。连接 CF20 后选择「模拟 Vive」，等待状态显示「控制器姿态有效」。在 SteamVR 的「设置 → 启动/关闭 → 管理加载项」可以检查 `cf20vive` 是否启用。

默认扳机点选，Home 打开 SteamVR 主面板，返回键打开应用菜单，音量＋回正，音量－映射到握把。触摸与按压各对应原生 Vive 触控板输入。回正时握稳手柄，面向想设为正前方的方向。移动项目目录前可点「移除 Vive 登记」，再从新位置登记。

## 模拟 Xbox 360

下载用户态客户端库后安装 ViGEmBus，再选择「模拟 Xbox 手柄」。`fetch_deps.py` 下载并校验客户端库。ViGEmBus 需要通过官方安装程序安装。 [ViGEmBus 发行页](https://github.com/nefarius/ViGEmBus/releases/latest)

```powershell
& $python .\tools\fetch_deps.py vigem
```

默认扳机对应 RT，按压触摸板对应 A，滑动触摸板控制右摇杆，返回键对应 B，Home 对应 View。使用 SteamVR 的 Gamepad Support 时，长按 Home 打开主面板，用头部准星瞄准并按扳机点选。

## 飞鼠与触摸板鼠标

飞鼠模式通过转动手柄移动光标。触摸板鼠标模式通过手指滑动移动光标。两种模式默认扳机作左键，触摸板按压作右键，返回键作后退，音量键作滚动。飞鼠模式的 Home 回正，触摸板鼠标模式的 Home 将光标移到主屏中央。

## 构建便携包与测试

先完成 Vive 驱动编译和 Xbox 客户端库下载，再执行打包。输出目录是 `.build\app\dist\CF20-Controller`。使用便携包时保留可执行文件旁的各个文件夹。

```powershell
& $python -m pip install -r requirements-build.txt
.\tools\Build-App.ps1 -Python $python
& $python -m unittest discover -s tests -v
```

`tests/check_vive_driver.py` 使用本机回环和模拟 OpenVR 主机验证驱动加载、姿态、按键和断开。运行该测试需要已经编译的驱动。测试使用 UDP 47620，运行前退出占用该端口的 SteamVR 会话。

## 许可证与依赖

项目自身的代码采用 [MIT 许可证](LICENSE)。第三方组件按各自许可证提供，相关文件见 [third_party](third_party)。

- OpenVR 2.15.6 提供 SteamVR 驱动接口。 [ValveSoftware/openvr](https://github.com/ValveSoftware/openvr/tree/v2.15.6)
- BLE 连接使用 Bleak，Windows 蓝牙后端使用 PyWinRT。 [Bleak](https://github.com/hbldh/bleak) · [PyWinRT](https://github.com/pywinrt/pywinrt)
- Xbox 客户端库取自 vgamepad 0.1.0 发布包，其中的 ViGEmClient 通过 ViGEmBus 创建虚拟 Xbox 360 手柄。 [vgamepad](https://github.com/yannbouteiller/vgamepad) · [ViGEmClient](https://github.com/nefarius/ViGEmClient)
