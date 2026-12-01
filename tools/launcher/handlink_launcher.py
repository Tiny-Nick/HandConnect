"""HandLink 启动器：双击 HandLink.exe 就起控制台，不弹黑框、不跑 PowerShell。

它自己不 import PySide6（不然 exe 会胖到 100 MB+），只做四件事：

1. 从 exe 所在目录往上找仓库根（含 ``desktop/app.py`` 的那一层），
   所以 exe 放在仓库根、放桌面快捷方式、甚至放进 ``tools/`` 都能找到；
2. 优先用 ``.venv\\Scripts\\pythonw.exe``（无控制台），没有就退到 ``python.exe``
   并靠 ``CREATE_NO_WINDOW`` 藏窗口；
3. 用 ``-m desktop`` 起 GUI 进程，**不等待**——它跑它的，启动器自己退出；
4. 起不来（没装依赖 / 解释器路径不对）时弹一个说明框，并可以直接调起
   ``启动HandLink控制台.bat`` 去装依赖，而不是像 pythonw 那样静默死掉。

参数原样透传：``HandLink.exe --page arm`` 等价于 ``python -m desktop --page arm``。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

APP_TITLE = "HandLink 控制台"
INSTALL_BAT = "启动HandLink控制台.bat"
#: 启动后观察这么久：进程还活着就当成功；提前退出且非 0 才报错。
EARLY_EXIT_S = 4.0


# ------------------------------------------------------------------ 找根目录
def app_root(start: Optional[Path] = None) -> Optional[Path]:
    """向上找「含 desktop/app.py 和 handlink/service.py」的目录。

    ``start`` 只给测试用；正常情况从 exe（或本文件）所在目录往上找。
    """
    if start is None:
        if getattr(sys, "frozen", False):
            start = Path(sys.executable).resolve().parent
        else:
            start = Path(__file__).resolve().parent
    for base in [Path(start).resolve(), *Path(start).resolve().parents][:6]:
        if (base / "desktop" / "app.py").is_file() and (base / "handlink").is_dir():
            return base
    return None


def find_python(root: Path) -> Optional[Path]:
    """项目自带的解释器。优先 pythonw（没有控制台窗口）。"""
    for name in ("pythonw.exe", "python.exe"):
        candidate = root / ".venv" / "Scripts" / name
        if candidate.is_file():
            return candidate
    return None


# ------------------------------------------------------------------ 弹窗
def _msg(text: str, yes_no: bool = False) -> bool:
    """Windows 消息框；返回是否点了「是」。非 Windows 直接打印。"""
    if os.name != "nt":
        print(text, file=sys.stderr)
        return False
    flags = 0x00000004 if yes_no else 0x00000000      # MB_YESNO / MB_OK
    flags |= 0x00000010 | 0x00010000                  # MB_ICONERROR | MB_SETFOREGROUND
    code = ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, flags)
    return code == 6                                  # IDYES


def run_installer(root: Path) -> None:
    """调起原来的安装/启动脚本（用户点「是」才走这里）。"""
    bat = root / INSTALL_BAT
    if not bat.is_file():
        _msg(f"没找到 {INSTALL_BAT}，请把 HandLink.exe 放回项目根目录再试。")
        return
    try:
        subprocess.Popen(["cmd", "/c", "start", "", str(bat)], cwd=str(root))
    except OSError as exc:
        _msg(f"调起安装脚本失败：{exc}")


# ------------------------------------------------------------------ 主流程
def main(argv: List[str]) -> int:
    root = app_root()
    if root is None:
        _msg("没找到 HandLink 项目目录。\n\n"
             "请把 HandLink.exe 放在项目根目录（和 启动HandLink控制台.bat 同一层），"
             "或者右键它建一个快捷方式。")
        return 2

    python = find_python(root)
    if python is None:
        if _msg("还没装运行环境（.venv 不存在）。\n\n"
                "现在就运行 启动HandLink控制台.bat 安装吗？\n"
                "（第一次要联网下载约 120 MB，装完以后双击 HandLink.exe 就能直接开）",
                yes_no=True):
            run_installer(root)
        return 3

    return launch(root, argv)


def launch(root: Path, argv: List[str]) -> int:
    """在已知项目根的前提下把 GUI 拉起来（``main`` 找完根就调它）。"""
    python = find_python(root)
    if python is None:
        return 3
    flags = 0
    if os.name == "nt":
        # CREATE_NO_WINDOW：即使退回 python.exe 也不弹黑框
        # CREATE_NEW_PROCESS_GROUP：Ctrl+C / 关掉启动器不会连带杀 GUI
        flags = 0x08000000 | 0x00000200
    cmd = [str(python), "-m", "desktop", *argv]
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.Popen(cmd, cwd=str(root), env=env,
                                creationflags=flags, close_fds=True)
    except OSError as exc:
        _msg(f"启动失败：{exc}\n\n解释器：{python}")
        return 4

    try:
        code = proc.wait(timeout=EARLY_EXIT_S)
    except subprocess.TimeoutExpired:
        return 0                       # 还在跑，正常
    if code == 0:
        return 0                       # --screenshot 之类自己退出了
    if _msg(f"控制台启动后立刻退出了（代码 {code}）。\n\n"
            "多半是依赖没装全或显卡驱动不支持 OpenGL。\n"
            "点「是」运行 启动HandLink控制台.bat，那里能看到完整报错。",
            yes_no=True):
        run_installer(root)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
