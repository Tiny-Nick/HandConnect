# HandLink 桌面控制台

PySide6 + PySide6-Fluent-Widgets 做的本地控制台。它负责**启动、监控、停止**本地
`handlink` 服务，并把原来网页里的功能页搬进了客户端：控制台、手部控制、摄像头、
三维机械臂。日常使用不再需要打开浏览器，网页只作为对照入口留在按钮上。

![控制台](docs/overview.png)

![手部控制](docs/hand.png)

![摄像头](docs/camera.png)

![三维机械臂](docs/arm.png)

## 装依赖

**推荐：装在项目内的 `.venv` 里**，不动系统 Python，换机器也好清理。直接双击
`启动HandLink控制台.bat` 也会走这条路——没依赖时它会问一句就自动建环境、装依赖。

```bash
python -m venv .venv
.venv\Scripts\python.exe -m pip install PySide6 PySide6-Fluent-Widgets opencv-python
```

已经装好（本仓库 `.venv` 里就是这套），验证一下：

```bash
.venv\Scripts\python.exe -c "import PySide6, qfluentwidgets, cv2; from PySide6.QtOpenGLWidgets import QOpenGLWidget; print('ok')"
```

也可以装在全局环境里，只是所有项目共用一套：

```bash
python -m pip install PySide6 PySide6-Fluent-Widgets
```

PySide6 约 300 MB，第一次装会慢一点。国内网络可以加镜像：

```bash
python -m pip install -i https://mirrors.aliyun.com/pypi/simple PySide6 PySide6-Fluent-Widgets
```

> 实测组合：Python 3.13 + PySide6 6.12.0 + PySide6-Fluent-Widgets 1.11.3。
> 如果 `PySide6-Fluent-Widgets` 拉 `PySide6` 元包时被环境拦截，可以
> `pip install --no-deps PySide6-Fluent-Widgets`，再单独确认 `darkdetect` 和
> `PySideSix-Frameless-Window` 已存在。
>
> **别用应用商店版 Python 装 PySide6**：商店版的用户目录形如
> `C:\Users\你\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\local-packages\...`，
> 加上 PySide6 自己的 `PySide6\qml\...` 长路径会超 260 字符，pip 会报
> `OSError: [Errno 2] No such file or directory`（提示 enable long paths）。
> 要么用 python.org 官方版，要么像上面那样建 `.venv`（路径短）。

## 运行

**同学用：直接下安装包。** [Releases](https://github.com/Tiny-Nick/HandConnect/releases)
里的 `HandLink-Setup-1.0.0.exe` 自带 Python / Qt / opencv，双击装完就能用，不需要管理员，
也不需要本机有 Python。装到 `%LOCALAPPDATA%\Programs\HandLink`，用户数据在
`%LOCALAPPDATA%\HandLink`。

**自己从源码跑：双击仓库根目录的 `HandLink.exe`**（生成过一次之后）——不弹黑框、不跑检查，
直接出窗口。它是个 PyInstaller 打包的启动器（`tools/launcher/`）：向上找到项目根，优先用
`.venv\Scripts\pythonw.exe` 起 `-m desktop`，自己等 4 秒确认没崩就退出。`.venv` 不存在
或进程秒退时，它会弹框说明原因，并能一键调起安装脚本。

第一次（或换机器后）仍然双击 **`启动HandLink控制台.bat`**：它会按顺序找解释器：项目内
`.venv` → 系统里已装好依赖的 Python → 都没有就问你一句，自动建 `.venv` 装依赖。
想从命令行起：

```bash
.venv\Scripts\python.exe -m desktop
```

重新生成 exe（改了启动器、换图标、或要发给同学）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\launcher\build.ps1
```

`*.exe` 不进版本库。启动器**不打包 PySide6**：它调用同一份 `.venv`，所以拷给别人时要么
连 `.venv` 一起给（体积大），要么让对方跑一次 bat。图标由 `tools/launcher/make_icon.py`
用 Qt 现画（不依赖 Pillow）。

（装在全局环境里的话 `python -m desktop` 也行。）

启动逻辑在 `desktop/launch.ps1` 里（bat 只是三行转发，纯 ASCII：带中文的 .bat 在
`chcp 65001` 下会被 cmd 解析错乱，会莫名生成怪名字的文件）。想确认到底挑了哪个
解释器、依赖齐不齐：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File desktop\launch.ps1 -Check
```

输出像是在用哪个 Python、版本、依赖是否齐全，最后一行是「选用」。

首次启动会做三件事：探一次 CAN 适配器、探一次协作臂 29999、找一个空闲端口，
然后拉起服务。探测失败不阻塞启动，会退回仿真并把原因写在概览页和日志页。

## 界面

| 页面 | 内容 |
| --- | --- |
| 控制台 | 启动参数 + 启停；协作臂面板（速度倍率 / 使能 / 下使能 / 归位 / 停止 / 拖动示教 / 清报警）；灵巧手快捷动作；四张状态卡；最近输出 |
| 手部控制 | 原生：手部姿态示意图、逐指滑块、连接 / 重连真手、预设动作、AI 自然语言、录制与统计 |
| 摄像头 | 原生：MJPEG 实时画面、设备与取流方式、旋转 / 镜像 / 分辨率、框选机械手、MediaPipe 识别、麦克风录音与电平 |
| 三维机械臂 | 原生 OpenGL：原厂 STL、正解摆位、完整工位；右栏顶部一行状态 + 常驻臂控制，下面「关节 / 姿态 / 动作」三个标签页 |
| 日志 | 服务进程的 stdout / stderr，支持清空、复制、打开日志目录、自动滚动 |
| 设置 | 启动参数、行为开关、环境版本；保存到 `desktop/config.json` |

设计上有一条硬规则：**界面不直接碰硬件**。服务进程已经独占 CAN、相机和协作臂，
界面再开一份会打架。所以四个页面都通过 HTTP 调 `handlink serve` 的同一套接口，
和网页版行为必然一致。

- 手部、相机是**原生控件**：`QPainter` 画姿态，`QNetworkAccessManager` 解 MJPEG 的
  multipart 帧，不走浏览器，也不额外起线程。
- 手部拖动是**攒一帧再发**：滑块 70 ms 防抖，客户端把攒下的手指合成一条 `/pose`，
  服务端只写这次动过的那几路（其余保持原位）。以前一根一根发、每根 10 ms，
  六根手指时最后那根要等三百多毫秒，看起来就是「拖了没反应」。
- 三维是**原生 `QOpenGLWidget`**（`desktop/armscene.py`）：直接读
  `handlink/static/nova/*.STL`（和网页同一批原厂模型），按 `kin.py` 的关节原点
  做正解、白壳蓝罩刷顶点色，轨道相机 / 滚轮缩放 / 右键平移都是自己算的。
  工位（桌面、防护栏、相机立柱、料盒、操作员、禁入区）从 `/arm/cell` 拉同一份
  数据现搭：长方体 / 圆柱 / 胶囊各写了一遍三角面生成；禁入区只在地面画一圈细红线。
  这里试过三种画法：半透明圆柱面（半径 0.5 m 铺开就是半屏粉雾）、带立柱的线框
  「笼子」（贴着相机看是一束竖划痕）、最后落到地面圈。
  界面里不再有 Chromium 进程，也不再需要 `PySide6-WebEngine`。
  网页版还留着的功能（二维手绘轨迹、相机画面叠加、拖动示教、SSM 面板）目前
  仍要开浏览器对照，原生这边按需再补。
- 「网页版」按钮仍然保留，用于对照排查；默认用 **Edge 应用窗口**（`--app`，没有
  地址栏），找不到 Edge 就退回默认浏览器。**启动时不再自动拉起浏览器**，
  `auto_open` 默认 `false`。
- 关闭窗口默认**最小化到托盘**，服务继续跑；托盘右键可退出。不想要这个行为就到设置里关掉。
- 如果端口上已经有一个 handlink 服务（比如命令行起的），桌面壳会**接管监控**而不是再起一个；
  这种情况下「停止」不会去杀那个外部进程。

## 安全相关

真机上踩过的坑，这几条不是可选项：

- **自动动作前先压速度**。控制器的 SpeedFactor 跨会话保留，原厂软件调过 100% 我们从
  外面看不到；归位这种大跨度 MovJ 全速跑一次就会报警。`/arm/home`、`/arm/action`、
  `/arm/joints`（apply=1）下发前都会 `speed_factor(min(请求值, 30%))`，归位还会按算好的
  分段路径先抬后走。客户端滑条同样限制在 1~30%。
- **清报警不用切模式**。`POST /arm/clear` 先发 `ClearError()`；控制器以「不持有控制权 /
  控制源不是 TCP」拒绝时，自动补一次 `RequestControl()` 再清。两次都失败会带回控制器
  原话，并提示哪些报警必须人工排除（碰撞物、急停、安全门）。
- **危险动作二次确认**：归位、进入拖动示教、组动作「下发到真机」都会弹确认框；
  「停止」不弹——它的价值就是一点就停。
- **下发前先看模式**。报警未清、下使能、拖动示教（模式 6）这三种状态下发 MovJ 一定会
  失败，控制器还会顺手把使能掉下来——看着就是「执行中→变回下使能」。现在
  `_prepare_motion()` 先读 30004：有报警直接回「先清报警」，未使能回「先点使能」，
  模式 6 就先 `StopDrag()` 再走，并把这些都写进日志。
- **大跨度关节拆段，而且每段都折回 ±180**。J6 绕线后可能累计到 -355°，直接归零时
  控制器走「最短路径」会往 -360 撞限位（错误码 75）。现在的做法是：闸门只过一次，
  拿到连续的 `planned` 后拆成 **≤60°** 的小段，**每段目标折回 (-180, 180]** 再发。
  这样相邻两段的差永远是那个小的正数，控制器不会去走「更近」的反方向。
  先前按 150° 拆、每段再过一次闸门，绕线模块会把 -205° 又折成 +154.8°，
  控制器就规划到 -356.9° 报警（2026-12-01 实测）。
- **贴着限位就不发 MovJ**。有任何一轴停在限位 3° 以内、这次又不打算动它，控制器会
  把整条命令拒掉（-7）。`arm_move` 会提前拦下并提示：先「归位」（自动解缠）或用
  「拖动示教」把它掰出来。目标与当前一致时直接回「已经在这个姿态」，不发指令。
- **停止是真能停的软件停**。`/arm/stop` 先置停止事件，再**重试 4 次**打开 29999
  （连接超时压到 1.2 s）发 `Stop()`。之所以要重试：控制口同一时刻只允许一个客户端，
  以前 `wait=True` 会一直占着 29999 轮询 `GetAngle()`，急停根本连不进去（12-01 现场：
  连点停止全是 `连不上 192.168.5.1:29999 (timed out)`）。现在运动改为
  `move_joints(wait=False)` + 发完立刻 `close()`，用 30004 的实时关节角判断到位，
  控制口始终是空闲的。替代不了硬件急停按钮，但至少点下去能在几十毫秒内停下。
  30004 反馈断了也**照样发 Stop()**——反馈只是"看得见"，控制口才是"喊停"。
- **日志绝不能把指令打死**。12-01 的「下发/停止/归位全是 `[Errno 22] Invalid argument`」
  根本不是通信问题：桌面壳退出后服务进程还在跑，它继承的 stdout 是根没人读的管道，
  每条 `print(flush=True)` 都抛 `OSError(22)`，而 `_arm_log` 就在指令前面。
  现在日志先落 `desktop/logs/service-YYYYMMDD.log`，stdout 外面还包了一层
  `_SafeStream`（写失败就丢，绝不向上抛）。回归测试见 `tests/test_service_log.py`，
  端到端复现见 `tools/check_broken_pipe.py`。
- **起点越线也能退出去（脱困模式）**。如果当前姿态离障碍物已经小于 30 mm 红线，
  标准闸门会把「归位」和「转关节」一起拦死——臂就再也动不了了（12-01：手离相机立柱
  5.6 mm，界面上只剩一句 HTTP 422）。现在起点越线时把红线临时压到「现在 − 2 mm」，
  只放行**不更靠近**的路径，并在日志里写明「按脱困模式下发」。
- **指令发出去了但臂没动会自动补发**。每段 `MovJ` 发完就 `close()` 让出 29999；万一
  固件把「客户端断开」当成撤销队列，`_wait_arrival` 会在 2.5 s 内认出 `stalled`
  （关节一动不动），`_run_stage` 重连再发一次，还不动就明确报「补发也没起」。

## 配置

`desktop/config.json`（首次保存设置时生成）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `mode` | `auto` | `auto` 自动探测 / `sim` 仅仿真 / `can` 真机 CAN |
| `port` | `8766` | 服务端口；被占用时服务会报错，不会自动换端口 |
| `arm_ip` | `192.168.5.1` | 协作臂地址；可达才连 30004 |
| `data_root` | 仓库根 | 传给 `handlink --root`，点位 / 动作 / 录制都从这里找 |
| `auto_start` | `true` | 打开应用就启动服务 |
| `auto_open` | `false` | 服务就绪后自动打开网页控制台（默认关，只留按钮入口） |
| `edge_app` | `true` | 用 Edge 应用窗口打开 |
| `minimize_to_tray` | `true` | 关闭窗口时最小化到托盘 |

## 日志

`desktop/logs/shell-YYYYMMDD.log`，服务输出和桌面壳自己的提示都写在这里。
界面上的「日志」页是同一份内容的实时视图，超过 3000 行会截断显示，文件不截断。

**安装版的日志在 `%LOCALAPPDATA%\HandLink\desktop\logs`**（程序目录是只读的，见
`runtime.data_dir()`），文件名规则完全一样。

服务进程自己另外落一份 `desktop/logs/service-YYYYMMDD.log`（`handlink/service.py`
的 `log_line()`）：桌面壳关掉、管道断了以后，shell 日志就收不到了，那份文件还在写。
排「指令到底发出去没有」先看它。

桌面壳启动时会拿 `/health` 里的 `build` 和自己的构建指纹比对：端口上跑的是**旧代码**
（比如上次会话遗留的进程）就先 `taskkill` 掉再重新拉起，不会静悄悄地连到昨天的服务上。

手部页、相机页、三维页原来各有一块「接口日志」小窗，现在统一发 `logLine` 信号进
这一份日志（前缀 `[hand]` / `[camera]` / `[arm]`），概览页的「最近输出」也会同步显示。
臂的每条指令（当前角度、目标、分段、被拦原因、清报警结果）都带 `[arm]` 前缀，
事后排查直接搜这个前缀。

## 已知限制

- **不打包**：按约定只从源码运行，需要本机有 Python 3.10+ 和上面两个包。
- **三维页依赖 OpenGL**：`QOpenGLWidget` 需要显卡驱动支持 OpenGL 2.0 以上。
  远程桌面 / 虚拟机里可能拿不到硬件加速，这时页面会显示「三维视图初始化失败」，
  其余页面照常，可以退回浏览器看 `/arm3d`。
- **相机需要 opencv**：`/camera/devices` 的设备探测和取流都走 `cv2`，缺了只能返回空
  列表（启动脚本现在会一起装 `opencv-python`）。相机页会分开显示「注册表里有几个设备」
  和「能开几路流」：如果设备在、流为 0，是驱动/占用问题（MSMF 报
  `Failed to activate media source`），把 USB 重新插一遍、关掉其它占用相机的程序；
  奥比中光的 RGB 与深度是两个设备，建议直连主板，不要过 Hub。
- **相机只有一路**：客户端只有一个相机页，服务端也只有一份 `Camera` 实例；网页里的
  魔方视觉仍在（`/vision`），和相机页同时用会互相改配置。客户端暂时没有视觉页。
- **窗口不用 Mica**：`FluentWindow` 默认在 Win11 打开 Mica——窗口底色变全透明，由 DWM
  画一层模糊的桌面壁纸，而页面本身也是透明的。桌面颜色一深，整扇窗就灰蒙蒙、左侧导航
  发黑、文字对比度掉下来。`MainWindow.__init__` 里已 `setMicaEffectEnabled(False)`，
  改用不透明底色。默认 `light`；`--theme dark` / `auto` 也验过，卡片与文字对比正常。
- **SpinBox 工作区**：qfluentwidgets 1.11.3 的 `SpinBox` 在 Qt 6.12 下会把内部输入框压成
  1 px，端口输入已改用带 `QIntValidator` 的 `LineEdit`。
- **内存**：三维页不再额外起 Chromium 进程（那版约 +150 MB）。现在只多出 STL 网格和
  几份 GL 缓冲，量级几十 MB，几何一次性传上显存后就不再动。
- **许可证**：PySide6-Fluent-Widgets 是 GPLv3，内部社团使用没问题；对外分发需遵守 GPL
  或购买商业授权。
- **单实例**：没有做应用级单实例锁；重复双击会各开一个窗口，但第二个会接管已有服务。

## 开发用参数

```bash
python -m desktop --screenshot out.png --page camera --size 1280x840
python -m desktop --screenshot out.png --page hand
python -m desktop --screenshot out.png --page arm --shot-delay 6000   # 等 STL 加载
```

`--page` 支持 `overview / hand / camera / arm / log / settings`。
截图模式不启动服务，相机页会用 `demo_fill()` 画一张示例画面。
