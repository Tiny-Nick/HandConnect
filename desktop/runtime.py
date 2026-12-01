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
import time
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, QThread, Signal

ROOT = Path(__file__).resolve().parent.parent


def is_frozen() -> bool:
    """是不是 PyInstaller 打出来的 exe（安装版走这条）。"""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """**程序**目录：只读资源（STL、URDF、CAN 驱动库）从这儿找。

    源码运行 = 仓库根；冻结后 = exe 所在目录（onedir 的 ``HandLink.exe`` 旁边）。
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return ROOT


def data_dir() -> Path:
    """**数据**目录：config / logs / points / tracks 这些要写的东西。

    安装版不能往 Program Files 里写，所以用 ``%LOCALAPPDATA%\\HandLink``；
    源码运行仍然留在仓库里（和以前完全一样）。
    """
    if not is_frozen():
        return ROOT
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "HandLink"


APP_DIR = app_dir()
DATA_DIR = data_dir()
CONFIG_PATH = DATA_DIR / "desktop" / "config.json"
LOG_DIR = DATA_DIR / "desktop" / "logs"

DEFAULT_CONFIG: Dict[str, Any] = {
    "mode": "auto",              # auto | sim | can
    "port": 8766,
    "arm_ip": "192.168.5.1",
    "data_root": str(DATA_DIR),
    "auto_start": True,
    # 默认**不**自动拉起浏览器：网页是可以留的入口，但每次开机弹一个 Edge 窗口
    # 很烦，而且大部分操作在原生界面里已经能做。要的话到设置里打开。
    "auto_open": False,
    "edge_app": True,
    "minimize_to_tray": True,
}

if is_frozen():
    # 臂的姿态存档默认落在包内 config/，安装版那是只读区（升级还会被覆盖）。
    # 用 handlink 现成的环境变量挪到用户数据目录，服务子进程会继承。
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    os.environ.setdefault("HANDLINK_ARM_POSES", str(DATA_DIR / "arm_poses.json"))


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


def engine_build() -> str:
    """桌面壳自己这版 ``handlink`` 的构建指纹，用来和服务端 ``/health`` 对。"""
    try:
        from handlink.build import BUILD_ID
    except Exception:                       # noqa: BLE001 - 拿不到就不比
        return ""
    return str(BUILD_ID)


def is_stale(health: Dict[str, Any]) -> bool:
    """端口上那个服务是不是「不是我这一次启动的这版代码」。

    旧服务压根没有 build 字段，也要算旧——2026-12-01 就是这种情况：改好的
    下发/停止逻辑一行没跑，用户对着旧进程的报错说「还是不行」。
    """
    mine = engine_build()
    if not mine:
        return False
    return str(health.get("build") or "") != mine


def pid_on_port(port: int) -> int:
    """按端口找正在监听的进程号（旧服务的 ``/health`` 里没有 pid 字段时用）。

    只查本机 TCP LISTENING，优先 127.0.0.1。找不到返回 0。
    """
    port = int(port)
    if os.name != "nt":
        lsof = shutil.which("lsof")
        if not lsof:
            return 0
        try:
            out = subprocess.run([lsof, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=4).stdout.decode("utf-8", "replace")
        except Exception:                       # noqa: BLE001
            return 0
        for line in out.split():
            if line.strip().isdigit():
                return int(line.strip())
        return 0
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NO_WINDOW,
                             timeout=5).stdout.decode("utf-8", "replace")
    except Exception:                           # noqa: BLE001
        return 0
    fallback = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, state, pid = parts[1], parts[3].upper(), parts[4]
        if state != "LISTENING" or local.rsplit(":", 1)[-1] != str(port):
            continue
        try:
            candidate = int(pid)
        except ValueError:
            continue
        if local.startswith("127.0.0.1"):
            return candidate
        fallback = fallback or candidate
    return fallback


def kill_pid(pid: int, timeout: float = 4.0) -> bool:
    """结束一个本机进程（只用于「端口上跑的是旧代码的 handlink 服务」）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        # Windows 上 taskkill 已经同步做完了；进程是不是真没了用
        # ``wait_port_free`` 验（os.kill(pid, 0) 在 Windows 不可靠）
        return True
    import signal
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)                 # 还在？继续等
        except OSError:
            return True
        time.sleep(0.1)
    return False


def wait_port_free(port: int, timeout: float = 5.0) -> bool:
    """等端口上的服务真的退出（kill 之后端口释放有延迟）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not tcp_reachable("127.0.0.1", port, timeout=0.25):
            return True
        time.sleep(0.15)
    return False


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

    # 驱动只有 32 KB，安装版跟着程序走（{app}\pkg\LG-603\...\ECanVci64.dll）；
    # 源码运行时还在仓库根的 pkg/ 下。两处都找。
    dll = None
    try:
        for base in (Path(project_root) / "pkg", APP_DIR / "pkg"):
            dll = hardware.find_can_dll(base)
            if dll:
                break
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
    root = Path(str(cfg.get("data_root") or DATA_DIR))
    mode = str(cfg.get("mode") or "auto")
    arm_ip = str(cfg.get("arm_ip") or "").strip()

    if is_frozen():
        # 安装版没有 python.exe：拿 exe 自己当解释器，--serve 在 entry 里分派给
        # handlink.cli（不加载 Qt，服务进程不背 PySide6 的启动开销）。
        args = [sys.executable, "--serve", "--root", str(root),
                "serve", "--host", "127.0.0.1", "--port", str(port)]
    else:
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
