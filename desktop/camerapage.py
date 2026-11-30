"""原生摄像头页：把 ``/camera`` 网页那套功能搬进 Qt。

对照关系（网页 → 这里）：

* ``/camera.mjpg`` 的 ``<img>``        → :class:`~desktop.media.MjpegStream` 解帧
* 设备下拉 + 扫描                     → ``/camera/devices``
* 打开 / 关闭 / 重连 / 截图           → ``/camera/open`` ``/close`` ``/snapshot.png``
* 旋转 / 镜像 / 分辨率                → 打开时随配置一起下发
* 「框住机械手」「开识别」            → ``/camera/track`` ``/camera/detect``
* 麦克风（设备 / 试录 / 录音 / 电平） → ``/audio/*``

和网页一样，界面不直接碰摄像头：服务进程独占设备，这里只打 HTTP。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, ComboBox, InfoBar, PrimaryPushButton, ProgressBar, PushButton,
    SimpleCardWidget, SmoothScrollArea, StrongBodyLabel, TextEdit, TitleLabel,
    isDarkTheme,
)

from .client import ServiceClient, describe_failure
from .media import BytesFetcher, ImageStage, MjpegStream

FINGER_NAMES = {"102": "拇指1", "107": "拇指2", "103": "食指",
                "104": "中指", "105": "无名指", "106": "小指"}
FINGER_ORDER = ["102", "107", "103", "104", "105", "106"]

SIZES = [("640×480（最流畅）", 640, 480), ("1280×720", 1280, 720),
         ("1280×800", 1280, 800), ("960×600", 960, 600), ("640×360", 640, 360)]
ROTATES = [("0°", 0), ("90°", 90), ("180°", 180), ("270°", 270)]

PILL_STYLE = {
    "ok":   "background:#E8F5E9;color:#1B5E20;border:1px solid #C8E6C9;",
    "warn": "background:#FFF4E5;color:#8A4B00;border:1px solid #FFE0B2;",
    "bad":  "background:#FDECEA;color:#A4262C;border:1px solid #F8C9C4;",
    "idle": "background:#F3F3F3;color:#5F5E5A;border:1px solid #E5E5E5;",
}


def text_color() -> str:
    return "#E6ECFF" if isDarkTheme() else "#1E1E1E"


def dim_color() -> str:
    return "#8D9BBD" if isDarkTheme() else "#6B7280"


def _mono_label(text: str = "-", width: int = 0) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(
        f"color:{text_color()};font-family:Consolas,'Cascadia Mono',monospace;font-size:12px;")
    if width:
        lab.setMinimumWidth(width)
    return lab


class CameraPage(QWidget):
    """摄像头：画面 + 设备 + 参数 + 识别 + 麦克风。"""

    logLine = Signal(str)          # 接口层日志统一交给「日志」页

    def __init__(self, port: int = 8766, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("cameraPage")
        self.client = ServiceClient(port, self)
        self.client.response.connect(self._on_response)

        self._has_cv2 = True
        self._physical: List[Dict[str, Any]] = []
        self.stream = MjpegStream(self)
        self.stream.frame.connect(self._on_frame)
        self.stream.failed.connect(self._on_stream_failed)

        self.fetcher = BytesFetcher(self)
        self.fetcher.done.connect(self._on_fetched)

        self.port = int(port)
        self.active = False
        self.streaming = False
        self.picking = False
        self.mic_running = False
        self.mic_testing = False
        self._devices: List[Dict[str, Any]] = []
        self._mics: List[Dict[str, Any]] = []
        self._state: Dict[str, Any] = {}
        self._image_size = QSize(640, 480)
        self._flex: Dict[str, tuple] = {}

        self._build_ui()

        self._state_timer = QTimer(self)
        self._state_timer.setInterval(900)
        self._state_timer.timeout.connect(self._poll_state)

        self._mic_timer = QTimer(self)
        self._mic_timer.setInterval(320)
        self._mic_timer.timeout.connect(self._poll_mic)

    # ================================================================ 界面
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = TitleLabel("摄像头", self)
        head.addWidget(title)

        self.liveBadge = QLabel("未连接", self)
        self.resBadge = QLabel("-", self)
        self.fpsBadge = QLabel("-", self)
        self.recogBadge = QLabel("识别未开", self)
        for badge in (self.liveBadge, self.resBadge, self.fpsBadge, self.recogBadge):
            badge.setStyleSheet(
                "background:#F3F3F3;color:#5F5E5A;border:1px solid #E5E5E5;"
                "border-radius:10px;padding:2px 10px;font-size:12px;")
            head.addWidget(badge)
        head.addStretch(1)
        head.addWidget(CaptionLabel("MJPEG 直出 · 同一条服务接口", self))
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        # ------------------------------------------------------------ 左栏
        left = QVBoxLayout()
        left.setSpacing(12)
        body.addLayout(left, 1)

        stageCard = SimpleCardWidget(self)
        stageCard.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        sv = QVBoxLayout(stageCard)
        sv.setContentsMargins(10, 10, 10, 10)
        sv.setSpacing(8)

        self.stage = ImageStage("摄像头未打开", "选一路设备，点「打开」", stageCard)
        self.stage.clicked.connect(self._on_stage_click)
        self.stage.setMinimumHeight(300)
        sv.addWidget(self.stage, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btnOpen = PrimaryPushButton("打开", stageCard)
        self.btnOpen.clicked.connect(self.open_camera)
        self.btnClose = PushButton("关闭", stageCard)
        self.btnClose.setEnabled(False)
        self.btnClose.clicked.connect(self.close_camera)
        self.btnShot = PushButton("截图 PNG", stageCard)
        self.btnShot.clicked.connect(self.save_snapshot)
        self.btnReconnect = PushButton("重连画面", stageCard)
        self.btnReconnect.clicked.connect(self.reconnect)
        for btn in (self.btnOpen, self.btnClose, self.btnShot, self.btnReconnect):
            bar.addWidget(btn)
        bar.addStretch(1)
        sv.addLayout(bar)
        # 提示单独一行：放在按钮后面会被挤到只剩半句（"再把 US…"）
        self.hintLabel = CaptionLabel("选好设备后点「打开」", stageCard)
        self.hintLabel.setWordWrap(True)
        sv.addWidget(self.hintLabel)
        left.addWidget(stageCard, 1)

        devCard = SimpleCardWidget(self)
        dv = QVBoxLayout(devCard)
        dv.setContentsMargins(16, 12, 16, 12)
        dv.setSpacing(8)
        dv.addWidget(CaptionLabel("设备与取流方式", devCard))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.streamBox = ComboBox(devCard)
        self.streamBox.setMinimumWidth(300)
        self.streamBox.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.addWidget(self.streamBox, 1)
        btnScan = PushButton("扫描", devCard)
        btnScan.clicked.connect(self.scan_devices)
        row.addWidget(btnScan)
        dv.addLayout(row)
        self.physLabel = CaptionLabel("读取物理设备…", devCard)
        self.physLabel.setWordWrap(True)
        dv.addWidget(self.physLabel)
        left.addWidget(devCard)

        # ------------------------------------------------------------ 右栏
        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.enableTransparentBackground()
        scroll.setFixedWidth(408)
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        rl = QVBoxLayout(inner)
        rl.setContentsMargins(0, 0, 10, 6)
        rl.setSpacing(12)
        scroll.setWidget(inner)
        body.addWidget(scroll)

        # 参数
        pCard = SimpleCardWidget(inner)
        pv = QVBoxLayout(pCard)
        pv.setContentsMargins(16, 12, 16, 14)
        pv.setSpacing(8)
        pv.addWidget(StrongBodyLabel("参数", pCard))
        self.rotateBox = ComboBox(pCard)
        for label, value in ROTATES:
            self.rotateBox.addItem(label, userData=value)
        self.mirrorBox = ComboBox(pCard)
        self.mirrorBox.addItem("关", userData=False)
        self.mirrorBox.addItem("开", userData=True)
        self.sizeBox = ComboBox(pCard)
        for label, w, h in SIZES:
            self.sizeBox.addItem(label, userData=(w, h))
        for name, box in (("旋转", self.rotateBox), ("镜像", self.mirrorBox),
                          ("分辨率", self.sizeBox)):
            row = QHBoxLayout()
            lab = CaptionLabel(name, pCard)
            lab.setMinimumWidth(52)
            row.addWidget(lab)
            row.addWidget(box, 1)
            pv.addLayout(row)
        for box in (self.rotateBox, self.mirrorBox, self.sizeBox):
            box.currentIndexChanged.connect(self._apply_config)
        pv.addWidget(CaptionLabel("改完参数会重开一次设备（约 1 秒出画面）。", pCard))
        rl.addWidget(pCard)

        # 状态
        sCard = SimpleCardWidget(inner)
        sv2 = QVBoxLayout(sCard)
        sv2.setContentsMargins(16, 12, 16, 14)
        sv2.setSpacing(6)
        sv2.addWidget(StrongBodyLabel("状态", sCard))
        self.stateRows: Dict[str, QLabel] = {}
        for key, label in (("backend", "后端 / index"), ("res", "分辨率"),
                           ("fps", "帧率"), ("frames", "累计帧 / 错误"),
                           ("err", "最近错误")):
            row = QHBoxLayout()
            cap = CaptionLabel(label, sCard)
            cap.setMinimumWidth(108)
            val = _mono_label("-")
            val.setWordWrap(True)
            row.addWidget(cap)
            row.addWidget(val, 1)
            sv2.addLayout(row)
            self.stateRows[key] = val
        rl.addWidget(sCard)

        # 识别
        rCard = SimpleCardWidget(inner)
        rv = QVBoxLayout(rCard)
        rv.setContentsMargins(16, 12, 16, 14)
        rv.setSpacing(8)
        rv.addWidget(StrongBodyLabel("视觉识别", rCard))
        row = QHBoxLayout()
        self.btnTrack = PushButton("框住机械手（点手掌）", rCard)
        self.btnTrack.clicked.connect(self.start_pick)
        self.btnRecog = PushButton("开识别（MediaPipe 人手）", rCard)
        self.btnRecog.clicked.connect(self.toggle_recog)
        row.addWidget(self.btnTrack)
        row.addWidget(self.btnRecog)
        rv.addLayout(row)
        self.recogHint = CaptionLabel("", rCard)
        rv.addWidget(self.recogHint)
        self.handBox = CaptionLabel("没有识别结果。", rCard)
        self.handBox.setWordWrap(True)
        rv.addWidget(self.handBox)

        for mid in FINGER_ORDER:
            row = QHBoxLayout()
            row.setSpacing(8)
            name = CaptionLabel(FINGER_NAMES[mid], rCard)
            name.setMinimumWidth(46)
            bar = ProgressBar(rCard)
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setFixedHeight(6)
            bar.setTextVisible(False)
            bar.setCustomBarColor("#60A5FA", "#60A5FA")
            bar.setCustomBackgroundColor("#EDEFF5", "#2A3350")
            value = _mono_label("0.00", 38)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(name)
            row.addWidget(bar, 1)
            row.addWidget(value)
            rv.addLayout(row)
            self._flex[mid] = (bar, value)
        rl.addWidget(rCard)

        # 麦克风
        mCard = SimpleCardWidget(inner)
        mv = QVBoxLayout(mCard)
        mv.setContentsMargins(16, 12, 16, 14)
        mv.setSpacing(8)
        mv.addWidget(StrongBodyLabel("麦克风", mCard))
        row = QHBoxLayout()
        self.micBox = ComboBox(mCard)
        self.micBox.setMinimumWidth(170)
        row.addWidget(self.micBox, 1)
        self.btnMicTest = PushButton("试录 2 秒", mCard)
        self.btnMicTest.clicked.connect(self.mic_test)
        row.addWidget(self.btnMicTest)
        mv.addLayout(row)

        row = QHBoxLayout()
        self.btnMic = PrimaryPushButton("开始录音", mCard)
        self.btnMic.clicked.connect(self.mic_toggle)
        row.addWidget(self.btnMic)
        self.micState = CaptionLabel("未在录制", mCard)
        row.addWidget(self.micState, 1)
        mv.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(CaptionLabel("电平", mCard))
        self.micLevel = ProgressBar(mCard)
        self.micLevel.setRange(0, 100)
        self.micLevel.setValue(0)
        self.micLevel.setFixedHeight(6)
        self.micLevel.setTextVisible(False)
        self.micLevel.setCustomBarColor("#4ADE80", "#4ADE80")
        row.addWidget(self.micLevel, 1)
        self.micDb = _mono_label("-90.0 dB", 66)
        self.micDb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.micDb)
        mv.addLayout(row)

        self.micLast = CaptionLabel("USB 摄像头的麦一般显示成「麦克风 (USB2.0 MIC)」。", mCard)
        self.micLast.setWordWrap(True)
        mv.addWidget(self.micLast)
        rl.addWidget(mCard)

        # 接口日志不再占一卡：这类"调了哪个接口"的信息属于软件日志，
        # 统一走 logLine 信号进「日志」页，右栏留给真正要看的参数。
        rl.addStretch(1)

        self._log("页面已连接。先打开相机，再决定是否开识别。")

    # ================================================================ 服务
    def set_service(self, port: int, running: bool) -> None:
        port = int(port)
        port_changed = port != self.port
        if port_changed:
            self.port = port
            self.client.set_port(port)
            self._devices = []
            self.streamBox.clear()
            self.stream.stop()
            self.streaming = False
        if running == self.active and not port_changed:
            return
        self.active = bool(running)
        if running:
            self._state_timer.start()
            self._mic_timer.start()
            if port_changed or not self._devices:
                self.scan_devices()
            self.client.get("/audio/devices", "audio_devices", timeout=3.0)
            self._log(f"已接上服务端口 {port}")
            self.stage.set_placeholder("摄像头未打开", "选一路设备，点「打开」")
        else:
            self._state_timer.stop()
            self._mic_timer.stop()
            self.stream.stop()
            self.streaming = False
            self.btnOpen.setEnabled(True)
            self.btnClose.setEnabled(False)
            self.stage.clear()
            self.stage.set_placeholder("服务未运行", "在「概览」页启动服务后自动接管")
            self._set_badge(self.liveBadge, "idle", "服务未运行")

    def shutdown(self) -> None:
        self._state_timer.stop()
        self._mic_timer.stop()
        self.stream.stop()
        self.client.shutdown()

    # ================================================================ 设备
    def scan_devices(self) -> None:
        if not self.active:
            return
        self._log("扫描摄像头…")
        self.client.get("/camera/devices?force=1", "camera_devices", timeout=12.0)

    def _fill_streams(self, streams: List[Dict[str, Any]]) -> None:
        self.streamBox.clear()
        self._devices = streams
        if not streams:
            n = len(getattr(self, "_physical", []) or [])
            if not getattr(self, "_has_cv2", True):
                self.streamBox.addItem("服务端缺 opencv，无法取流", userData=None)
            elif n:
                self.streamBox.addItem(f"{n} 个摄像头都打不开（占用或驱动异常）", userData=None)
            else:
                self.streamBox.addItem("没有可用设备", userData=None)
            return
        for s in streams:
            backend = s.get("backend", "any")
            index = int(s.get("index", 0))
            w = int(s.get("width", 640))
            h = int(s.get("height", 480))
            fps = f" · {s['measured_fps']} fps" if s.get("measured_fps") else ""
            label = s.get("backend_label") or backend
            text = f"{label} #{index} · {w}×{h}{fps}"
            if not s.get("frame"):
                text += "（无画面）"
            self.streamBox.addItem(text, userData={"backend": backend, "index": index,
                                                   "width": w, "height": h})

    def _selected_stream(self) -> Optional[Dict[str, Any]]:
        data = self.streamBox.currentData()
        return data if isinstance(data, dict) else None

    def _fill_physical(self, devices: List[Dict[str, Any]]) -> None:
        if not devices:
            self.physLabel.setText("注册表里没找到 UVC 摄像头。")
            return
        lines = []
        for d in devices:
            mark = "●" if d.get("present") else "○"
            lines.append(f"{mark} {d.get('name', '摄像头')} · {d.get('vidpid', '')}")
        self.physLabel.setText("\n".join(lines))

    # ================================================================ 打开
    def open_camera(self) -> None:
        if not self.active:
            self._log("服务没在跑，先在概览页启动。", "err")
            return
        sel = self._selected_stream()
        if sel is None:
            self._log("没有可用设备，先点「扫描」。", "err")
            return
        size = self.sizeBox.currentData() or (640, 480)
        body = {
            "backend": sel.get("backend", "any"),
            "index": int(sel.get("index", 0)),
            "width": int(size[0]),
            "height": int(size[1]),
            "rotate": int(self.rotateBox.currentData() or 0),
            "mirror": bool(self.mirrorBox.currentData()),
            "saved": True,
        }
        self.hintLabel.setText("正在打开…")
        self.client.post("/camera/open", body, "camera_open", timeout=15.0)

    def close_camera(self) -> None:
        if not self.active:
            return
        self.client.post("/camera/close", {}, "camera_close", timeout=6.0)

    def _apply_config(self) -> None:
        """旋转 / 镜像 / 分辨率改动：正在出图就按新参数重开一次。"""
        if self.streaming:
            self._log("参数变了，重开设备…")
            self.open_camera()

    def reconnect(self) -> None:
        if self.streaming:
            self._start_stream()
            self._log("重连画面")
        else:
            self.open_camera()

    def _start_stream(self) -> None:
        if not self.active:
            return
        url = f"{self.client.base}/camera.mjpg?t={int(time.time() * 1000)}"
        self.stream.start(url)
        self.streaming = True
        self.stage.set_placeholder("连接画面…", "如果一直停在这里，点「重连画面」")
        self.btnOpen.setEnabled(False)
        self.btnClose.setEnabled(True)

    def _stop_stream(self) -> None:
        self.stream.stop()
        self.streaming = False
        self.stage.clear()
        self.stage.set_placeholder("摄像头未打开", "选一路设备，点「打开」")
        self.btnOpen.setEnabled(True)
        self.btnClose.setEnabled(False)

    # ================================================================ 轮询
    def _poll_state(self) -> None:
        if not self.active:
            return
        self.client.get("/camera/state", "camera_state", timeout=2.5, skip_if_busy=True)

    def _poll_mic(self) -> None:
        if not self.active:
            return
        self.client.get("/audio/state", "audio_state", timeout=2.0, skip_if_busy=True)

    def _on_response(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        if tag == "camera_state":
            self._apply_state(payload)
        elif tag == "camera_devices":
            if not ok:
                self._log(f"扫描失败：{describe_failure(payload, status)}", "err")
                return
            streams = payload.get("streams") or []
            self._has_cv2 = bool(payload.get("cv2", True))
            self._physical = payload.get("devices") or []
            self._fill_streams(streams)
            self._fill_physical(self._physical)
            if not self._has_cv2:
                self.hintLabel.setText(
                    "服务端没装 opencv，只能列出设备名；装上 opencv-python-headless 后才能取流")
                self._log("服务端缺少 opencv，无法打开摄像头", "err")
            elif not streams and self._physical:
                self.hintLabel.setText(
                    f"系统里有 {len(self._physical)} 个摄像头，但一个都打不开："
                    "先确认没被别的程序占用，再把 USB 重新插一遍（奥比中光建议直连，不过 Hub）")
            elif not streams:
                self.hintLabel.setText("没扫到摄像头，检查 USB 连接后点「扫描」")
            else:
                self.hintLabel.setText("选一路取流方式，再点「打开」")
            self._log(f"扫到 {len(streams)} 路取流方式（注册表里 "
                      f"{len(self._physical)} 个物理设备）",
                      "ok" if streams else "warn")
        elif tag == "camera_open":
            if not ok:
                self.hintLabel.setText("打不开")
                self._log(f"打不开：{describe_failure(payload, status)}", "err")
                return
            used = payload.get("used")
            if payload.get("fallback") and used:
                self._log(f"自动切到 {used}（原选的那路没画面）", "warn")
            if payload.get("native_size"):
                self._log(f"改用设备原生分辨率 {payload.get('width')}×{payload.get('height')}",
                          "warn")
            self.hintLabel.setText(f"{payload.get('width')}×{payload.get('height')}")
            self._log(f"已打开 {payload.get('width')}×{payload.get('height')}", "ok")
            self._start_stream()
        elif tag == "camera_close":
            self._stop_stream()
            self._log("已关闭摄像头", "ok")
        elif tag == "camera_detect":
            if not ok:
                self.recogHint.setText(describe_failure(payload, status))
                self._log(f"识别切换失败：{describe_failure(payload, status)}", "err")
                return
            enabled = bool(payload.get("enabled", payload.get("recognizer")))
            self.recogHint.setText("模板跟踪中" if enabled else "")
            self._log("识别已开" if enabled else "识别已停", "ok")
            self._sync_recog_button()
        elif tag == "camera_track":
            if not ok:
                self._log(f"标定失败：{describe_failure(payload, status)}", "err")
                return
            rect = payload.get("rect") or [0, 0, 0, 0]
            self._log(f"已框住机械手 模板 {rect[2]}×{rect[3]} @ ({rect[0]}, {rect[1]})", "ok")
            self.client.post("/camera/detect", {"enable": True, "mode": "robot", "every": 3},
                             "camera_detect", timeout=8.0)
        elif tag == "audio_devices":
            if ok:
                self._fill_mics(payload)
        elif tag == "audio_start":
            if not ok:
                self.micState.setText(describe_failure(payload, status))
                self._log(f"开不了麦：{describe_failure(payload, status)}", "err")
                return
            self.mic_running = True
            self._sync_mic_buttons()
            self._log(f"开始录音 #{payload.get('index', 0)} · {payload.get('rate')} Hz", "ok")
        elif tag == "audio_stop":
            if not ok:
                self.micState.setText(describe_failure(payload, status))
                return
            self.mic_running = False
            self._sync_mic_buttons()
            self._show_clip(payload)
            self._log(f"录音结束 {payload.get('seconds')} 秒 · 峰值 {payload.get('peak_db')} dB",
                      "ok")
        elif tag == "audio_test":
            self.mic_testing = False
            self.btnMicTest.setEnabled(True)
            if not ok:
                self.micState.setText(describe_failure(payload, status))
                self._log(f"试录失败：{describe_failure(payload, status)}", "err")
                return
            self.micState.setText(f"{payload.get('signal', '')} · 峰值 {payload.get('peak_db')} dB")
            self._show_clip(payload)
            self._log(f"试录 {payload.get('seconds')} 秒 · {payload.get('signal')}", "ok")
        elif tag == "audio_state":
            if ok:
                self._apply_mic_state(payload)

    # ================================================================ 状态
    def _apply_state(self, j: Dict[str, Any]) -> None:
        self._state = j
        running = bool(j.get("running"))
        cfg = j.get("config") or {}
        self._set_badge(self.liveBadge, "ok" if running else "idle",
                        "直播中" if running else "未连接")
        self._set_badge(self.resBadge, "idle",
                        f"{j.get('width')}×{j.get('height')}" if running else "-")
        self._set_badge(self.fpsBadge, "idle", f"{j.get('fps')} fps" if running else "-")

        rec = j.get("recognizer") or {}
        enabled = bool(rec.get("enabled"))
        self._set_badge(self.recogBadge, "ok" if enabled else "idle",
                        f"识别中 · {rec.get('detect_ms', 0)} ms" if enabled else "识别未开")
        if rec.get("error"):
            self.recogHint.setText(str(rec["error"]))

        self.stateRows["backend"].setText(
            f"{cfg.get('backend', 'any')} #{cfg.get('index', 0)}" if running else "-")
        self.stateRows["res"].setText(
            f"{j.get('width')}×{j.get('height')}" if running else "-")
        self.stateRows["fps"].setText(f"{j.get('fps')} fps" if running else "-")
        self.stateRows["frames"].setText(f"{j.get('frames', 0)} / {j.get('errors', 0)}")
        self.stateRows["err"].setText(j.get("last_error") or "-")

        if running and not self.streaming:
            self._start_stream()
        elif not running and self.streaming:
            self._stop_stream()

        result = rec.get("result")
        if enabled and result:
            self._render_recog(result)
        elif not enabled:
            self.handBox.setText("没有识别结果。")
            for mid in FINGER_ORDER:
                self._flex[mid][0].setValue(0)
                self._flex[mid][1].setText("0.00")
        self._sync_recog_button()

    def _render_recog(self, res: Dict[str, Any]) -> None:
        hands = res.get("hands")
        if not hands:
            score = res.get("score")
            self.handBox.setText("没找到" + (f" · 最近得分 {score}" if score is not None else ""))
            for mid in FINGER_ORDER:
                self._flex[mid][0].setValue(0)
                self._flex[mid][1].setText("0.00")
            return
        bbox = res.get("bbox") or [0, 0, 0, 0]
        center = res.get("center")
        if center:
            self.handBox.setText(
                f"掌心 ({center[0]}, {center[1]}) · 置信度 {res.get('score')}\n"
                f"框 [{', '.join(str(v) for v in bbox)}]")
        else:
            self.handBox.setText(
                f"手 × {hands} · 置信度 {res.get('score')} · 框 "
                f"[{', '.join(str(v) for v in bbox)}]")
        flex = res.get("flex") or {}
        for mid in FINGER_ORDER:
            bar, label = self._flex[mid]
            if mid not in flex:
                bar.setValue(0)
                label.setText("—")
                continue
            value = float(flex[mid])
            bar.setValue(int(max(0.0, min(1.0, value)) * 100))
            label.setText(f"{value:.2f}")

    def _set_badge(self, badge: QLabel, kind: str, text: str) -> None:
        badge.setText(text)
        badge.setStyleSheet(
            PILL_STYLE.get(kind, PILL_STYLE["idle"])
            + "border-radius:10px;padding:2px 10px;font-size:12px;")

    # ================================================================ 画面
    def _on_frame(self, image: QImage) -> None:
        self._image_size = image.size()
        self.stage.set_image(image)

    def _on_stream_failed(self, message: str) -> None:
        if not self.streaming:
            return
        self.streaming = False
        self.stage.clear()
        self.stage.set_placeholder("画面断了", "点「重连画面」，或检查摄像头是否被占用")
        self._set_badge(self.liveBadge, "bad", "画面断了")
        self._log(f"画面断了：{message}", "err")

    # ================================================================ 识别
    def start_pick(self) -> None:
        if not self.streaming:
            self._log("先打开摄像头", "err")
            return
        self.picking = not self.picking
        self.stage.set_crosshair(self.picking)
        self.btnTrack.setText("点画面里的手掌…（再点取消）" if self.picking
                              else "框住机械手（点手掌）")
        if self.picking:
            self._log("点一下画面里机械手的手掌位置")

    def _on_stage_click(self, x: int, y: int) -> None:
        if not self.picking:
            return
        self.picking = False
        self.stage.set_crosshair(False)
        self.btnTrack.setText("框住机械手（点手掌）")
        scale = (self._image_size.width() or 640) / 640.0
        box = {"x": round(x - 70 * scale), "y": round(y - 55 * scale),
               "w": round(140 * scale), "h": round(110 * scale)}
        self.client.post("/camera/track", box, "camera_track", timeout=10.0)

    def toggle_recog(self) -> None:
        if not self.active:
            return
        enabled = bool((self._state.get("recognizer") or {}).get("enabled"))
        self.client.post("/camera/detect", {"enable": not enabled, "mode": "hand"},
                         "camera_detect", timeout=8.0)

    def _sync_recog_button(self) -> None:
        enabled = bool((self._state.get("recognizer") or {}).get("enabled"))
        self.btnRecog.setText("关识别" if enabled else "开识别（MediaPipe 人手）")

    # ================================================================ 截图
    def save_snapshot(self) -> None:
        if not self.streaming:
            self._log("先打开摄像头", "err")
            return
        self._pending_shot = True
        self.fetcher.fetch(f"{self.client.base}/camera/snapshot.png?t={int(time.time() * 1000)}")

    def _on_fetched(self, data: object, error: str) -> None:
        if not getattr(self, "_pending_shot", False):
            return
        self._pending_shot = False
        if not isinstance(data, (bytes, bytearray)) or error:
            self._log(f"截图失败：{error or '没有数据'}", "err")
            return
        name = time.strftime("handlink-%Y%m%d-%H%M%S.png")
        path, _ = QFileDialog.getSaveFileName(self, "保存截图", name, "PNG 图片 (*.png)")
        if not path:
            return
        try:
            with open(path, "wb") as fh:
                fh.write(data)
        except OSError as exc:
            self._log(f"写文件失败：{exc}", "err")
            return
        self._log(f"截图已保存：{path}", "ok")

    # ================================================================ 麦克风
    def _fill_mics(self, payload: Dict[str, Any]) -> None:
        self._mics = payload.get("devices") or []
        self.micBox.clear()
        if not self._mics:
            self.micBox.addItem("没有找到麦克风", userData=None)
            if payload.get("windows") is False:
                self.micLast.setText("这个系统上录音还没做（目前只支持 Windows）。")
            else:
                self.micLast.setText(
                    "系统里没有录音设备：插一个带麦的 USB 摄像头，或检查系统麦克风权限。")
            return
        for d in self._mics:
            self.micBox.addItem(f"#{d.get('index')} {d.get('name')}",
                                userData=int(d.get("index", 0)))
        usb = next((d for d in self._mics if "usb" in str(d.get("name", "")).lower()), None)
        if usb is not None:
            self.micBox.setCurrentIndex(self._mics.index(usb))
        self.micLast.setText(f"共 {len(self._mics)} 个输入："
                             + " · ".join(f"#{d.get('index')} {d.get('name')}"
                                          for d in self._mics))

    def _selected_mic(self) -> int:
        data = self.micBox.currentData()
        return int(data) if isinstance(data, int) else 0

    def mic_toggle(self) -> None:
        if not self.active:
            return
        if self.mic_running:
            self.client.post("/audio/stop", {}, "audio_stop", timeout=8.0)
        else:
            self.client.post("/audio/start", {"index": self._selected_mic()},
                             "audio_start", timeout=6.0)

    def mic_test(self) -> None:
        if not self.active or self.mic_testing or self.mic_running:
            return
        self.mic_testing = True
        self.btnMicTest.setEnabled(False)
        self.micState.setText("试录中…（说句话）")
        self.client.post("/audio/test", {"index": self._selected_mic(), "seconds": 2},
                         "audio_test", timeout=10.0)

    def _apply_mic_state(self, j: Dict[str, Any]) -> None:
        level = float(j.get("level") or 0.0)
        self.micLevel.setValue(int(max(0.0, min(1.0, level)) * 100))
        self.micDb.setText(f"{float(j.get('level_db', -90.0)):.1f} dB")
        running = bool(j.get("running"))
        if running != self.mic_running:
            self.mic_running = running
            self._sync_mic_buttons()
        if running:
            self.micState.setText(f"录音中 {float(j.get('seconds') or 0):.1f} 秒")
        elif self.mic_running:
            self.micState.setText("未在录制")
        last = j.get("last")
        if not running and isinstance(last, dict) and last.get("path"):
            self._show_clip(last)

    def _sync_mic_buttons(self) -> None:
        self.btnMic.setText("停止录音" if self.mic_running else "开始录音")
        self.btnMicTest.setEnabled(not self.mic_running and not self.mic_testing)

    def _show_clip(self, j: Dict[str, Any]) -> None:
        path = str(j.get("path") or "")
        if not path:
            return
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        seconds = j.get("seconds")
        extra = f" · {seconds} 秒" if seconds else ""
        peak = f" · 峰值 {j['peak_db']} dB" if j.get("peak_db") is not None else ""
        self.micLast.setText(f"上一段：{name}{extra}{peak}")

    # ================================================================ 演示
    def demo_fill(self) -> None:
        """截图 / 演示用：造一张测试画面，把状态、识别、电平都填上。"""
        from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient

        img = QImage(640, 480, QImage.Format.Format_RGB32)
        img.fill(QColor("#081020"))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(255, 255, 255, 16), 1))
        for x in range(0, 640, 40):
            painter.drawLine(x, 0, x, 480)
        for y in range(0, 480, 40):
            painter.drawLine(0, y, 640, y)
        grad = QRadialGradient(320, 250, 220)
        grad.setColorAt(0, QColor(96, 165, 250, 70))
        grad.setColorAt(1, QColor(96, 165, 250, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(100, 30, 440, 440)
        painter.setPen(QColor("#9FB0D0"))
        f = painter.font()
        f.setPointSize(15)
        painter.setFont(f)
        painter.drawText(img.rect(), Qt.AlignmentFlag.AlignCenter,
                         "摄像头画面示例\n640 × 480 · 30 fps")
        painter.end()
        self.stage.set_image(img)
        self._image_size = img.size()

        self._set_badge(self.liveBadge, "ok", "直播中")
        self._set_badge(self.resBadge, "idle", "640×480")
        self._set_badge(self.fpsBadge, "idle", "30 fps")
        self._set_badge(self.recogBadge, "ok", "识别中 · 34 ms")
        self.stateRows["backend"].setText("dshow #0")
        self.stateRows["res"].setText("640×480")
        self.stateRows["fps"].setText("30 fps")
        self.stateRows["frames"].setText("18342 / 0")
        self.stateRows["err"].setText("-")
        self.hintLabel.setText("640×480")
        self.handBox.setText("掌心 (318, 246) · 置信度 0.93\n框 [248, 191, 140, 110]")
        for mid, value in zip(FINGER_ORDER, (0.22, 0.10, 0.86, 0.92, 0.88, 0.74)):
            bar, label = self._flex[mid]
            bar.setValue(int(value * 100))
            label.setText(f"{value:.2f}")
        self.micLevel.setValue(42)
        self.micDb.setText("-23.6 dB")
        self.micState.setText("录音中 3.2 秒")
        self.streamBox.addItem("DirectShow #0 · 640×480 · 30 fps",
                               userData={"backend": "dshow", "index": 0,
                                         "width": 640, "height": 480})
        self.physLabel.setText("● USB2.0 UVC PC Camera · VID_1BCF&PID_2C99")
        self.micBox.addItem("#0 麦克风 (USB2.0 MIC)", userData=0)
        self.btnOpen.setEnabled(False)
        self.btnClose.setEnabled(True)
        self._log("✓ 已打开 640×480", "ok")
        self._log("扫到 2 路取流方式", "ok")

    # ================================================================ 日志
    def _log(self, message: str, level: str = "info") -> None:
        mark = {"ok": "✓", "err": "✗", "warn": "!", "info": "·"}.get(level, "·")
        self.logLine.emit(f"[camera] {mark} {message}")
