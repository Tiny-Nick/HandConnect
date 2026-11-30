"""桌面外壳的运行时：配置、服务进程、状态轮询、设备探测。

这一层不碰 ``handlink`` 的内部状态，只做三件事：

* 用子进程起 ``python -m handlink serve``，退出时确保进程被收干净；
* 通过 ``/health``、``/hand/status``、``/arm/state`` 三个只读接口取状态；
* 启动前探一次 CAN 和协作臂，失败就退回仿真，并把原因原样带回界面。

桌面壳和 HTTP 服务之间只有这一条边界，网页端、插件端看到的仍是同一个服务。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, QThread, Signal

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "desktop" / "config.json"
LOG_DIR = ROOT / "desktop" / "logs"

DEFAULT_CONFIG: Dict[str, Any] = {
    "mode": "auto",              # auto | sim | can
    "port": 8766,
    "arm_ip": "192.168.5.1",
    "data_root": str(ROOT),
    "auto_start": True,
    # 默认**不**自动拉起浏览器：网页是可以留的入口，但每次开机弹一个 Edge 窗口
    # 很烦，而且大部分操作在原生界面里已经能做。要的话到设置里打开。
    "auto_open": False,
    "edge_app": True,
    "minimize_to_tray": True,
}


# ------------------------------------------------------------------ 配置

def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            cfg.update({k: v for k, v in raw.items() if k in DEFAULT_CONFIG})
    except FileNotFoundError:
        pass
    except Exception:
        # 配置坏了不该阻止启动，用默认值，界面上会提示一次
        pass
    return cfg


def save_config(cfg: Dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {k: cfg.get(k, v) for k, v in DEFAULT_CONFIG.items()}
    CONFIG_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ 只读探测

def http_json(url: str, timeout: float = 0.6) -> Optional[Dict[str, Any]]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def service_health(port: int, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
    return http_json(f"http://127.0.0.1:{port}/health", timeout=timeout)


def tcp_reachable(host: str, port: int, timeout: float = 0.45) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def detect_can(project_root: Path = ROOT) -> tuple[bool, str]:
    """打开一次适配器再关掉，只回答「在不在」。

    设备类型必须用 4（GCAN USBCAN-I），``hardware.probe_can`` 的默认值 21
    是另一款适配器，用它探会得到假阴性。
    """
    try:
        from handlink import hardware
    except Exception as exc:  # noqa: BLE001
        return False, f"无法载入 handlink：{exc}"

    try:
        dll = hardware.find_can_dll(project_root / "pkg")
    except Exception as exc:  # noqa: BLE001
        return False, f"查找 CAN 驱动失败：{exc}"
    if not dll:
        return False, "未找到 ECanVci64.dll"

    try:
        info = hardware.probe_can(Path(dll), device_type=4)
    except Exception as exc:  # noqa: BLE001
        return False, f"CAN 探测异常：{exc}"
    if info.get("opened"):
        return True, ""
    reason = str(info.get("error") or "").strip()
    if not reason:
        reason = "适配器无应答（未插或被其它程序占用）"
    return False, reason[:120]


@dataclass
class LaunchPlan:
    args: List[str]
    summary: str
    can_ok: bool = False
    can_detail: str = ""
    arm_ok: bool = False
    arm_detail: str = ""


def plan_launch(cfg: Dict[str, Any]) -> LaunchPlan:
    """按配置组装 serve 参数，并给出探测摘要。"""
    port = int(cfg.get("port") or 8766)
    root = Path(str(cfg.get("data_root") or ROOT))
    mode = str(cfg.get("mode") or "auto")
    arm_ip = str(cfg.get("arm_ip") or "").strip()

    args = [sys.executable, "-u", "-m", "handlink", "--root", str(root),
            "serve", "--host", "127.0.0.1", "--port", str(port)]

    can_ok, can_detail = (False, "")
    arm_ok, arm_detail = (False, "")

    if mode == "auto":
        can_ok, can_detail = detect_can(root)
        if can_ok:
            args.append("--bus")
            args.append("can")
        if arm_ip:
            arm_ok = tcp_reachable(arm_ip, 29999)
            if arm_ok:
                args.extend(["--arm", arm_ip])
            else:
                arm_detail = f"{arm_ip}:29999 不可达"
    elif mode == "can":
        args.extend(["--bus", "can"])
        can_ok, can_detail = detect_can(root)
        if arm_ip:
            arm_ok = tcp_reachable(arm_ip, 29999)
            if arm_ok:
                args.extend(["--arm", arm_ip])
            else:
                arm_detail = f"{arm_ip}:29999 不可达"
    else:  # sim
        can_detail = "手动选择仿真"
        arm_detail = "手动选择仿真"

    bits = []
    bits.append("真机 CAN" if (mode == "can" or can_ok) else "仿真总线")
    if arm_ok:
        bits.append(f"臂 {arm_ip}")
    elif mode != "sim":
        bits.append("臂未连")
    summary = " · ".join(bits)
    return LaunchPlan(args, summary, can_ok, can_detail, arm_ok, arm_detail)


# ------------------------------------------------------------------ 服务进程

class ServiceManager(QObject):
    """管理 ``python -m handlink serve`` 子进程。

    输出用一条独立线程读，避免 GUI 线程被阻塞；退出时会先 terminate，
    Windows 上再兜底 taskkill /T，确保 CAN 适配器被释放。
    """

    logLine = Signal(str)
    stateChanged = Signal(str, str)   # state, detail
    exited = Signal(int)

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.proc: Optional[subprocess.Popen] = None
        self.external = False
        self._reader: Optional[threading.Thread] = None
        self._gen = 0

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, args: List[str], cwd: Path) -> None:
        if self.running:
            return
        self.external = False
        self._gen += 1
        gen = self._gen

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

        self.proc = subprocess.Popen(
            args, cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=flags,
            bufsize=0,
        )
        self._reader = threading.Thread(
            target=self._pump, args=(self.proc, gen), daemon=True)
        self._reader.start()
        self.stateChanged.emit("starting", f"服务启动中（PID {self.proc.pid}）…")

    def _pump(self, proc: subprocess.Popen, gen: int) -> None:
        stream = proc.stdout
        if stream is not None:
            while True:
                raw = stream.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                if text:
                    self.logLine.emit(text)
        code = proc.wait()
        if gen != self._gen:
            return
        self.proc = None
        detail = "服务已停止" if code == 0 else f"服务异常退出（代码 {code}）"
        self.stateChanged.emit("stopped" if code == 0 else "error", detail)
        self.exited.emit(code)

    def stop(self, timeout: float = 4.0) -> None:
        proc = self.proc
        if proc is None:
            return
        self._gen += 1          # 让 _pump 不再重复发状态
        self.proc = None
        self.external = False
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=timeout)
        except Exception:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            else:
                try:
                    proc.kill()
                except Exception:
                    pass
        self.stateChanged.emit("stopped", "服务已停止")


# ------------------------------------------------------------------ 状态轮询

class StatusPoller(QThread):
    """每秒取一次只读状态；服务没起时安静地返回空字典。"""

    updated = Signal(dict)

    def __init__(self, port: int, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.port = int(port)
        self._stop = False

    def run(self) -> None:  # noqa: D401
        base = f"http://127.0.0.1:{self.port}"
        while not self._stop:
            health = http_json(base + "/health", 0.6)
            data: Dict[str, Any] = {"health": health}
            if health:
                data["hand"] = http_json(base + "/hand/status", 0.6) or {}
                data["arm"] = http_json(base + "/arm/state", 0.8) or {}
            if not self._stop:
                self.updated.emit(data)
            for _ in range(10):
                if self._stop:
                    break
                self.msleep(100)

    def stop(self) -> None:
        self._stop = True
        self.wait(1500)


# ------------------------------------------------------------------ 打开页面

def find_browser() -> Optional[str]:
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Google/Chrome/Application/chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def open_console(url: str, prefer_app_window: bool = True) -> str:
    """优先用 Edge 的应用模式打开，失败退回默认浏览器。返回实际方式。"""
    if prefer_app_window:
        browser = find_browser()
        if browser:
            try:
                subprocess.Popen(
                    [browser, f"--app={url}", "--window-size=1280,860"],
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                return "Edge 应用窗口"
            except Exception:
                pass
    webbrowser.open(url)
    return "默认浏览器"
