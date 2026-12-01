"""与 ``handlink serve`` 通信的异步 HTTP 客户端。

桌面界面的所有动作都走这个客户端，而不是直接 import ``handlink``：
服务进程已经独占 CAN、相机和臂，界面再开一份会打架。这也意味着
网页和原生界面用的是**同一套接口**，两边行为必然一致。

所有请求都在线程池里跑，回调通过信号回到 GUI 线程，界面不会被
一次慢请求（``/ai`` 走大模型要好几秒）卡住。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _Relay(QObject):
    done = Signal(str, bool, int, dict)      # tag, ok, status, payload


class _Job(QRunnable):
    def __init__(self, base: str, path: str, body: Optional[Dict[str, Any]],
                 tag: str, timeout: float, relay: _Relay):
        super().__init__()
        self.base = base
        self.path = path
        self.body = body
        self.tag = tag
        self.timeout = timeout
        self.relay = relay

    def run(self) -> None:  # noqa: D401 - QRunnable 约定
        url = self.base + self.path
        data = None
        headers = {}
        if self.body is not None:
            data = json.dumps(self.body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        method = "POST" if data is not None else "GET"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        status = 0
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                raw = resp.read()
        except urllib.error.HTTPError as exc:      # 422 之类也带 JSON 正文
            status = int(exc.code)
            raw = exc.read() or b""
        except Exception as exc:                   # noqa: BLE001 - 连接失败统一降级
            self._emit(False, 0, {"ok": False, "error": f"连不上服务：{exc}"})
            return

        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:                          # noqa: BLE001
            payload = {"ok": False, "error": raw[:200].decode("utf-8", "replace")}
        if not isinstance(payload, dict):
            payload = {"ok": False, "error": "服务返回的不是 JSON 对象"}

        ok = status < 400 and payload.get("ok", True) is not False
        self._emit(ok, status, payload)

    def _emit(self, ok: bool, status: int, payload: dict) -> None:
        # 窗口可能在请求还在路上时就被关掉了，这时 relay 已经销毁
        try:
            self.relay.done.emit(self.tag, ok, status, payload)
        except RuntimeError:
            pass


class ServiceClient(QObject):
    """一个端口对应一个客户端实例。"""

    response = Signal(str, bool, int, dict)

    def __init__(self, port: int = 8766, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._port = int(port)
        self._relay = _Relay(self)
        self._relay.done.connect(self._on_done)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(6)
        self._inflight: set[str] = set()

    # ---------------------------------------------------------------- 配置
    @property
    def port(self) -> int:
        return self._port

    def set_port(self, port: int) -> None:
        self._port = int(port)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def busy(self, tag: str) -> bool:
        return tag in self._inflight

    # ---------------------------------------------------------------- 请求
    def get(self, path: str, tag: str = "", timeout: float = 2.0,
            skip_if_busy: bool = False) -> None:
        self._send(path, None, tag, timeout, skip_if_busy)

    def post(self, path: str, body: Optional[Dict[str, Any]] = None, tag: str = "",
             timeout: float = 8.0, skip_if_busy: bool = False) -> None:
        self._send(path, body if body is not None else {}, tag, timeout, skip_if_busy)

    def _send(self, path: str, body: Optional[Dict[str, Any]], tag: str,
              timeout: float, skip_if_busy: bool) -> None:
        if tag:
            if skip_if_busy and tag in self._inflight:
                return
            self._inflight.add(tag)
        job = _Job(self.base, path, body, tag, timeout, self._relay)
        job.setAutoDelete(True)
        self._pool.start(job)

    # ---------------------------------------------------------------- 收尾
    def _on_done(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        self._inflight.discard(tag)
        self.response.emit(tag, ok, status, payload)

    def shutdown(self) -> None:
        self._pool.clear()
        self._pool.waitForDone(1200)


def describe_failure(payload: Dict[str, Any], status: int) -> str:
    """把接口返回翻译成一句能给人看的话。

    服务端有两套习惯：机械手那边写 ``error``，协作臂那边写 ``reason``（人话，
    比如"这一段贴限位"）。以前只认 error，于是臂的所有拒绝在界面上都退化成
    一句没头没尾的「HTTP 422」——先都看上，再兜底。
    """
    issues = payload.get("issues") or []
    if issues and isinstance(issues, list):
        first = issues[0]
        if isinstance(first, dict) and first.get("message"):
            return str(first["message"])
    for key in ("error", "reason", "detail", "message"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, list) and value:
            # pydantic 风格的 422：[{"loc": [...], "msg": "..."}]
            head = value[0]
            if isinstance(head, dict):
                msg = head.get("msg") or head.get("message")
                if msg:
                    loc = head.get("loc")
                    if isinstance(loc, (list, tuple)) and loc:
                        return f"{msg}（{'.'.join(str(v) for v in loc)}）"
                    return str(msg)
    if status:
        return f"HTTP {status}（服务没给原因，看桌面「日志」页的服务日志）"
    return "未知错误"
