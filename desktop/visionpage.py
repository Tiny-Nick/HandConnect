"""原生魔方视觉页：把 ``/vision`` 网页那套功能搬进 Qt。

对照关系（网页 → 这里）：

* 标注画面（``/vision/snapshot.png``） → :class:`~desktop.media.ImagePoller` 定时取图
* 9 格读数 + 角度                     → :class:`CubeGrid` 用 QPainter 画
* 学面 / 设基准 / 清空                → ``/vision/calibrate``
* 手动框四角                          → ``/vision/quad``
* 桌面四角标定 / 点物体入场景         → ``/scene/calibrate`` ``/scene/place``

和网页一致：相机由服务进程持有，界面只负责取标注图和下发标定。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog, QGridLayout, QHBoxLayout, QLabel, QSizePolicy,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, LineEdit, PrimaryPushButton, PushButton,
    SimpleCardWidget, SmoothScrollArea, StrongBodyLabel, TextEdit, TitleLabel,
    isDarkTheme,
)

from .client import ServiceClient, describe_failure
from .media import BytesFetcher, ImagePoller, ImageStage

COLORS = {"U": "#F2F2F2", "R": "#D02A2A", "F": "#2AA84A",
          "D": "#FFD60A", "L": "#F07A1A", "B": "#1A5AD0"}
NAMES = {"U": "白", "R": "红", "F": "绿", "D": "黄", "L": "橙", "B": "蓝"}
FACES = [("U 白", "U"), ("R 红", "R"), ("F 绿", "F"),
         ("D 黄", "D"), ("L 橙", "L"), ("B 蓝", "B")]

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


def _luma(hex_color: str) -> float:
    c = QColor(hex_color)
    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()


class CubeGrid(QWidget):
    """3×3 的 U 面读数：有颜色的格子 + 字母。"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._cells: List[str] = ["?"] * 9
        self.setFixedSize(150, 150)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_cells(self, cells: List[str]) -> None:
        self._cells = (list(cells) + ["?"] * 9)[:9]
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pad = 3
        gap = 5
        size = (min(self.width(), self.height()) - 2 * pad - 2 * gap) / 3.0
        font = QFont(self.font())
        font.setPointSizeF(max(11.0, size * 0.30))
        painter.setFont(font)

        for i, letter in enumerate(self._cells):
            row, col = divmod(i, 3)
            x = pad + col * (size + gap)
            y = pad + row * (size + gap)
            rect = QRectF(x, y, size, size)

            if letter in COLORS:
                fill = COLORS[letter]
                painter.setPen(QPen(QColor(0, 0, 0, 40), 1))
            else:
                fill = "#2A3350" if isDarkTheme() else "#E7EAF3"
                painter.setPen(QPen(QColor(0, 0, 0, 20), 1))
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(rect, 7, 7)

            painter.setPen(QColor("#111111") if _luma(fill) > 150 else QColor("#FFFFFF"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter if letter else "?")


class VisionPage(QWidget):
    """魔方视觉：读数 + 标定 + 桌面映射。"""

    def __init__(self, port: int = 8766, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("visionPage")
        self.client = ServiceClient(port, self)
        self.client.response.connect(self._on_response)
        self.poller = ImagePoller(360, self)
        self.poller.frame.connect(self._on_frame)
        self.poller.failed.connect(lambda msg: self._log(f"取图失败：{msg}", "warn"))
        self.fetcher = BytesFetcher(self)
        self.fetcher.done.connect(self._on_fetched)

        self.port = int(port)
        self.active = False
        self.streaming = False
        self.picking = False
        self.pick_mode = ""
        self.corners: List[List[int]] = []
        self._state: Dict[str, Any] = {}
        self._recog_on = False
        self._last_cube: Dict[str, Any] = {}
        self._pending_save = False

        self._build_ui()

        self._view_timer = QTimer(self)
        self._view_timer.setInterval(900)
        self._view_timer.timeout.connect(self._poll)

    # ================================================================ 界面
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(TitleLabel("魔方视觉", self))
        self.badgeCam = QLabel("相机未开", self)
        self.badgeRecog = QLabel("识别未开", self)
        self.badgePal = QLabel("调色板：标准", self)
        self.badgeRef = QLabel("基准：未设", self)
        for badge in (self.badgeCam, self.badgeRecog, self.badgePal, self.badgeRef):
            badge.setStyleSheet(
                "background:#F3F3F3;color:#5F5E5A;border:1px solid #E5E5E5;"
                "border-radius:10px;padding:2px 10px;font-size:12px;")
            head.addWidget(badge)
        head.addStretch(1)
        head.addWidget(CaptionLabel("俯视相机 · 读 U 面 9 格颜色 + 层转角", self))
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
        self.stage = ImageStage("相机未打开", "点「打开相机」，会自动选一路能出图的设备", stageCard)
        self.stage.clicked.connect(self._on_stage_click)
        self.stage.setMinimumHeight(280)
        sv.addWidget(self.stage, 1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.btnOpen = PrimaryPushButton("打开相机", stageCard)
        self.btnOpen.clicked.connect(self.open_camera)
        self.btnClose = PushButton("关闭", stageCard)
        self.btnClose.setEnabled(False)
        self.btnClose.clicked.connect(self.close_camera)
        self.btnRecog = PushButton("开始识别", stageCard)
        self.btnRecog.clicked.connect(self.toggle_recog)
        self.btnShot = PushButton("下载标注图", stageCard)
        self.btnShot.clicked.connect(self.save_snapshot)
        for btn in (self.btnOpen, self.btnClose, self.btnRecog, self.btnShot):
            bar.addWidget(btn)
        bar.addStretch(1)
        self.hintLabel = CaptionLabel("先打开相机", stageCard)
        bar.addWidget(self.hintLabel)
        sv.addLayout(bar)
        left.addWidget(stageCard, 1)

        readingCard = SimpleCardWidget(self)
        rv = QVBoxLayout(readingCard)
        rv.setContentsMargins(16, 12, 16, 14)
        rv.setSpacing(8)
        rv.addWidget(StrongBodyLabel("读数（U 面，行优先）", readingCard))

        row = QHBoxLayout()
        row.setSpacing(16)
        self.grid = CubeGrid(readingCard)
        row.addWidget(self.grid)

        info = QVBoxLayout()
        info.setSpacing(4)
        angleRow = QHBoxLayout()
        self.angleLabel = QLabel("--", readingCard)
        self.angleLabel.setStyleSheet(
            f"color:{text_color()};font-family:Consolas,'Cascadia Mono',monospace;"
            "font-size:20px;font-weight:600;")
        angleRow.addWidget(self.angleLabel)
        angleRow.addWidget(CaptionLabel("相对基准（正=顺时针）", readingCard))
        angleRow.addStretch(1)
        info.addLayout(angleRow)

        self.qualityLabel = CaptionLabel("还没读数。", readingCard)
        self.qualityLabel.setWordWrap(True)
        info.addWidget(self.qualityLabel)

        self.statRows: Dict[str, QLabel] = {}
        stats = QGridLayout()
        stats.setHorizontalSpacing(10)
        stats.setVerticalSpacing(3)
        for i, (key, label) in enumerate((("center", "面中心 / 格子边长"),
                                          ("gap", "内部格线 / 颜色命中"),
                                          ("score", "综合分 / 来源"),
                                          ("ms", "识别用时"))):
            cap = CaptionLabel(label, readingCard)
            val = _mono_label("-")
            stats.addWidget(cap, i, 0)
            stats.addWidget(val, i, 1)
            self.statRows[key] = val
        stats.setColumnStretch(1, 1)
        info.addLayout(stats)
        info.addStretch(1)
        row.addLayout(info, 1)
        rv.addLayout(row)
        left.addWidget(readingCard)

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

        # 标定
        calCard = SimpleCardWidget(inner)
        cv = QVBoxLayout(calCard)
        cv.setContentsMargins(16, 12, 16, 14)
        cv.setSpacing(8)
        cv.addWidget(StrongBodyLabel("标定", calCard))

        row = QHBoxLayout()
        row.addWidget(CaptionLabel("学一个面：", calCard))
        self.faceBox = ComboBox(calCard)
        for label, letter in FACES:
            self.faceBox.addItem(label, userData=letter)
        row.addWidget(self.faceBox, 1)
        btnLearn = PushButton("学习这个面的颜色", calCard)
        btnLearn.clicked.connect(self.learn_face)
        row.addWidget(btnLearn)
        cv.addLayout(row)

        row = QHBoxLayout()
        btnRef = PushButton("设托盘基准", calCard)
        btnRef.clicked.connect(self.set_reference)
        self.btnQuad = PushButton("手动框四个角", calCard)
        self.btnQuad.clicked.connect(lambda: self._start_pick("quad"))
        btnAuto = PushButton("恢复自动", calCard)
        btnAuto.clicked.connect(self.clear_quad)
        for btn in (btnRef, self.btnQuad, btnAuto):
            row.addWidget(btn)
        cv.addLayout(row)

        btnReset = PushButton("清空调色板与基准", calCard)
        btnReset.clicked.connect(self.reset_all)
        cv.addWidget(btnReset)
        self.calHint = CaptionLabel("六面都学一遍，颜色最准；换灯光 / 换相机要重学。", calCard)
        self.calHint.setWordWrap(True)
        cv.addWidget(self.calHint)
        rl.addWidget(calCard)

        # 桌面映射
        tableCard = SimpleCardWidget(inner)
        tv = QVBoxLayout(tableCard)
        tv.setContentsMargins(16, 12, 16, 14)
        tv.setSpacing(8)
        tv.addWidget(StrongBodyLabel("接进仿真（桌面平面）", tableCard))

        row = QHBoxLayout()
        self.btnTable = PushButton("点桌面四角 → 标定", tableCard)
        self.btnTable.clicked.connect(lambda: self._start_pick("table"))
        row.addWidget(self.btnTable, 1)
        self.rotBox = ComboBox(tableCard)
        for deg in (0, 90, 180, 270):
            self.rotBox.addItem(f"方向 {deg}°", userData=deg)
        row.addWidget(self.rotBox)
        self.mirrorBox = CheckBox("左右镜像", tableCard)
        row.addWidget(self.mirrorBox)
        tv.addLayout(row)

        row = QHBoxLayout()
        self.objName = LineEdit(tableCard)
        self.objName.setText("料盒")
        self.objName.setPlaceholderText("物体名称")
        self.objName.setMinimumWidth(78)
        row.addWidget(self.objName)
        self.objKind = ComboBox(tableCard)
        self.objKind.addItem("方块", userData="box")
        self.objKind.addItem("圆柱", userData="cylinder")
        row.addWidget(self.objKind)
        self.btnPlace = PushButton("点画面里的物体 → 加进仿真", tableCard)
        self.btnPlace.clicked.connect(lambda: self._start_pick("place"))
        row.addWidget(self.btnPlace, 1)
        tv.addLayout(row)

        self.sceneHint = CaptionLabel(
            "按画面左上 → 右上 → 右下 → 左下 的顺序点四个桌角。标定后相机看到的物体会"
            "进 /arm3d 的碰撞模型（橙色方块）。", tableCard)
        self.sceneHint.setWordWrap(True)
        tv.addWidget(self.sceneHint)
        rl.addWidget(tableCard)

        # 怎么用
        helpCard = SimpleCardWidget(inner)
        hv = QVBoxLayout(helpCard)
        hv.setContentsMargins(16, 12, 16, 14)
        hv.setSpacing(4)
        hv.addWidget(StrongBodyLabel("怎么用", helpCard))
        for line in ("1. 相机装在托盘正上方，画面里魔方占 1/4 左右，别让强光直射贴纸。",
                     "2. 把复原的魔方六个面依次朝上，各点一次「学习这个面的颜色」。",
                     "3. 把魔方摆正（U 面与托盘边平行），点「设托盘基准」。",
                     "4. 之后每次读数：9 格字母 + 相对基准的转角（±45°）。",
                     "5. 识别不稳时先看「内部格线」；掉到 0.5 以下基本是没框准或光不够。"):
            lab = CaptionLabel(line, helpCard)
            lab.setWordWrap(True)
            hv.addWidget(lab)
        rl.addWidget(helpCard)

        # 日志
        logCard = SimpleCardWidget(inner)
        lv = QVBoxLayout(logCard)
        lv.setContentsMargins(16, 12, 16, 14)
        lv.setSpacing(6)
        lv.addWidget(StrongBodyLabel("接口日志", logCard))
        self.logBox = TextEdit(logCard)
        self.logBox.setReadOnly(True)
        self.logBox.setFixedHeight(120)
        self.logBox.setStyleSheet(
            f"color:{dim_color()};font-family:Consolas,'Cascadia Mono',monospace;font-size:11px;")
        lv.addWidget(self.logBox)
        rl.addWidget(logCard)
        rl.addStretch(1)

        self._log("页面已连接。先打开相机，再逐面学颜色、设基准。")

    # ================================================================ 服务
    def set_service(self, port: int, running: bool) -> None:
        port = int(port)
        port_changed = port != self.port
        if port_changed:
            self.port = port
            self.client.set_port(port)
            self.poller.stop()
            self.streaming = False
        if running == self.active and not port_changed:
            return
        self.active = bool(running)
        if running:
            self._view_timer.start()
            self._poll()
            self._log(f"已接上服务端口 {port}")
            self.stage.set_placeholder("相机未打开", "点「打开相机」，会自动选一路能出图的设备")
        else:
            self._view_timer.stop()
            self.poller.stop()
            self.streaming = False
            self._recog_on = False
            self.btnOpen.setEnabled(True)
            self.btnClose.setEnabled(False)
            self.stage.clear()
            self.stage.set_placeholder("服务未运行", "在「概览」页启动服务后自动接管")
            self._set_badge(self.badgeCam, "idle", "服务未运行")
            self._set_badge(self.badgeRecog, "idle", "识别未开")

    def shutdown(self) -> None:
        self._view_timer.stop()
        self.poller.stop()
        self.client.shutdown()

    # ================================================================ 相机
    def open_camera(self) -> None:
        if not self.active:
            self._log("服务没在跑，先在概览页启动。", "err")
            return
        self.hintLabel.setText("正在找相机…")
        self.client.get("/camera/devices?force=1", "vision_devices", timeout=12.0)

    def _open_first(self, streams: List[Dict[str, Any]]) -> None:
        usable = [s for s in streams if s.get("frame")]
        if not usable:
            self.hintLabel.setText("没扫到能出图的相机")
            self._log("没扫到能出图的相机", "err")
            return
        s = usable[0]
        body = {"index": int(s.get("index", 0)),
                "backend": s.get("backend", "any"),
                "width": int(s.get("width", 640)),
                "height": int(s.get("height", 480))}
        self.client.post("/camera/open", body, "vision_open", timeout=15.0)

    def close_camera(self) -> None:
        if not self.active:
            return
        self.client.post("/camera/detect", {"enable": False, "mode": "cube"},
                         "vision_detect_off", timeout=8.0)
        self.client.post("/camera/close", {}, "vision_close", timeout=6.0)

    def _start_view(self) -> None:
        if not self.active:
            return
        self.poller.start(f"{self.client.base}/vision/snapshot.png?t={int(time.time() * 1000)}")
        self.streaming = True
        self.stage.set_placeholder("连接画面…", "")
        self.btnOpen.setEnabled(False)
        self.btnClose.setEnabled(True)

    def _stop_view(self) -> None:
        self.poller.stop()
        self.streaming = False
        self.stage.clear()
        self.stage.set_placeholder("相机未打开", "点「打开相机」，会自动选一路能出图的设备")
        self.btnOpen.setEnabled(True)
        self.btnClose.setEnabled(False)

    # ================================================================ 轮询
    def _poll(self) -> None:
        if not self.active:
            return
        self.client.get("/vision/state", "vision_state", timeout=2.5, skip_if_busy=True)
        self.client.get("/camera/state", "vision_camera", timeout=2.5, skip_if_busy=True)

    def _on_response(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        if tag in ("vision_state", "vision_camera"):
            if tag == "vision_state":
                self._apply_vision_state(payload)
            else:
                self._apply_camera_state(payload)
        elif tag == "vision_devices":
            if ok:
                self._open_first(payload.get("streams") or [])
            else:
                self.hintLabel.setText("扫描失败")
                self._log(f"扫描失败：{describe_failure(payload, status)}", "err")
        elif tag == "vision_open":
            if not ok:
                self.hintLabel.setText("打不开")
                self._log(f"打不开：{describe_failure(payload, status)}", "err")
                return
            self.hintLabel.setText(f"{payload.get('width')}×{payload.get('height')}")
            self._log(f"相机已开 {payload.get('width')}×{payload.get('height')}", "ok")
            self._start_view()
            self.client.post("/camera/detect", {"enable": True, "mode": "cube", "every": 10},
                             "vision_detect", timeout=8.0)
        elif tag == "vision_close":
            self._stop_view()
            self._log("相机已关", "ok")
        elif tag == "vision_detect":
            if ok:
                self._log("识别已开（每 10 帧跑一次）", "ok")
            else:
                self._log(f"识别开不起来：{describe_failure(payload, status)}", "err")
            self._sync_recog()
        elif tag == "vision_detect_off":
            pass
        elif tag == "vision_calibrate":
            if not ok:
                self._log(f"标定失败：{describe_failure(payload, status)}", "err")
                return
            op = payload.get("op") or ""
            if op == "palette":
                learned = (payload.get("palette") or {}).get("learned") or []
                self.calHint.setText("已学：" + " ".join(learned))
                self._log(f"已学 {payload.get('face')} · Lab={payload.get('lab')}", "ok")
            elif op == "reference":
                self._log(f"基准已设 {payload.get('ref_angle')}°", "ok")
            else:
                self._log("标定已清空", "ok")
        elif tag == "vision_quad":
            self._log("已切到手动框" if ok else
                      f"框选失败：{describe_failure(payload, status)}", "ok" if ok else "err")
        elif tag == "vision_scene_calibrate":
            if not ok:
                self._log(f"桌面标定失败：{describe_failure(payload, status)}", "err")
                return
            self._log(f"桌面标定完成：残差 {payload.get('rms_mm')} mm · "
                      f"{payload.get('mm_per_px')} mm/px", "ok")
            self.sceneHint.setText(
                f"已标定：残差 {payload.get('rms_mm')} mm（{payload.get('mm_per_px')} mm/px）。"
                "打开「三维机械臂」看橙色物体和桌面贴图；对位不准就换方向 / 镜像再点一次。")
        elif tag == "vision_scene_place":
            if not ok:
                self._log(f"加入场景失败：{describe_failure(payload, status)}", "err")
                return
            obj = payload.get("object") or {}
            center = obj.get("center") or [0, 0]
            self._log(f"已加入场景 {obj.get('name', '物体')} @ "
                      f"({center[0]:.3f}, {center[1]:.3f}) m", "ok")
            self.sceneHint.setText("物体已进碰撞模型：打开「三维机械臂」看橙色物体。")

    # ================================================================ 状态
    def _apply_vision_state(self, j: Dict[str, Any]) -> None:
        self._state = j or {}
        palette = j.get("palette") or {}
        learned = palette.get("learned") or []
        self._set_badge(self.badgePal, "ok" if learned else "idle",
                        f"调色板：已学 {len(learned)}/6（{''.join(learned)}）"
                        if learned else "调色板：标准")
        ref = j.get("ref_angle")
        self._set_badge(self.badgeRef, "ok" if ref is not None else "idle",
                        f"基准：{ref:.1f}°" if ref is not None else "基准：未设")
        last = j.get("last")
        if isinstance(last, dict) and last:
            self._last_cube = last
            self._render_reading(last)

    def _apply_camera_state(self, j: Dict[str, Any]) -> None:
        running = bool(j.get("running"))
        self._set_badge(self.badgeCam, "ok" if running else "idle",
                        f"直播中 {j.get('width')}×{j.get('height')} {j.get('fps')}fps"
                        if running else "相机未开")
        rec = j.get("recognizer") or {}
        enabled = bool(rec.get("enabled"))
        self._recog_on = enabled
        self._set_badge(self.badgeRecog, "ok" if enabled else "idle",
                        f"识别中 {rec.get('detect_ms', 0)}ms" if enabled else "识别未开")
        if running and not self.streaming:
            self._start_view()
        elif not running and self.streaming:
            self._stop_view()
        self._sync_recog()

        cube = ((rec.get("result") or {}).get("cube")) if isinstance(rec.get("result"), dict) else None
        if cube:
            self._render_reading(cube)

    def _sync_recog(self) -> None:
        self.btnRecog.setText("停止识别" if self._recog_enabled else "开始识别")

    @property
    def _recog_enabled(self) -> bool:
        return self._recog_on

    def _render_reading(self, cube: Dict[str, Any]) -> None:
        cells = cube.get("cells") or []
        self.grid.set_cells([str(c) if c else "?" for c in cells])
        angle = cube.get("angle")
        if angle is None:
            self.angleLabel.setText("--")
        else:
            self.angleLabel.setText(f"{angle:+.1f}°" if angle > 0 else f"{angle:.1f}°")
        found = bool(cube.get("found"))
        if not found:
            self.qualityLabel.setText("画面里没找到魔方")
        elif cube.get("reliable") is False:
            self.qualityLabel.setText("这一层正在转（|角度| > 12°）：角度可信，颜色等摆正再读")
        else:
            self.qualityLabel.setText(
                f"综合 {float(cube.get('score') or 0):.2f} · "
                f"内线 {float(cube.get('gap') or 0):.2f} · "
                f"颜色 {float(cube.get('good') or 0):.2f}")
        if found:
            center = cube.get("center") or [0, 0]
            self.statRows["center"].setText(f"({center[0]}, {center[1]}) / {cube.get('cell')} px")
            self.statRows["gap"].setText(
                f"{float(cube.get('gap') or 0):.2f} / {float(cube.get('good') or 0):.2f}")
            self.statRows["score"].setText(
                f"{float(cube.get('score') or 0):.2f} / {cube.get('source') or '-'}")
            self.statRows["ms"].setText(f"{cube.get('ms', '-')} ms")
        else:
            for key in ("center", "gap", "score", "ms"):
                self.statRows[key].setText("-")

    def _set_badge(self, badge: QLabel, kind: str, text: str) -> None:
        badge.setText(text)
        badge.setStyleSheet(
            PILL_STYLE.get(kind, PILL_STYLE["idle"])
            + "border-radius:10px;padding:2px 10px;font-size:12px;")

    # ================================================================ 画面
    def _on_frame(self, image: QImage) -> None:
        self.stage.set_image(image)

    # ================================================================ 识别
    def toggle_recog(self) -> None:
        if not self.active:
            return
        enabled = self._recog_enabled
        self.state_override(enabled=not enabled)
        self.client.post("/camera/detect",
                         {"enable": not enabled, "mode": "cube", "every": 10},
                         "vision_detect", timeout=8.0)

    def state_override(self, enabled: bool) -> None:
        self._recog_on = bool(enabled)
        self._sync_recog()

    # ================================================================ 标定
    def learn_face(self) -> None:
        face = self.faceBox.currentData()
        self.client.post("/vision/calibrate", {"op": "palette", "face": face},
                         "vision_calibrate", timeout=10.0)

    def set_reference(self) -> None:
        self.client.post("/vision/calibrate", {"op": "reference"},
                         "vision_calibrate", timeout=10.0)

    def reset_all(self) -> None:
        self.client.post("/vision/calibrate", {"op": "reset"},
                         "vision_calibrate", timeout=10.0)

    def clear_quad(self) -> None:
        self.client.post("/vision/quad", {"points": None}, "vision_quad", timeout=8.0)

    # ================================================================ 取点
    def _start_pick(self, mode: str) -> None:
        if not self.streaming:
            self._log("先打开相机", "err")
            return
        if self.picking and self.pick_mode == mode:
            self._cancel_pick()
            return
        self.picking = True
        self.pick_mode = mode
        self.corners = []
        self.stage.set_crosshair(True)
        btn = {"table": self.btnTable, "place": self.btnPlace,
               "quad": self.btnQuad}.get(mode)
        if btn is not None:
            btn.setText({"table": "依次点桌面 4 个角…（再点取消）",
                         "place": "点画面里的物体…（再点取消）",
                         "quad": "依次点 4 个角…（再点取消）"}[mode])
        self._log({"table": "从画面左上角的桌角开始，顺时针点 4 个角（桌面 1.4×0.9 m）",
                   "place": "点物体和桌面接触的位置",
                   "quad": "从左上角开始，顺时针点 4 个角"}[mode])

    def _cancel_pick(self) -> None:
        self.picking = False
        self.pick_mode = ""
        self.corners = []
        self.stage.set_crosshair(False)
        self.btnQuad.setText("手动框四个角")
        self.btnTable.setText("点桌面四角 → 标定")
        self.btnPlace.setText("点画面里的物体 → 加进仿真")

    def _on_stage_click(self, x: int, y: int) -> None:
        if not self.picking:
            return
        mode = self.pick_mode
        if mode == "place":
            name = self.objName.text().strip() or "物体"
            kind = self.objKind.currentData() or "box"
            size = [0.04, 0.10] if kind == "cylinder" else [0.08, 0.08, 0.06]
            self._cancel_pick()
            self.client.post("/scene/place", {"name": name, "u": x, "v": y,
                                              "size": size, "kind": kind},
                             "vision_scene_place", timeout=10.0)
            return

        self.corners.append([x, y])
        self._log(f"角点 {len(self.corners)}：({x}, {y})")
        if len(self.corners) < 4:
            return
        points = [list(p) for p in self.corners]
        self._cancel_pick()
        if mode == "quad":
            self.client.post("/vision/quad", {"points": points}, "vision_quad", timeout=8.0)
        else:
            body = {"pixels": points,
                    "rotate": int(self.rotBox.currentData() or 0),
                    "mirror": bool(self.mirrorBox.isChecked())}
            self.client.post("/scene/calibrate", body, "vision_scene_calibrate", timeout=12.0)

    # ================================================================ 截图
    def save_snapshot(self) -> None:
        if not self.active:
            return
        self._pending_save = True
        self.fetcher.fetch(
            f"{self.client.base}/vision/snapshot.png?t={int(time.time() * 1000)}")

    def _on_fetched(self, data: object, error: str) -> None:
        if not self._pending_save:
            return
        self._pending_save = False
        if not isinstance(data, (bytes, bytearray)) or error:
            self._log(f"下载失败：{error or '没有数据'}", "err")
            return
        name = time.strftime("cube-vision-%Y%m%d-%H%M%S.png")
        path, _ = QFileDialog.getSaveFileName(self, "保存标注图", name, "PNG 图片 (*.png)")
        if not path:
            return
        try:
            with open(path, "wb") as fh:
                fh.write(data)
        except OSError as exc:
            self._log(f"写文件失败：{exc}", "err")
            return
        self._log(f"标注图已保存：{path}", "ok")

    # ================================================================ 演示
    def demo_fill(self) -> None:
        """截图 / 演示用：造一张俯视画面和一组读数。"""
        from PySide6.QtGui import QColor, QPainter, QPen

        img = QImage(800, 600, QImage.Format.Format_RGB32)
        img.fill(QColor("#0A101C"))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(255, 255, 255, 18), 1))
        for x in range(0, 800, 50):
            painter.drawLine(x, 0, x, 600)
        for y in range(0, 600, 50):
            painter.drawLine(0, y, 800, y)

        cells = ["U", "U", "R", "U", "U", "U", "F", "U", "U"]
        size, gap = 108, 6
        left, top = (800 - 3 * size - 2 * gap) / 2, (600 - 3 * size - 2 * gap) / 2
        painter.setPen(QPen(QColor(0, 0, 0, 120), 2))
        for i, letter in enumerate(cells):
            row, col = divmod(i, 3)
            painter.setBrush(QColor(COLORS.get(letter, "#333333")))
            painter.drawRoundedRect(int(left + col * (size + gap)),
                                    int(top + row * (size + gap)), size, size, 10, 10)
        painter.setPen(QColor("#9FB0D0"))
        f = painter.font()
        f.setPointSize(12)
        painter.setFont(f)
        painter.drawText(40, 42, "U 面 · 俯视")
        painter.end()

        self.stage.set_image(img)
        self.grid.set_cells(cells)
        self.angleLabel.setText("+12.3°")
        self.qualityLabel.setText("综合 0.87 · 内线 0.91 · 颜色 0.84")
        self.statRows["center"].setText("(398, 302) / 104 px")
        self.statRows["gap"].setText("0.91 / 0.84")
        self.statRows["score"].setText("0.87 / 网格")
        self.statRows["ms"].setText("96.4 ms")
        self._set_badge(self.badgeCam, "ok", "直播中 800×600 30fps")
        self._set_badge(self.badgeRecog, "ok", "识别中 96ms")
        self._set_badge(self.badgePal, "ok", "调色板：已学 6/6（URFDLB）")
        self._set_badge(self.badgeRef, "ok", "基准：0.0°")
        self.hintLabel.setText("800×600")
        self.btnOpen.setEnabled(False)
        self.btnClose.setEnabled(True)
        self._log("✓ 相机已开 800×600", "ok")
        self._log("✓ 已学 U · Lab=[92.1, -1.2, 3.4]", "ok")
        self._log("基准已设 0.0°")

    # ================================================================ 日志
    def _log(self, message: str, level: str = "info") -> None:
        mark = {"ok": "✓", "err": "✗", "warn": "!", "info": "·"}.get(level, "·")
        self.logBox.append(f"[{time.strftime('%H:%M:%S')}] {mark} {message}")
