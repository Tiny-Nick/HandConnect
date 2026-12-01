# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 规格：把桌面控制台 + HTTP 服务打成一个「拷走就能用」的目录。

产物 ``dist/HandLink/``：HandLink.exe + _internal/（Qt、opencv、STL、URDF…），
Inno Setup 再把它压成安装包。源码运行完全不受影响——这里只是多一种发行方式。

几个非显然的点：

* 本文件里的相对路径**以 spec 所在目录为基准**（PyInstaller 的规矩），所以全部
  用 SPECPATH 拼成绝对路径，避免 ``tools/pack/tools/pack/entry.py`` 这种重复。
* ``console=False``：不要黑框。桌面壳用 PIPE 抓服务输出，所以服务子进程照样能
  把日志吐回来（``sys.stdout`` 是管道，不是 None）。
* ``handlink.service`` 必须写进 hiddenimports：``handlink/__init__.__getattr__``
  是用 import_module 动态取的，静态分析看不到。
* qfluentwidgets / qframelesswindow 带资源（字体、图标 svg），没有官方 hook，
  用 collect_data_files 手动收。
* 只收 CAN 驱动 DLL，不收 pkg/ 里那 425 MB 的厂家 Java 包。
"""
import os

from PyInstaller.utils.hooks import collect_data_files

APP_NAME = "HandLink"

PACK = SPECPATH                                  # …/tools/pack
ROOT = os.path.dirname(os.path.dirname(PACK))    # 仓库根
SRC = os.path.join(PACK, "entry.py")


def rel(*parts):
    """仓库根下的绝对路径。"""
    return os.path.join(ROOT, *parts)


datas = [
    # 三维视图与网页版共用同一批 STL / URDF / 碰撞代理
    (rel("handlink", "static"), os.path.join("handlink", "static")),
    # 摄像头手势识别的 mediapipe 模型（7.5 MB，缺了相机页的识别会退化成「未安装模型」）
    (rel("handlink", "models"), os.path.join("handlink", "models")),
    # 臂姿态存档的出厂默认值（安装版会把它复制到用户目录，见 runtime.data_dir）
    (rel("handlink", "config"), os.path.join("handlink", "config")),
]

# ZLG USBCAN 驱动：只要 DLL，.lib/.h 不用带
_CAN_SRC = rel("pkg", "LG-603", "src", "main", "resources", "native", "Windows-x86_64")
_CAN_DST = "pkg/LG-603/src/main/resources/native/Windows-x86_64"
for _dll in ("ECanVci64.dll", "ControlCAN.dll", "ControlCANFD.dll", "CHUSBDLL64.dll"):
    datas.append((os.path.join(_CAN_SRC, _dll), _CAN_DST))

datas += collect_data_files("qfluentwidgets")
datas += collect_data_files("qframelesswindow")

a = Analysis(
    [SRC],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=["handlink.service"],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter", "unittest", "pydoc", "doctest", "pytest",
        "matplotlib", "IPython", "notebook", "jupyter",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
        "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtQuick3D",
        "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
        "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtTest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=rel("tools", "launcher", "HandLink.ico"),
    version=rel("tools", "launcher", "version.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)
