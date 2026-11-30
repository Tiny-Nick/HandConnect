"""HandLink 桌面控制台入口。

两种用法：

    python -m desktop                 # 正常启动，自动探测并拉起服务
    python -m desktop --screenshot x.png --page overview

``--screenshot`` 只用于开发时检查界面，不启动服务、不弹托盘，渲染完就退出。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
from qfluentwidgets import Theme, setTheme

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from desktop import runtime          # type: ignore
    from desktop.ui import MainWindow    # type: ignore
else:
    from . import runtime
    from .ui import MainWindow


DEMO_STATUS = {
    "health": {
        "ok": True,
        "bus": "can",
        "uptime_s": 128.4,
        "recording": False,
        "camera": {"running": True, "fps": 29.8, "size": [640, 480],
                   "recognition": True},
    },
    "hand": {
        "bus": "can",
        "connected": True,
        "frames": 18342,
        "hand_id": "0x64",
        "calibrated": True,
        "detail": "",
    },
    "arm": {
        "online": True,
        "enabled": True,
        "joints": [12.4, -35.2, 48.1, 6.8, 21.5, -3.2],
        "speed_scaling": 20,
        "mode_name": "使能空闲",
        "error": None,
    },
}

DEMO_LOG = [
    "[shell] 启动方式：真机 CAN · 臂 192.168.5.1",
    "handlink 服务已启动: http://127.0.0.1:8766",
    "协作臂:   192.168.5.1 已连上（30004 反馈）",
    "演示页:   http://127.0.0.1:8766/demo",
    "三维臂:   http://127.0.0.1:8766/arm3d",
    "摄像头页: http://127.0.0.1:8766/camera",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HandLink 桌面控制台")
    parser.add_argument("--screenshot", metavar="PNG",
                        help="渲染一张界面截图后退出（开发用）")
    parser.add_argument("--page",
                        choices=["overview", "hand", "camera", "arm", "log", "settings"],
                        default="overview", help="截图时打开哪一页")
    parser.add_argument("--shot-delay", type=int, default=1200, metavar="MS",
                        help="截图前等待多久（三维页要等 STL 加载，给 6000）")
    parser.add_argument("--demo", action="store_true",
                        help="用示例数据填充状态卡，不启动服务")
    parser.add_argument("--no-autostart", action="store_true",
                        help="打开窗口但不自动启动服务")
    parser.add_argument("--size", metavar="WxH",
                        help="指定窗口尺寸，例如 1200x900（截图或大屏用）")
    parser.add_argument("--theme", choices=["light", "dark", "auto"], default="light",
                        help="配色，默认 light；dark/auto 在部分 Windows 上对比度不佳")
    args = parser.parse_args(argv)

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("HandLink")
    app.setApplicationDisplayName("HandLink 控制台")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    setTheme(Theme.LIGHT if args.screenshot else
             {"light": Theme.LIGHT, "dark": Theme.DARK, "auto": Theme.AUTO}[args.theme])

    cfg = runtime.load_config()
    shooting = bool(args.screenshot)
    win = MainWindow(cfg,
                     autostart=not (args.no_autostart or shooting or args.demo),
                     demo=args.demo or shooting)
    win.show()
    if args.size:
        try:
            width, _, height = args.size.lower().partition("x")
            win.resize(int(width), int(height))
        except ValueError:
            print(f"尺寸看不懂：{args.size}，应为 1200x900")

    if shooting:
        win.apply_status(DEMO_STATUS)
        if args.page == "log":
            for line in DEMO_LOG:
                win.logPage.append(line)
            win.switchTo(win.logPage)
        elif args.page == "settings":
            win.switchTo(win.settingsPage)
        elif args.page == "hand":
            win.handPage.demo_fill()
            win.switchTo(win.handPage)
        elif args.page == "camera":
            win.cameraPage.demo_fill()
            win.switchTo(win.cameraPage)
        elif args.page == "arm":
            win.switchTo(win.armPage)
        else:
            win.switchTo(win.overview)

        def capture() -> None:
            target = Path(args.screenshot).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            ok = win.grab().save(str(target))
            print(f"screenshot {'saved' if ok else 'failed'}: {target}")
            app.quit()

        QTimer.singleShot(max(200, args.shot_delay), capture)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
