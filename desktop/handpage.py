"""原生手部控制页：把 ``/demo`` 网页那套能力搬进 Qt。

对照关系（网页 → 这里）：

* ``/state`` 轮询 + SVG 画手        → :class:`HandCanvas` 用 QPainter 画
* 逐指滑块 + ``/pose``              → :class:`FingerRow`
* ``/hand/status`` + ``/hand/attach`` → 顶部的连接徽章与按钮
* ``/actions`` + ``/action``        → 预设动作按钮
* ``/ai``                           → 自然语言输入框
* ``/record/start`` ``/stop``       → 录制与统计表

界面不直接碰硬件：所有动作都打到 ``handlink serve`` 的 HTTP 接口，
和网页用的是同一条链路。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QSizePolicy, QTableWidgetItem, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, InfoBar, LineEdit, PrimaryPushButton, PushButton,
    SimpleCardWidget, Slider, SmoothScrollArea, StrongBodyLabel, TableWidget,
    TextEdit, TitleLabel, isDarkTheme,
)

# qfluentwidgets 会把原生 QLabel 的 WindowText 设成白色（它自己的标签都是自绘的），
# 所以这里的等宽数字必须显式给颜色，否则浅色主题下会在白底上消失。
# 必须在 setTheme 之后取，不能用模块级常量。
def mono_color() -> str:
    return "#E6ECFF" if isDarkTheme() else "#1E1E1E"

from .client import ServiceClient, describe_failure

# 与 handlink/webui.py 同一套电机 id、限位与弯曲算法；x/y/l1/l2/base 只影响画法，
# 这里按桌面版更宽的比例调过，网页那边的 SVG 不受影响。
MOTORS: List[Dict[str, Any]] = [
    {"id": 102, "name": "拇指1", "max": 100, "x": 60, "y": 206,
     "l1": 42, "l2": 28, "sign": 1, "base": -46},
    {"id": 107, "name": "拇指2", "max": 45, "x": 60, "y": 206,
     "l1": 24, "l2": 16, "sign": 1, "base": -46},
    {"id": 103, "name": "食指", "max": 180, "x": 86, "y": 170,
     "l1": 56, "l2": 38, "sign": 1},
    {"id": 104, "name": "中指", "max": 180, "x": 110, "y": 166,
     "l1": 64, "l2": 42, "sign": 1},
    {"id": 105, "name": "无名指", "max": 180, "x": 134, "y": 170,
     "l1": 56, "l2": 38, "sign": -1},
    {"id": 106, "name": "小指", "max": 180, "x": 158, "y": 176,
     "l1": 46, "l2": 30, "sign": -1},
]
MOTOR_BY_ID = {m["id"]: m for m in MOTORS}

PILL_STYLE = {
    "ok":   "background:#E8F5E9;color:#1B5E20;",
    "warn": "background:#FFF4E5;color:#8A4B00;",
    "bad":  "background:#FDECEA;color:#A4262C;",
    "idle": "background:#F3F3F3;color:#5F5E5A;",
}


class HandCanvas(QWidget):
    """用 QPainter 画一只会跟着角度弯曲的手。

    坐标系与网页的 SVG 完全一致（260×320），这样两边的视觉能对得上。
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._angles: Dict[int, float] = {m["id"]: 0.0 for m in MOTORS}
        self.setMinimumSize(280, 320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_motors(self, motors: Dict[str, Any]) -> None:
        dirty = False
        for m in MOTORS:
            st = motors.get(str(m["id"])) or motors.get(m["id"])
            if not isinstance(st, dict):
                continue
            try:
                angle = float(st.get("angle", 0.0))
            except (TypeError, ValueError):
                continue
            if abs(self._angles[m["id"]] - angle) > 0.05:
                self._angles[m["id"]] = angle
                dirty = True
        if dirty:
            self.update()

    def reset(self) -> None:
        self._angles = {m["id"]: 0.0 for m in MOTORS}
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 只框住手真正占用的区域，按整张 260×320 铺会留出大片空白、手显得很小
        box = QRectF(6, 50, 178, 232)
        scale = min(self.width() / box.width(), self.height() / box.height())
        painter.translate((self.width() - box.width() * scale) / 2,
                          (self.height() - box.height() * scale) / 2)
        painter.scale(scale, scale)
        painter.translate(-box.left(), -box.top())

        stroke = QPen(QColor("#A9BAD9"), 2.0)
        painter.setPen(stroke)
        painter.setBrush(QColor("#E9EFF9"))
        painter.drawRoundedRect(QRectF(64, 166, 112, 96), 26, 26)
        painter.setBrush(QColor("#DCE5F5"))
        painter.drawRoundedRect(QRectF(74, 258, 92, 18), 9, 9)

        for m in MOTORS:
            if m["id"] == 107:          # 拇指2 与拇指1 共用一条链
                continue
            flex = max(0.0, min(1.0, self._angles[m["id"]] / float(m["max"])))
            if m["id"] == 102:
                angle = float(m["base"]) + flex * 140.0      # 拇指外张，单独一套
                bent = flex * 55.0
            else:
                # 四指用同一个卷曲方向（否则无名指会翻到中指上面），
                # 再按指位左右微张，看起来才像一只手而不是四根棍子。
                angle = (m["x"] - 122) * 0.28 + flex * 150.0
                bent = flex * 70.0
            painter.save()
            painter.translate(m["x"], m["y"])
            painter.rotate(angle)
            painter.setPen(QPen(QColor("#9FB1D6"), 1.8))
            painter.setBrush(QColor("#CBD8F0"))
            painter.drawRoundedRect(QRectF(-9, -m["l1"], 18, m["l1"]), 9, 9)
            painter.translate(0, -m["l1"])
            painter.rotate(bent)
            painter.setPen(QPen(QColor("#93A7CE"), 1.8))
            painter.setBrush(QColor("#B7C7E8"))
            painter.drawRoundedRect(QRectF(-8, -m["l2"], 16, m["l2"]), 8, 8)
            painter.restore()


class FingerRow(QWidget):
    """一根手指：名字 + 实时角度 + 滑块 + 电流条。"""

    changed = Signal(int, float)

    def __init__(self, motor: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.motor = motor
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(70)
        self._debounce.timeout.connect(self._emit)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)

        name = StrongBodyLabel(motor["name"], self)
        name.setFixedWidth(52)
        mid = CaptionLabel(str(motor["id"]), self)
        mid.setFixedWidth(26)

        self.angleLabel = QLabel("0.0°", self)
        self.angleLabel.setFixedWidth(54)
        self.angleLabel.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.angleLabel.setStyleSheet(
            f"color:{mono_color()};font-family:Consolas,'Cascadia Mono',monospace;")

        self.slider = Slider(self)
        self.slider.setOrientation(Qt.Orientation.Horizontal)
        self.slider.setRange(0, int(motor["max"]))
        self.slider.setMinimumWidth(120)
        self.slider.setToolTip(f"{motor['name']} 0–{motor['max']}°")

        self.currentLabel = QLabel("0.00A", self)
        self.currentLabel.setFixedWidth(54)
        self.currentLabel.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.currentLabel.setStyleSheet(
            f"color:{mono_color()};opacity:.7;"
            "font-family:Consolas,'Cascadia Mono',monospace;font-size:12px;")

        row.addWidget(name)
        row.addWidget(mid)
        row.addWidget(self.angleLabel)
        row.addWidget(self.slider, 1)
        row.addWidget(self.currentLabel)

        self.slider.valueChanged.connect(self._on_value)
        self.slider.sliderReleased.connect(self._emit)

    def _on_value(self, value: int) -> None:
        self.angleLabel.setText(f"{value:.1f}°")
        # 只有 sliderReleased 才会发是不够的：点滑块轨道（不是拖圆钮）时
        # Qt 只发 valueChanged，手指根本不动。统一走 140 ms 防抖。
        self._debounce.start()

    def _emit(self) -> None:
        self.changed.emit(int(self.motor["id"]), float(self.slider.value()))

    def set_state(self, state: Dict[str, Any]) -> None:
        try:
            angle = float(state.get("angle", 0.0))
            current = float(state.get("current", 0.0))
            limit = float(state.get("current_limit") or 1.0)
        except (TypeError, ValueError):
            return
        if not self.slider.isSliderDown() and not self._debounce.isActive():
            self.slider.blockSignals(True)
            self.slider.setValue(int(round(angle)))
            self.slider.blockSignals(False)
        if not self.slider.isSliderDown():
            self.angleLabel.setText(f"{angle:.1f}°")
        ratio = current / max(limit, 1e-6)
        color = "#C42B1C" if ratio >= 0.85 else ("#B26A00" if ratio >= 0.6 else mono_color())
        self.currentLabel.setText(f"{current:.2f}A")
        self.currentLabel.setStyleSheet(
            f"color:{color};font-family:Consolas,'Cascadia Mono',monospace;font-size:12px;")
        self.currentLabel.setToolTip(f"电流 {current:.2f} A / 限流 {limit:.2f} A（{ratio*100:.0f}%）")

    def set_enabled_rows(self, enabled: bool) -> None:
        self.slider.setEnabled(enabled)


class HandPage(QWidget):
    """手部控制页。"""

    logLine = Signal(str)          # 接口层日志统一交给「日志」页

    def __init__(self, port: int = 8766, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("handPage")
        self.client = ServiceClient(port, self)
        self.client.response.connect(self._on_response)
        self._pose_pending: Dict[int, float] = {}
        self._pose_busy = False

        self.active = False
        self._configured = False
        self.connected = False
        self._commands = 0
        self._reason = "-"
        self._last_state = time.time()
        self._action_buttons: List[PushButton] = []

        self._stateTimer = QTimer(self)
        self._stateTimer.setInterval(160)
        self._stateTimer.timeout.connect(self._poll_state)
        self._statusTimer = QTimer(self)
        self._statusTimer.setInterval(1200)
        self._statusTimer.timeout.connect(self._poll_status)

        self._build()
        self.set_service(port, False)

    # ---------------------------------------------------------------- 界面
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        outer.addWidget(scroll)

        content = QWidget()
        content.setStyleSheet("background:transparent;")
        root = QVBoxLayout(content)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(14)

        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(TitleLabel("手部控制", content))
        head.addWidget(CaptionLabel(
            "原生界面，直连本地服务的同一套接口；拖动滑块即下发，松手前会自动节流。", content))
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addLayout(self._build_left(content), 5)
        body.addLayout(self._build_right(content), 6)
        root.addLayout(body)
        root.addStretch(1)

        scroll.setWidget(content)

    def _build_left(self, parent: QWidget) -> QVBoxLayout:
        left = QVBoxLayout()
        left.setSpacing(14)

        card = SimpleCardWidget(parent)
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(StrongBodyLabel("手部姿态", card))
        top.addStretch(1)
        self.badge = QLabel("未连接", card)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedHeight(24)
        self._set_badge("idle", "服务未运行")
        top.addWidget(self.badge)
        # 之前提示写着「点连接机械手」，界面上却没有这个按钮；掉线后无处可点
        self.btnAttach = PushButton("连接 / 重连", card)
        self.btnAttach.setToolTip("重新打开 CAN 适配器并确认手在线；掉线、换手、"
                                  "先开原厂软件后都可以点这里")
        self.btnAttach.clicked.connect(self._attach)
        top.addWidget(self.btnAttach)
        box.addLayout(top)

        self.canvas = HandCanvas(card)
        box.addWidget(self.canvas, 1)

        self.hintLabel = CaptionLabel("点「连接机械手」确认手真的在线，再拖滑块下发。", card)
        self.hintLabel.setWordWrap(True)
        box.addWidget(self.hintLabel)

        stats = QHBoxLayout()
        stats.setSpacing(18)
        self.cmdLabel = CaptionLabel("指令 0", card)
        self.reasonLabel = CaptionLabel("最近：-", card)
        stats.addWidget(self.cmdLabel)
        stats.addWidget(self.reasonLabel, 1)
        box.addLayout(stats)
        left.addWidget(card)

        actionCard = SimpleCardWidget(parent)
        abox = QVBoxLayout(actionCard)
        abox.setContentsMargins(16, 12, 16, 14)
        abox.setSpacing(8)
        abox.addWidget(StrongBodyLabel("预设动作", actionCard))
        self.actionGrid = QGridLayout()
        self.actionGrid.setHorizontalSpacing(8)
        self.actionGrid.setVerticalSpacing(8)
        abox.addLayout(self.actionGrid)
        self.actionHint = CaptionLabel("服务启动后自动加载 /actions。", actionCard)
        abox.addWidget(self.actionHint)
        left.addWidget(actionCard)
        left.addStretch(1)
        return left

    def _build_right(self, parent: QWidget) -> QVBoxLayout:
        right = QVBoxLayout()
        right.setSpacing(14)

        # 逐指控制
        fingerCard = SimpleCardWidget(parent)
        fbox = QVBoxLayout(fingerCard)
        fbox.setContentsMargins(16, 12, 16, 14)
        fbox.setSpacing(6)
        fbox.addWidget(StrongBodyLabel("逐指控制", fingerCard))
        self.rows: Dict[int, FingerRow] = {}
        for motor in MOTORS:
            row = FingerRow(motor, fingerCard)
            row.changed.connect(self._send_pose)
            self.rows[motor["id"]] = row
            fbox.addWidget(row)
        right.addWidget(fingerCard)

        # AI
        aiCard = SimpleCardWidget(parent)
        abox = QVBoxLayout(aiCard)
        abox.setContentsMargins(16, 12, 16, 14)
        abox.setSpacing(8)
        abox.addWidget(StrongBodyLabel("AI 控制", aiCard))
        line = QHBoxLayout()
        line.setSpacing(8)
        self.aiEdit = LineEdit(aiCard)
        self.aiEdit.setPlaceholderText("先张开，再握拳，然后食指指一下")
        self.aiEdit.returnPressed.connect(lambda: self._send_ai(False))
        self.aiRun = PrimaryPushButton("执行", aiCard)
        self.aiRun.clicked.connect(lambda: self._send_ai(False))
        self.aiPlan = PushButton("只看计划", aiCard)
        self.aiPlan.clicked.connect(lambda: self._send_ai(True))
        line.addWidget(self.aiEdit, 1)
        line.addWidget(self.aiRun)
        line.addWidget(self.aiPlan)
        abox.addLayout(line)
        self.aiLabel = CaptionLabel(
            "技能白名单：张开 / 握拳 / 捏 / 剪刀 / 食指指 / 指定角度 / 保持", aiCard)
        self.aiLabel.setWordWrap(True)
        abox.addWidget(self.aiLabel)
        right.addWidget(aiCard)

        # 动作与录制
        recCard = SimpleCardWidget(parent)
        rbox = QVBoxLayout(recCard)
        rbox.setContentsMargins(16, 12, 16, 14)
        rbox.setSpacing(8)
        rbox.addWidget(StrongBodyLabel("动作 / 录制", recCard))
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.recStart = PushButton("开始录制", recCard)
        self.recStart.clicked.connect(self._start_record)
        self.recStop = PushButton("停止并分析", recCard)
        self.recStop.clicked.connect(self._stop_record)
        self.stopBtn = PushButton("停止手部", recCard)
        self.stopBtn.clicked.connect(self._send_stop)
        btns.addWidget(self.recStart)
        btns.addWidget(self.recStop)
        btns.addWidget(self.stopBtn)
        btns.addStretch(1)
        rbox.addLayout(btns)

        self.recHint = CaptionLabel("录制结束后这里显示行程、峰值电流、电流占用率。", recCard)
        self.recHint.setWordWrap(True)
        rbox.addWidget(self.recHint)

        self.statsTable = TableWidget(recCard)
        self.statsTable.setColumnCount(7)
        self.statsTable.setHorizontalHeaderLabels(
            ["手指", "最小", "最大", "行程", "峰速", "峰值电流", "占用"])
        self.statsTable.verticalHeader().setVisible(False)
        self.statsTable.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.statsTable.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.statsTable.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.statsTable.verticalHeader().setDefaultSectionSize(28)
        self.statsTable.setFixedHeight(232)
        self.statsTable.setVisible(False)
        rbox.addWidget(self.statsTable)
        right.addWidget(recCard)

        # 接口日志不再占卡片：统一发到「日志」页，右栏只留操作
        right.addStretch(1)
        return right

    # ---------------------------------------------------------------- 状态
    def set_service(self, port: int, running: bool) -> None:
        port = int(port)
        running = bool(running)
        if self._configured and self.active == running and self.client.port == port:
            return                      # 每秒一次的健康检查不该反复重启轮询
        self._configured = True
        self.client.set_port(port)
        self.active = running
        for row in self.rows.values():
            row.set_enabled_rows(self.active)
        for btn in (self.aiRun, self.aiPlan, self.recStart, self.recStop,
                    self.stopBtn, self.btnAttach):
            btn.setEnabled(self.active)
        if self.active:
            self._stateTimer.start()
            self._statusTimer.start()
            self._append_log(f"已接上服务端口 {port}")
            self.hintLabel.setText("正在读取手部状态…")
            self._load_actions()
            self._poll_status()
            self._poll_state()
        else:
            self._stateTimer.stop()
            self._statusTimer.stop()
            self.connected = False
            self._set_badge("idle", "服务未运行")
            self.hintLabel.setText("服务未启动。先到「概览」页点「启动服务」。")
            self.canvas.reset()

    def shutdown(self) -> None:
        """窗口退出时停掉轮询，避免线程池里有请求还在跑。"""
        self._stateTimer.stop()
        self._statusTimer.stop()
        self.client.shutdown()

    def demo_fill(self) -> None:
        """截图专用：塞一份假数据，不连服务。"""
        self._stateTimer.stop()
        self._statusTimer.stop()
        sample = {102: 18.0, 107: 7.0, 103: 26.0, 104: 31.0, 105: 24.0, 106: 17.0}
        motors = {str(mid): {"angle": angle, "current": 0.18 + angle / 900.0,
                             "current_limit": 1.0}
                  for mid, angle in sample.items()}
        self.canvas.set_motors(motors)
        for mid, row in self.rows.items():
            row.set_state(motors[str(mid)])
        self._set_badge("ok", "已连接 · can 0x64")
        self.hintLabel.setText("✓ CAN 心跳正常 · 六指 6 路有回传")
        self._render_actions([
            {"name": "wave", "label": "挥手", "poses": ["open", "close"]},
            {"name": "grip", "label": "抓握", "poses": ["open", "fist"]},
            {"name": "point", "label": "指点", "poses": ["open", "index"]},
        ])
        self._append_log("✓ /actions 已加载 3 组预设动作")
        self._append_log("✓ /pose 拇指1 → 18.0°")
        self._commands = 4
        self.cmdLabel.setText("指令 4")
        for row in self.rows.values():
            row.set_enabled_rows(True)
        for btn in (self.aiRun, self.aiPlan, self.recStart, self.recStop,
                    self.stopBtn, self.btnAttach):
            btn.setEnabled(True)
        self.aiLabel.setText("rules · 张开 → 握拳 → 食指指（3 步，约 2.4 s）")

    def _set_badge(self, kind: str, text: str) -> None:
        self.badge.setText(text)
        self.badge.setStyleSheet(
            "QLabel{" + PILL_STYLE.get(kind, PILL_STYLE["idle"]) +
            "border-radius:12px;padding:0 12px;font-size:12px;font-weight:500;}")

    def _append_log(self, line: str) -> None:
        self.logLine.emit(f"[hand] {line}")

    def _note(self, path: str, ok: bool, payload: Dict[str, Any], status: int) -> None:
        self._commands += 1
        self.cmdLabel.setText(f"指令 {self._commands}")
        if ok:
            self._append_log(f"✓ {path}")
        else:
            self._append_log(f"✗ {path} · {describe_failure(payload, status)}")
        reason = payload.get("reason")
        if reason:
            self._reason = str(reason)
            self.reasonLabel.setText(f"最近：{self._reason}")

    # ---------------------------------------------------------------- 轮询
    def _poll_state(self) -> None:
        if not self.active:
            return
        self.client.get("/state", tag="state", timeout=1.5, skip_if_busy=True)

    def _poll_status(self) -> None:
        if not self.active:
            return
        self.client.get("/hand/status", tag="status", timeout=1.5, skip_if_busy=True)

    def _load_actions(self) -> None:
        self.client.get("/actions", tag="actions", timeout=2.0, skip_if_busy=True)

    # ---------------------------------------------------------------- 动作
    def _attach(self) -> None:
        if not self.active:
            self.hintLabel.setText("服务没在跑，先回「控制台」启动服务。")
            return
        self.btnAttach.setEnabled(False)
        self.badge.setText("连接中…")
        self.client.post("/hand/attach", {"bus": "can"}, "attach", timeout=30.0)

    def _send_pose(self, motor_id: int, angle: float) -> None:
        if not self.active:
            return
        # 同一时刻只放一条 /pose 出去：连续拖五根手指时并发五条，服务端
        # 会在 CAN 上排队，后到的反而被丢掉。这里按关节合并，最新值优先。
        self._pose_pending[int(motor_id)] = round(float(angle), 1)
        if not self._pose_busy:
            self._flush_pose()

    def _flush_pose(self) -> None:
        if not self._pose_pending:
            self._pose_busy = False
            return
        # 一次把攒下的手指全发走。以前是一根一根发，六根手指就是六个来回，
        # 最后那根要等三百多毫秒，看起来就是"拖了没反应"。
        motors = {str(mid): {"angle": ang} for mid, ang in self._pose_pending.items()}
        self._pose_pending.clear()
        self._pose_busy = True
        self.client.post("/pose", {"motors": motors, "reason": "native"},
                         tag="pose", timeout=10.0)

    def _send_stop(self) -> None:
        if self.active:
            self.client.post("/stop", {}, tag="stop", timeout=6.0)

    def _send_ai(self, dry: bool) -> None:
        text = self.aiEdit.text().strip()
        if not text:
            return
        if not self.active:
            InfoBar.warning("服务未运行", "先启动服务再让 AI 执行。", parent=self, duration=3000)
            return
        self.aiLabel.setText("解析中…")
        self.aiRun.setEnabled(False)
        self.client.post("/ai", {"text": text, "dry_run": bool(dry)}, tag="ai", timeout=60.0)

    def _start_record(self) -> None:
        if not self.active:
            return
        path = f"demo/native-{int(time.time())}.jsonl"
        self.client.post("/record/start", {"path": path, "hz": 20}, tag="rec_start")

    def _stop_record(self) -> None:
        if self.active:
            self.client.post("/record/stop", {}, tag="rec_stop", timeout=20.0)

    def _run_action(self, name: str) -> None:
        if self.active:
            self.client.post("/action", {"name": name}, tag="action", timeout=90.0)

    def _render_actions(self, actions: List[Dict[str, Any]]) -> None:
        for btn in self._action_buttons:
            self.actionGrid.removeWidget(btn)
            btn.deleteLater()
        self._action_buttons.clear()
        if not actions:
            self.actionHint.setText("没有可用动作组（/actions 返回为空）。")
            return
        self.actionHint.setText(f"共 {len(actions)} 组；点一下按顺序播放。")
        for index, item in enumerate(actions):
            name = str(item.get("name") or "")
            label = str(item.get("label") or name)
            btn = PushButton(label, self)
            poses = item.get("poses") or []
            if poses:
                btn.setToolTip(" → ".join(str(p) for p in poses))
            btn.clicked.connect(lambda _=False, n=name: self._run_action(n))
            self.actionGrid.addWidget(btn, index // 3, index % 3)
            self._action_buttons.append(btn)
        for column in range(3):
            self.actionGrid.setColumnStretch(column, 1)

    def _render_stats(self, stats: Dict[str, Any]) -> None:
        motors = stats.get("motors") or {}
        order = {str(m["id"]): i for i, m in enumerate(MOTORS)}
        rows = sorted(motors.items(), key=lambda kv: order.get(str(kv[0]), 99))
        self.statsTable.setRowCount(len(rows))
        for r, (_mid, m) in enumerate(rows):
            values = [
                str(m.get("name", "")),
                f"{m.get('angle_min', 0):.0f}°",
                f"{m.get('angle_max', 0):.0f}°",
                f"{m.get('rom', 0):.0f}°",
                f"{m.get('speed_max', 0):.0f}",
                f"{m.get('current_max', 0):.2f}A",
                f"{float(m.get('current_peak_ratio', 0)) * 100:.0f}%",
            ]
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                if c:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.statsTable.setItem(r, c, item)
        self.statsTable.setVisible(bool(rows))
        self.recHint.setText(
            f"{stats.get('samples', 0)} 帧 / {stats.get('duration_s', 0)}s")

    # ---------------------------------------------------------------- 响应
    def _on_response(self, tag: str, ok: bool, status: int, payload: Dict[str, Any]) -> None:
        if tag == "state":
            if ok:
                motors = payload.get("motors") or {}
                self.canvas.set_motors(motors)
                for mid, row in self.rows.items():
                    st = motors.get(str(mid))
                    if isinstance(st, dict):
                        row.set_state(st)
                self._last_state = time.time()
            return

        if tag == "attach":
            self.btnAttach.setEnabled(True)
            bus = str(payload.get("bus") or "?")
            connected = bool(payload.get("connected"))
            if ok and connected:
                hand_id = payload.get("hand_id")
                suffix = f" 0x{int(hand_id):02X}" if hand_id else ""
                self._set_badge("ok", f"已连接 · {bus}{suffix}")
                self.hintLabel.setText(str(payload.get("detail") or "已连上真实手。"))
                self._append_log(f"已连接 {bus}{suffix}")
                self._load_actions()
                self._poll_status()
            elif ok:
                self._set_badge("warn", f"未连接 · {bus}")
                self.hintLabel.setText(str(payload.get("detail") or "总线起来了，但没看到手回包。"))
                self._append_log(f"连接后仍无回包：{payload.get('detail')}")
            else:
                self._set_badge("bad", "连接失败")
                self.hintLabel.setText("✗ " + describe_failure(payload, status))
                self._append_log("连接失败：" + describe_failure(payload, status))
            return

        if tag == "status":
            if not ok:
                self._set_badge("bad", "服务断开")
                return
            bus = str(payload.get("bus") or "?")
            connected = bool(payload.get("connected"))
            self.connected = connected
            if connected:
                hand_id = payload.get("hand_id")
                suffix = f" 0x{int(hand_id):02X}" if hand_id else ""
                self._set_badge("ok", f"已连接 · {bus}{suffix}")
                parts = []
                detail = str(payload.get("detail") or "").strip()
                if detail:
                    parts.append(detail)
                if payload.get("motors"):
                    parts.append(f"六指 {payload['motors']} 路有回传")
                self.hintLabel.setText("✓ " + " · ".join(parts) if parts
                                       else "已连上，可以拖滑块下发。")
            else:
                self._set_badge("warn" if bus == "sim" else "bad", f"未连接 · {bus}")
                self.hintLabel.setText(payload.get("detail") or "还没确认连接。")
            return

        if tag == "actions":
            if ok:
                actions = payload.get("actions") or []
                self._render_actions(actions)
                self._append_log(f"已加载 {len(actions)} 组预设动作")
            else:
                self.actionHint.setText(describe_failure(payload, status))
            return

        if tag == "ai":
            self.aiRun.setEnabled(self.active)
            plan = payload.get("plan") or {}
            source = plan.get("source") if isinstance(plan, dict) else ""
            explain = payload.get("explain") or ""
            text = " · ".join([p for p in (str(source or ""), str(explain)) if p]) or "无计划"
            if not ok:
                text += f"（{describe_failure(payload, status)}）"
            self.aiLabel.setText(text)
            self._note("/ai", ok, payload, status)
            return

        if tag == "rec_start":
            if ok:
                self.recStart.setEnabled(False)
                self.recStop.setEnabled(True)
                self.recHint.setText(f"录制中 → {payload.get('path', '')}")
                self.statsTable.setVisible(False)
            else:
                self.recHint.setText(describe_failure(payload, status))
            self._note("/record/start", ok, payload, status)
            return

        if tag == "rec_stop":
            self.recStart.setEnabled(self.active)
            self.recStop.setEnabled(self.active)
            if ok and isinstance(payload.get("stats"), dict):
                self._render_stats(payload["stats"])
            else:
                self.recHint.setText(describe_failure(payload, status))
            self._note("/record/stop", ok, payload, status)
            return

        if tag == "pose":
            self._note("/pose", ok, payload, status)
            if not ok:
                self.hintLabel.setText("✗ " + describe_failure(payload, status))
                self._append_log("下发失败：" + describe_failure(payload, status))
                self._pose_pending.clear()
            self._flush_pose()
            return

        if tag in ("action", "stop"):
            self._note(f"/{tag}", ok, payload, status)
            return
