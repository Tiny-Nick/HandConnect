"""桌面外壳的界面：概览、手部控制、日志、设置四页 + 托盘。

界面只负责显示和收集参数，进程与 HTTP 都由 :mod:`desktop.runtime` 处理。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QFont, QIntValidator, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QGridLayout, QHBoxLayout, QLabel, QMenu, QMessageBox,
    QSizePolicy, QSystemTrayIcon, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, ComboBox, FluentIcon as FIF, FluentWindow, IconWidget,
    InfoBar, InfoBarPosition, LineEdit, NavigationItemPosition,
    PrimaryPushButton, PushButton, SimpleCardWidget, StrongBodyLabel,
    SmoothScrollArea, SubtitleLabel, SwitchButton, TextEdit, TitleLabel,
    isDarkTheme,
)

from . import runtime
from .armcontrol import ArmControlPanel
from .client import ServiceClient, describe_failure
from .handpage import HandPage
from .camerapage import CameraPage

from .armpage import ArmPage

STATE_STYLE = {
    "ok":   ("#E8F5E9", "#1B5E20"),
    "warn": ("#FFF4E5", "#8A4B00"),
    "bad":  ("#FDECEA", "#A4262C"),
    "idle": ("#F3F3F3", "#5F5E5A"),
}

MODE_LABELS = ["自动探测", "仅仿真", "真机 CAN"]
MODE_KEYS = ["auto", "sim", "can"]


class PortEdit(LineEdit):
    """端口输入。

    qfluentwidgets 1.11.3 的 SpinBox 在 Qt 6.12 下会把内部 QLineEdit 挤成 1px，
    数字完全看不见；端口只需要一个带范围校验的输入框，用 LineEdit 更稳。
    """

    def __init__(self, value: int = 8766, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setValidator(QIntValidator(1024, 65535, self))
        self.setText(str(int(value)))
        self.setFixedWidth(96)

    def value(self) -> int:
        try:
            return int(self.text())
        except (TypeError, ValueError):
            return 8766

    def setValue(self, value: int) -> None:
        self.setText(str(int(value)))


class StatusCard(SimpleCardWidget):
    """一张设备状态卡：标题 + 状态胶囊 + 主值 + 说明。"""

    def __init__(self, icon: FIF, title: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        box = QVBoxLayout(self)
        box.setContentsMargins(18, 15, 18, 15)
        box.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.iconWidget = IconWidget(icon, self)
        self.iconWidget.setFixedSize(18, 18)
        self.titleLabel = StrongBodyLabel(title, self)
        self.pill = QLabel("未启动", self)
        self.pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pill.setFixedHeight(22)
        top.addWidget(self.iconWidget)
        top.addWidget(self.titleLabel)
        top.addStretch(1)
        top.addWidget(self.pill)
        box.addLayout(top)

        self.valueLabel = SubtitleLabel("—", self)
        box.addWidget(self.valueLabel)
        self.detailLabel = CaptionLabel("—", self)
        self.detailLabel.setWordWrap(True)
        box.addWidget(self.detailLabel)
        box.addStretch(1)

        self.set_status("idle", "未启动", "—", "—")

    def set_status(self, kind: str, pill: str, value: str, detail: str) -> None:
        bg, fg = STATE_STYLE.get(kind, STATE_STYLE["idle"])
        self.pill.setText(pill)
        self.pill.setStyleSheet(
            f"QLabel{{background:{bg};color:{fg};border-radius:11px;"
            f"padding:0 10px;font-size:12px;font-weight:500;}}")
        self.valueLabel.setText(value)
        self.detailLabel.setText(detail)
        self.detailLabel.setToolTip(detail)


class OverviewPage(QWidget):
    """首页即控制台：服务起停、臂的使能/速度/归位/拖动、手的快动作。

    只放「日常真的要动手点」的东西。逐指角度、关节微调、位姿库这些留给各自的
    功能页，免得首页又变成一堵按钮墙——这一版就是被这么抱怨的。
    """

    startRequested = Signal()
    stopRequested = Signal()
    consoleRequested = Signal()
    pageRequested = Signal(str)
    nativeRequested = Signal(str)

    def __init__(self, cfg: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("overviewPage")
        self.cfg = dict(cfg or {})
        self.active = False
        self._port = int(self.cfg.get("port") or 8766)
        self._hand_actions: list = []

        self.client = ServiceClient(self._port, self)
        self.client.response.connect(self._on_response)

        # 窗口压到最小（1040x700）时，这一页的内容会比可视区高；包一层滚动区，
        # 免得协作臂那几个按钮被卡片边缘裁掉。
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget(scroll)
        inner.setStyleSheet("background:transparent;")
        scroll.setWidget(inner)
        outer.addWidget(scroll)

        root = QVBoxLayout(inner)
        root.setContentsMargins(30, 20, 30, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(TitleLabel("控制台", self))
        caption = CaptionLabel(
            "服务起停、协作臂使能与归位、灵巧手快动作都在这一页；细节到各自的功能页调。",
            self)
        caption.setWordWrap(True)      # 窄窗口下换行，别把右边那排按钮挤出边界
        titles.addWidget(caption)
        head.addLayout(titles, 1)
        for label, target, icon in (
                ("手部控制", "native:hand", FIF.FINGERPRINT),
                ("三维机械臂", "native:arm", FIF.ROBOT),
                ("摄像头", "native:camera", FIF.CAMERA)):
            btn = PushButton(label, self)
            btn.setIcon(icon.icon())
            btn.clicked.connect(lambda _=False, t=target: self._open_target(t))
            head.addWidget(btn)
        self.webBtn = PushButton("网页版", self)
        self.webBtn.setIcon(FIF.GLOBE.icon())
        self.webBtn.setToolTip("需要网页独有的功能（二维手绘轨迹、相机叠加、SSM）时再用")
        self.webBtn.clicked.connect(self.consoleRequested)
        head.addWidget(self.webBtn)
        root.addLayout(head)

        root.addWidget(self._build_service_card())

        row = QHBoxLayout()
        row.setSpacing(12)
        self.armPanel = ArmControlPanel(self.client, compact=True, parent=self)
        self.armPanel.notice.connect(self._on_notice)
        row.addWidget(self.armPanel, 3)
        row.addWidget(self._build_hand_card(), 2)
        root.addLayout(row)

        grid = QHBoxLayout()
        grid.setSpacing(12)
        self.serviceCard = StatusCard(FIF.CONNECT, "本地服务", self)
        self.handCard = StatusCard(FIF.FINGERPRINT, "灵巧手", self)
        self.armCard = StatusCard(FIF.ROBOT, "协作臂", self)
        self.cameraCard = StatusCard(FIF.CAMERA, "相机", self)
        # 型号收进 tooltip，卡片标题保持短——1040 宽时四张卡才排得下
        self.handCard.setToolTip("灵巧手 LG-603（6 路 CAN 电机）")
        self.armCard.setToolTip("协作臂 Dobot Nova 5")
        for card in (self.serviceCard, self.handCard, self.armCard, self.cameraCard):
            card.setMinimumHeight(102)
            grid.addWidget(card, 1)
        root.addLayout(grid)

        logCard = self._build_log_card()
        # 不限高的话，1080p 下这块会拉到半屏，空着像渲染坏了
        logCard.setMaximumHeight(240)
        root.addWidget(logCard)
        root.addStretch(1)

        self.set_idle()

    # ------------------------------------------------------------ 装配
    def _pill(self, text: str = "—", kind: str = "idle") -> QLabel:
        label = QLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFixedHeight(22)
        bg, fg = STATE_STYLE.get(kind, STATE_STYLE["idle"])
        label.setStyleSheet(f"QLabel{{background:{bg};color:{fg};border-radius:9px;"
                            f"padding:0 9px;font-size:12px;}}")
        return label

    def _set_pill(self, label: QLabel, text: str, kind: str) -> None:
        bg, fg = STATE_STYLE.get(kind, STATE_STYLE["idle"])
        label.setText(text)
        label.setStyleSheet(f"QLabel{{background:{bg};color:{fg};border-radius:9px;"
                            f"padding:0 9px;font-size:12px;}}")

    def _build_service_card(self) -> SimpleCardWidget:
        card = SimpleCardWidget(self)
        grid = QGridLayout(card)
        grid.setContentsMargins(18, 12, 18, 12)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        self.modeBox = ComboBox(card)
        self.modeBox.addItems(MODE_LABELS)
        self.modeBox.setFixedWidth(132)

        self.portBox = PortEdit(8766, card)

        self.armEdit = LineEdit(card)
        self.armEdit.setFixedWidth(138)
        self.armEdit.setPlaceholderText("192.168.5.1")

        grid.addWidget(CaptionLabel("运行模式", card), 0, 0)
        grid.addWidget(self.modeBox, 0, 1)
        grid.addWidget(CaptionLabel("端口", card), 0, 2)
        grid.addWidget(self.portBox, 0, 3)
        grid.addWidget(CaptionLabel("协作臂", card), 0, 4)
        grid.addWidget(self.armEdit, 0, 5)

        self.hintLabel = CaptionLabel(
            "自动探测：有 CAN 适配器就连真机，没有就仿真；臂可达就连 30004。", card)
        self.hintLabel.setWordWrap(True)
        grid.addWidget(self.hintLabel, 1, 0, 1, 6)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.startBtn = PrimaryPushButton("启动服务", card, FIF.PLAY)
        self.startBtn.setFixedWidth(118)
        self.stopBtn = PushButton("停止", card)
        self.stopBtn.setIcon(FIF.PAUSE.icon())
        self.stopBtn.setFixedWidth(86)
        buttons.addWidget(self.startBtn)
        buttons.addWidget(self.stopBtn)
        grid.addLayout(buttons, 0, 6, 2, 1,
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.setColumnStretch(6, 1)

        self.startBtn.clicked.connect(self.startRequested)
        self.stopBtn.clicked.connect(self.stopRequested)
        return card

    def _build_hand_card(self) -> SimpleCardWidget:
        card = SimpleCardWidget(self)
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 13, 16, 13)
        box.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(StrongBodyLabel("灵巧手", card))
        self.handPill = self._pill("未连接")
        head.addWidget(self.handPill)
        head.addStretch(1)
        self.handStopBtn = PushButton("停止", card)
        self.handStopBtn.setFixedWidth(64)
        self.handStopBtn.clicked.connect(self._hand_stop)
        head.addWidget(self.handStopBtn)
        box.addLayout(head)

        self.handDetail = CaptionLabel("服务启动后显示", card)
        self.handDetail.setWordWrap(True)
        box.addWidget(self.handDetail)

        self.handActionBox = QGridLayout()
        self.handActionBox.setHorizontalSpacing(6)
        self.handActionBox.setVerticalSpacing(6)
        box.addLayout(self.handActionBox)
        self.handEmpty = CaptionLabel("服务启动后加载预设动作。", card)
        box.addWidget(self.handEmpty)
        box.addStretch(1)
        return card

    def _build_log_card(self) -> SimpleCardWidget:
        """最近几行服务输出。不切到「日志」页也能看见出了什么事。"""
        card = SimpleCardWidget(self)
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 11, 16, 11)
        box.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(StrongBodyLabel("最近输出", card))
        head.addStretch(1)
        head.addWidget(CaptionLabel("完整日志在「日志」页", card))
        box.addLayout(head)

        # QTextEdit 的占位文字在 Fluent 样式下和底色一样白，等于没有；单独放一行
        # 提示，出第一行日志时收起来。
        self.logHint = CaptionLabel(
            "启动服务后，服务端的输出会实时出现在这里。"
            "（接管已在运行的外部服务时没有标准输出，请到「日志」页查看。）", card)
        self.logHint.setWordWrap(True)
        self.logHint.setStyleSheet(
            "color:#9AA4B2;" if isDarkTheme() else "color:#6B7280;")
        box.addWidget(self.logHint)

        self.logView = TextEdit(card)
        self.logView.setReadOnly(True)
        self.logView.setFont(QFont("Consolas", 9))
        # 给一块"终端"底色：空着的时候也不像一块没画完的白板
        inset = ("rgba(255,255,255,0.05)" if isDarkTheme()
                 else "rgba(15,23,42,0.035)")
        # 正文颜色也得写死：Fluent 给 TextEdit 的默认色在浅色主题下接近白
        fg = "#E6ECFF" if isDarkTheme() else "#1F2328"
        self.logView.setStyleSheet(
            f"TextEdit{{background:{inset};border:none;border-radius:6px;"
            f"padding:8px 10px;color:{fg};}}")
        self.logView.setMinimumHeight(96)
        box.addWidget(self.logView, 1)
        return card

    def append_log(self, line: str) -> None:
        if self.logHint.isVisible():
            self.logHint.hide()
        self.logView.append(line)
        doc = self.logView.document()
        if doc.blockCount() > 300:
            cursor = self.logView.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            cursor.movePosition(QTextCursor.MoveOperation.Down,
                                QTextCursor.MoveMode.KeepAnchor, 100)
            cursor.removeSelectedText()
        self.logView.moveCursor(QTextCursor.MoveOperation.End)

    # ------------------------------------------------------------ 手部动作
    def set_hand_actions(self, actions: list) -> None:
        """用 /actions 的清单铺一排快捷按钮（不在客户端写死角度）。"""
        if not actions or len(actions) == len(self._hand_actions):
            return
        self._hand_actions = list(actions)
        while self.handActionBox.count():
            item = self.handActionBox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for i, act in enumerate(self._hand_actions[:6]):
            name = str(act.get("name") or "")
            label = str(act.get("label") or name)
            btn = PushButton(label, self)
            btn.setToolTip(f"{label}（{name}）")
            btn.clicked.connect(lambda _=False, n=name: self._hand_action(n))
            self.handActionBox.addWidget(btn, i // 3, i % 3)
        self.handEmpty.setVisible(not self._hand_actions)

    def _hand_action(self, name: str) -> None:
        if not self.active:
            return
        self.client.post("/action", {"name": name}, "hand_action", timeout=20.0)

    def _hand_stop(self) -> None:
        if self.active:
            self.client.post("/stop", {}, "hand_stop", timeout=6.0)

    # ------------------------------------------------------------ 事件
    def _on_notice(self, text: str, ok: bool) -> None:
        # 同一句失败提示 6 秒内只弹一次：连点按钮时不该叠一屏红条。
        if not ok:
            now = time.time()
            last_text, last_at = getattr(self, "_notice_stamp", ("", 0.0))
            if text == last_text and now - last_at < 6.0:
                return
            self._notice_stamp = (text, now)
        if ok:
            InfoBar.success("完成", text, parent=self, duration=2600,
                            position=InfoBarPosition.TOP_RIGHT)
        else:
            InfoBar.warning("注意", text, parent=self, duration=6000,
                            position=InfoBarPosition.TOP_RIGHT)

    def _on_response(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        if tag == "actions":
            if ok:
                self.set_hand_actions(payload.get("actions") or [])
            return
        if tag == "hand_action":
            self._on_notice("动作已下发。" if ok else
                            f"动作失败：{describe_failure(payload, status)}", ok)
            return
        if tag == "hand_stop":
            self._on_notice("已停止手部动作。" if ok else
                            f"停止失败：{describe_failure(payload, status)}", ok)

    def _open_target(self, target: str) -> None:
        if target.startswith("native:"):
            self.nativeRequested.emit(target.split(":", 1)[1])
        else:
            self.pageRequested.emit(target)

    # ------------------------------------------------------------ 配置
    def load_config(self, cfg: Dict[str, Any]) -> None:
        self.cfg = dict(cfg or {})
        self.modeBox.setCurrentIndex(MODE_KEYS.index(cfg.get("mode", "auto"))
                                      if cfg.get("mode") in MODE_KEYS else 0)
        self.portBox.setValue(int(cfg.get("port") or 8766))
        self.armEdit.setText(str(cfg.get("arm_ip") or ""))

    def options(self) -> Dict[str, Any]:
        return {
            "mode": MODE_KEYS[self.modeBox.currentIndex()],
            "port": int(self.portBox.value()),
            "arm_ip": self.armEdit.text().strip(),
        }

    def set_buttons(self, running: bool, starting: bool = False) -> None:
        self.startBtn.setEnabled(not running and not starting)
        self.stopBtn.setEnabled(running and not starting)

    def show_plan(self, plan: runtime.LaunchPlan) -> None:
        bits = [plan.summary]
        if plan.can_detail and not plan.can_ok:
            bits.append(f"CAN：{plan.can_detail}")
        if plan.arm_detail and not plan.arm_ok:
            bits.append(f"臂：{plan.arm_detail}")
        self.hintLabel.setText(" · ".join(bits))

    def set_service_state(self, state: str, detail: str) -> None:
        running = state == "running"
        was_running = self.active
        if state == "starting":
            self.serviceCard.set_status("warn", "启动中", "等待服务就绪", detail)
            self.set_buttons(False, starting=True)
        elif running:
            self._port = int(self.portBox.value())
            self.serviceCard.set_status("ok", "运行中", f"端口 {self._port}", detail)
            self.set_buttons(True)
        elif state == "error":
            self.serviceCard.set_status("bad", "异常", "服务未运行", detail)
            self.set_buttons(False)
        else:
            self.serviceCard.set_status("idle", "已停止", "服务未运行", detail)
            self.set_buttons(False)
        self.active = running
        self.armPanel.set_service(self._port, running)
        if running and not was_running:
            self.client.get("/actions", "actions", timeout=3.0)
        elif not running:
            self._set_pill(self.handPill, "未连接", "idle")

    def set_idle(self) -> None:
        self.active = False
        self.serviceCard.set_status("idle", "已停止", "服务未启动", "点「启动服务」拉起本地服务")
        self.handCard.set_status("idle", "未知", "—", "服务启动后显示")
        self.armCard.set_status("idle", "未知", "—", "服务启动后显示")
        self.cameraCard.set_status("idle", "未知", "—", "服务启动后显示")
        self._set_pill(self.handPill, "未连接", "idle")
        self.handDetail.setText("服务启动后显示")
        self.armPanel.set_service(self._port, False)
        self.set_buttons(False)

    def update_cards(self, health: Dict[str, Any], hand: Dict[str, Any],
                     arm: Dict[str, Any]) -> None:
        port = self._port
        uptime = float(health.get("uptime_s") or 0)
        bus = str(health.get("bus") or "?")
        self.serviceCard.set_status(
            "ok", "运行中", f"端口 {port}",
            f"已运行 {uptime:.0f}s · 总线 {bus} · 录制{'中' if health.get('recording') else '关'}")

        if hand.get("connected"):
            frames = int(hand.get("frames") or 0)
            hid = hand.get("hand_id") or "?"
            calib = "已校准" if hand.get("calibrated") else "未校准"
            self.handCard.set_status("ok", "已连接", f"CAN {hid}",
                                     f"{frames:,} 帧 · {calib}")
            self._set_pill(self.handPill, "已连接", "ok")
            self.handDetail.setText(f"CAN {hid} · {frames:,} 帧 · {calib}")
        elif hand.get("bus") == "sim":
            self.handCard.set_status("warn", "仿真", "仿真总线",
                                     hand.get("detail") or "没接真手；动作、录制仍可跑")
            self._set_pill(self.handPill, "仿真", "warn")
            self.handDetail.setText(hand.get("detail") or "仿真总线，动作可以跑但不动真手")
        else:
            self.handCard.set_status("bad", "未连接", "真机未响应",
                                     hand.get("detail") or "检查 USB-CAN 与供电")
            self._set_pill(self.handPill, "未连接", "bad")
            self.handDetail.setText(hand.get("detail") or "检查 USB-CAN 与供电")

        if arm.get("online"):
            joints = arm.get("joints") or []
            j1 = f"J1 {joints[0]:.1f}°" if joints else "在线"
            enabled = "已使能" if arm.get("enabled") else "未使能"
            speed = arm.get("speed_scaling")
            extra = f" · 速度 {speed}%" if speed is not None else ""
            self.armCard.set_status("ok", "在线", j1,
                                    f"{enabled}{extra} · {arm.get('mode_name', '')}")
        else:
            err = arm.get("error") or "30004 未连上"
            self.armCard.set_status("idle", "未连接", "三维视图用仿真", str(err)[:90])
        self.armPanel.apply_state(arm)

        cam = health.get("camera") or {}
        if cam.get("running"):
            size = cam.get("size") or [0, 0]
            self.cameraCard.set_status(
                "ok", "采集中", f"{size[0]}×{size[1]}",
                f"{cam.get('fps', 0)} fps · 识别{'开' if cam.get('recognition') else '关'}")
        else:
            self.cameraCard.set_status("idle", "未打开", "—", "到「摄像头」页开设备")

    def shutdown(self) -> None:
        self.armPanel.shutdown()
        self.client.shutdown()


class LogPage(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("logPage")
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(12)

        root.addWidget(TitleLabel("服务日志", self))
        root.addWidget(CaptionLabel("服务进程的 stdout / stderr 原样显示；出错时先看这里。", self))

        bar = QHBoxLayout()
        bar.setSpacing(8)
        clearBtn = PushButton("清空", self)
        clearBtn.clicked.connect(self.clear)
        copyBtn = PushButton("复制全部", self)
        copyBtn.clicked.connect(self.copy_all)
        folderBtn = PushButton("打开日志目录", self)
        folderBtn.setIcon(FIF.FOLDER.icon())
        folderBtn.clicked.connect(self.open_folder)
        bar.addWidget(clearBtn)
        bar.addWidget(copyBtn)
        bar.addWidget(folderBtn)
        bar.addStretch(1)
        bar.addWidget(CaptionLabel("自动滚动", self))
        self.autoScroll = SwitchButton(self)
        self.autoScroll.setOnText("")
        self.autoScroll.setOffText("")
        self.autoScroll.setChecked(True)
        bar.addWidget(self.autoScroll)
        root.addLayout(bar)

        self.text = TextEdit(self)
        self.text.setReadOnly(True)
        self.text.setFont(QFont("Consolas", 9))
        self.text.setPlaceholderText("服务启动后，日志会出现在这里。")
        root.addWidget(self.text, 1)

    def append(self, line: str) -> None:
        self.text.append(line)
        doc = self.text.document()
        if doc.blockCount() > 3000:
            self.text.clear()
            self.text.append("[shell] 日志过长，已截断前面的内容；完整日志见文件。")
        if self.autoScroll.isChecked():
            self.text.moveCursor(QTextCursor.MoveOperation.End)

    def clear(self) -> None:
        self.text.clear()

    def copy_all(self) -> None:
        QApplication.clipboard().setText(self.text.toPlainText())

    def open_folder(self) -> None:
        runtime.LOG_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(runtime.LOG_DIR)))


class SettingsPage(QWidget):
    saveRequested = Signal()
    quitRequested = Signal()

    def __init__(self, cfg: Dict[str, Any], parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("settingsPage")
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 24, 32, 24)
        root.setSpacing(12)

        root.addWidget(TitleLabel("设置", self))
        root.addWidget(CaptionLabel("改完点保存；端口和模式在下次启动服务时生效。", self))

        startCard, startGrid = self._section("启动参数")
        self.modeBox = ComboBox(startCard)
        self.modeBox.addItems(MODE_LABELS)
        self.portBox = PortEdit(8766, startCard)
        self.armEdit = LineEdit(startCard)
        self.rootEdit = LineEdit(startCard)
        self.rootEdit.setReadOnly(True)
        self._row(startGrid, 0, "运行模式", self.modeBox)
        self._row(startGrid, 1, "端口", self.portBox)
        self._row(startGrid, 2, "协作臂地址", self.armEdit)
        self._row(startGrid, 3, "数据目录", self.rootEdit)
        root.addWidget(startCard)

        behaviorCard, behaviorGrid = self._section("行为")
        self.autoStart = SwitchButton(behaviorCard)
        self.autoOpen = SwitchButton(behaviorCard)
        self.edgeApp = SwitchButton(behaviorCard)
        self.tray = SwitchButton(behaviorCard)
        self._row(behaviorGrid, 0, "打开应用时自动启动服务", self.autoStart)
        self._row(behaviorGrid, 1, "服务就绪后自动打开网页控制台（默认关）", self.autoOpen)
        self._row(behaviorGrid, 2, "用 Edge 应用窗口打开", self.edgeApp)
        self._row(behaviorGrid, 3, "关闭窗口时最小化到托盘", self.tray)
        root.addWidget(behaviorCard)

        envCard, envGrid = self._section("环境")
        self.pythonLabel = CaptionLabel(sys.executable, envCard)
        self.pySideLabel = CaptionLabel(self._version("PySide6"), envCard)
        self.qfwLabel = CaptionLabel(self._version("qfluentwidgets"), envCard)
        self._row(envGrid, 0, "Python", self.pythonLabel)
        self._row(envGrid, 1, "Qt 绑定", self.pySideLabel)
        self._row(envGrid, 2, "Fluent 组件", self.qfwLabel)
        root.addWidget(envCard)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        saveBtn = PrimaryPushButton("保存设置", self, FIF.SAVE)
        saveBtn.setFixedWidth(120)
        saveBtn.clicked.connect(self.saveRequested)
        resetBtn = PushButton("恢复默认", self)
        resetBtn.clicked.connect(self.reset)
        quitBtn = PushButton("退出应用", self)
        quitBtn.setIcon(FIF.POWER_BUTTON.icon())
        quitBtn.clicked.connect(self.quitRequested)
        bar.addWidget(saveBtn)
        bar.addWidget(resetBtn)
        bar.addStretch(1)
        bar.addWidget(quitBtn)
        root.addLayout(bar)
        root.addStretch(1)

        self.load_config(cfg)

    @staticmethod
    def _version(module: str) -> str:
        try:
            mod = __import__(module)
            return f"{module} {getattr(mod, '__version__', '已安装')}"
        except Exception:
            return f"{module} 未安装"

    def _section(self, title: str) -> tuple[SimpleCardWidget, QGridLayout]:
        card = SimpleCardWidget(self)
        outer = QVBoxLayout(card)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(8)
        outer.addWidget(StrongBodyLabel(title, card))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 168)
        grid.setColumnStretch(1, 1)
        outer.addLayout(grid)
        return card, grid

    def _row(self, grid: QGridLayout, row: int, label: str, widget: QWidget) -> None:
        grid.addWidget(CaptionLabel(label, self), row, 0)
        if isinstance(widget, SwitchButton):
            widget.setOnText("")
            widget.setOffText("")
            grid.addWidget(widget, row, 1, Qt.AlignmentFlag.AlignLeft)
        else:
            grid.addWidget(widget, row, 1)

    def _open_target(self, target: str) -> None:
        if target.startswith("native:"):
            self.nativeRequested.emit(target.split(":", 1)[1])
        else:
            self.pageRequested.emit(target)

    def load_config(self, cfg: Dict[str, Any]) -> None:
        self.modeBox.setCurrentIndex(MODE_KEYS.index(cfg.get("mode", "auto"))
                                     if cfg.get("mode") in MODE_KEYS else 0)
        self.portBox.setValue(int(cfg.get("port") or 8766))
        self.armEdit.setText(str(cfg.get("arm_ip") or ""))
        self.rootEdit.setText(str(cfg.get("data_root") or runtime.ROOT))
        self.autoStart.setChecked(bool(cfg.get("auto_start", True)))
        self.autoOpen.setChecked(bool(cfg.get("auto_open", False)))
        self.edgeApp.setChecked(bool(cfg.get("edge_app", True)))
        self.tray.setChecked(bool(cfg.get("minimize_to_tray", True)))

    def collect(self) -> Dict[str, Any]:
        return {
            "mode": MODE_KEYS[self.modeBox.currentIndex()],
            "port": int(self.portBox.value()),
            "arm_ip": self.armEdit.text().strip(),
            "data_root": self.rootEdit.text().strip() or str(runtime.ROOT),
            "auto_start": self.autoStart.isChecked(),
            "auto_open": self.autoOpen.isChecked(),
            "edge_app": self.edgeApp.isChecked(),
            "minimize_to_tray": self.tray.isChecked(),
        }

    def reset(self) -> None:
        self.load_config(runtime.DEFAULT_CONFIG)


class MainWindow(FluentWindow):
    def __init__(self, cfg: Dict[str, Any], autostart: bool = True,
                 demo: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        # FluentWindow 在 Win11 上默认开 Mica：窗口底色变全透明，由 DWM 画一层
        # 模糊的桌面壁纸，而各个页面本身也是透明的。桌面颜色一深，整扇窗就灰蒙
        # 蒙一片、深色导航栏发黑、文字对比度掉下来（看着像配色坏了）。关掉它，
        # 让 BackgroundAnimationWidget 自己画不透明底色，浅色主题才是干净的浅灰。
        self.setMicaEffectEnabled(False)
        self.cfg = dict(cfg)
        self.demo = demo
        self._opened_console = False
        self._closing = False
        self.active_port = int(self.cfg.get("port") or 8766)

        self.manager = runtime.ServiceManager(self)
        self.poller: Optional[runtime.StatusPoller] = None

        self.overview = OverviewPage(self.cfg, self)
        self.handPage = HandPage(self.active_port, self)
        self.cameraPage = CameraPage(self.active_port, self)
        # 魔方视觉暂时下线：navigation 里不再出现。代码留着，需要时把下面两行
        # 和 addSubInterface 一起恢复就行（visionpage.py 仍然可 import）。
        self.visionPage = None
        self.armPage = ArmPage(self.active_port, self)
        self.logPage = LogPage(self)
        self.settingsPage = SettingsPage(self.cfg, self)
        self.overview.load_config(self.cfg)

        self.addSubInterface(self.overview, FIF.HOME, "控制台")
        self.addSubInterface(self.handPage, FIF.FINGERPRINT, "手部控制")
        self.addSubInterface(self.cameraPage, FIF.CAMERA, "摄像头")
        self.addSubInterface(self.armPage, FIF.ROBOT, "三维机械臂")
        self.addSubInterface(self.logPage, FIF.DOCUMENT, "日志")
        self.addSubInterface(self.settingsPage, FIF.SETTING, "设置",
                             NavigationItemPosition.BOTTOM)

        self.setWindowTitle("HandLink · 机械手控制台")
        self.setWindowIcon(FIF.ROBOT.icon())
        self.resize(1200, 800)
        self.setMinimumSize(1040, 700)
        self.navigationInterface.setExpandWidth(190)
        self.navigationInterface.setMinimumExpandWidth(900)
        self.navigationInterface.expand(useAni=False)

        self._setup_tray()
        self._wire()
        self.overview.set_idle()

        if autostart and not demo:
            QTimer.singleShot(500, self.start_service)

    # ---------------------------------------------------------------- 装配
    def _wire(self) -> None:
        self.overview.startRequested.connect(self.start_service)
        self.overview.stopRequested.connect(self.stop_service)
        self.overview.consoleRequested.connect(self.open_console)
        self.overview.pageRequested.connect(self.open_page)
        self.overview.nativeRequested.connect(self._open_native)
        self.settingsPage.saveRequested.connect(self.save_settings)
        self.settingsPage.quitRequested.connect(self._quit)
        self.manager.logLine.connect(self._on_log)
        # 相机页/手部页原来各自有一块「接口日志」小窗，现在统一进日志页
        self.cameraPage.logLine.connect(self._on_log)
        self.handPage.logLine.connect(self._on_log)
        self.armPage.logLine.connect(self._on_log)
        self.overview.armPanel.notice.connect(
            lambda text, ok: self._on_log(f"[arm] {'✓' if ok else '✗'} {text}"))
        self.manager.stateChanged.connect(self._on_state)
        self.manager.exited.connect(self._on_exit)

    def _setup_tray(self) -> None:
        self.trayIcon: Optional[QSystemTrayIcon] = None
        self.actToggle: Optional[QAction] = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QSystemTrayIcon(FIF.ROBOT.icon(), self)
        icon.setToolTip("HandLink · 机械手控制台")
        menu = QMenu()
        self.actShow = QAction("显示主窗口", menu)
        self.actConsole = QAction("打开控制台", menu)
        self.actToggle = QAction("启动服务", menu)
        self.actQuit = QAction("退出", menu)
        menu.addAction(self.actShow)
        menu.addAction(self.actConsole)
        menu.addSeparator()
        menu.addAction(self.actToggle)
        menu.addSeparator()
        menu.addAction(self.actQuit)
        icon.setContextMenu(menu)
        self.actShow.triggered.connect(self._show_window)
        self.actConsole.triggered.connect(self.open_console)
        self.actToggle.triggered.connect(self._toggle_service)
        self.actQuit.triggered.connect(self._quit)
        icon.activated.connect(self._on_tray_activated)
        icon.show()
        self.trayIcon = icon

    # ---------------------------------------------------------------- 服务
    def _sync_pages(self, port: int, running: bool) -> None:
        """服务起停时统一通知各功能页——它们各自持有一个 HTTP 客户端。"""
        for page in (self.handPage, self.cameraPage, self.armPage):
            if page is not None:
                page.set_service(port, running)

    def _shutdown_pages(self) -> None:
        self.overview.shutdown()
        for page in (self.handPage, self.cameraPage, self.armPage):
            if page is not None:
                page.shutdown()

    def start_service(self) -> None:
        if self.manager.running:
            return
        opts = self.overview.options()
        self.cfg.update(opts)
        port = int(opts["port"])
        self.active_port = port

        health = runtime.service_health(port)
        if health:
            # 端口上有服务不代表是**这版**服务：桌面壳关掉后子进程会留下来，
            # 第二天再打开就连到了昨天的代码，改过的逻辑一行没跑。这里对一下
            # 构建指纹，旧的就结束掉重开，然后才继续。
            if runtime.is_stale(health):
                # 旧服务的 /health 里没有 pid，只能按端口反查进程
                old_pid = int(health.get("pid") or 0) or runtime.pid_on_port(port)
                self._on_log(
                    f"[shell] 端口 {port} 上的服务是旧代码"
                    f"（build {health.get('build') or '更早的版本'} ≠ "
                    f"{runtime.engine_build()}，PID {old_pid}），先结束它再重新启动。")
                if old_pid:
                    runtime.kill_pid(old_pid)
                if runtime.wait_port_free(port, 6.0):
                    health = None
                    self.manager.external = False
                else:
                    self._on_log(f"[shell] 旧服务没能结束（端口 {port} 仍被占用），"
                                 "只能接管监控——功能可能不是最新的。")
            if health:
                self.manager.external = True
                self._on_log(f"[shell] 端口 {port} 已有 handlink 服务在运行，直接接管监控。")
                self.overview.set_service_state("running", f"端口 {port} 已有外部服务")
                self._ensure_poller(port)
                self._sync_pages(port, True)
                if self.cfg.get("auto_open"):
                    self.open_console()
                return

        if self.cfg.get("mode") != "sim":
            self._on_log("[shell] 正在探测设备…")
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = runtime.plan_launch(self.cfg)
        finally:
            QApplication.restoreOverrideCursor()

        self.overview.show_plan(plan)
        self._on_log(f"[shell] 启动方式：{plan.summary}")
        if plan.can_detail and not plan.can_ok and self.cfg.get("mode") != "sim":
            self._on_log(f"[shell] CAN：{plan.can_detail}")
        if plan.arm_detail and not plan.arm_ok:
            self._on_log(f"[shell] 臂：{plan.arm_detail}")

        try:
            self.manager.start(plan.args, Path(str(self.cfg["data_root"])))
        except Exception as exc:  # noqa: BLE001
            self._on_state("error", f"无法启动 Python：{exc}")
            self._show_error("启动失败", f"无法拉起服务进程：{exc}")
            return
        self._ensure_poller(port)

    def stop_service(self) -> None:
        if self.manager.external:
            InfoBar.warning("外部服务", "这个服务不是桌面壳启动的，请到原窗口停止。",
                            parent=self, duration=4000)
            return
        if not self.manager.running:
            self.overview.set_service_state("stopped", "服务未运行")
            return
        self._on_log("[shell] 正在停止服务…")
        self.manager.stop()
        self._stop_poller()
        self._sync_pages(self.active_port, False)
        self.overview.set_idle()

    def _toggle_service(self) -> None:
        if self.manager.running:
            self.stop_service()
        else:
            self.start_service()

    def _ensure_poller(self, port: int) -> None:
        if self.poller is not None:
            if self.poller.port == port and self.poller.isRunning():
                return
            self.poller.stop()
        self.poller = runtime.StatusPoller(port, self)
        self.poller.updated.connect(self.apply_status)
        self.poller.start()

    def _stop_poller(self) -> None:
        if self.poller is not None:
            self.poller.stop()
            self.poller = None

    # ---------------------------------------------------------------- 状态
    def apply_status(self, data: Dict[str, Any]) -> None:
        health = data.get("health")
        if not health:
            if self.manager.running:
                self.overview.set_service_state("starting", "等待 /health 就绪…")
            else:
                self.overview.set_idle()
            return

        self.overview.set_service_state("running", f"端口 {self.active_port}")
        self.overview.update_cards(health, data.get("hand") or {}, data.get("arm") or {})
        if not self.demo:
            self._sync_pages(self.active_port, True)
        if self.actToggle is not None:
            self.actToggle.setText("停止服务")
        if self.cfg.get("auto_open") and not self._opened_console and not self.demo:
            self._opened_console = True
            self.open_console()

    def _on_state(self, state: str, detail: str) -> None:
        self._on_log(f"[shell] {detail}")
        self.overview.set_service_state(state, detail)
        if state in ("stopped", "error"):
            self._stop_poller()
            self._sync_pages(self.active_port, False)
            if self.actToggle is not None:
                self.actToggle.setText("启动服务")
        if state == "starting" and self.actToggle is not None:
            self.actToggle.setText("停止服务")

    def _on_exit(self, code: int) -> None:
        if self._closing:
            return
        if self.actToggle is not None:
            self.actToggle.setText("启动服务")
        if code != 0:
            self._show_error("服务异常退出",
                             f"退出代码 {code}。到「日志」页看最后几行，常见原因是 CAN 被占用或端口冲突。")

    def _on_log(self, line: str) -> None:
        self.logPage.append(line)
        self.overview.append_log(line)
        try:
            runtime.LOG_DIR.mkdir(parents=True, exist_ok=True)
            from datetime import datetime
            path = runtime.LOG_DIR / f"shell-{datetime.now():%Y%m%d}.log"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%H:%M:%S} {line}\n")
        except Exception:
            pass

    # ---------------------------------------------------------------- 动作
    def save_settings(self) -> None:
        before = dict(self.cfg)
        self.cfg.update(self.settingsPage.collect())
        try:
            runtime.save_config(self.cfg)
        except Exception as exc:  # noqa: BLE001
            self._show_error("保存失败", str(exc))
            return
        self.overview.load_config(self.cfg)
        self._on_log(f"[shell] 设置已保存：{runtime.CONFIG_PATH}")
        tip = ""
        if self.manager.running and (before.get("port") != self.cfg.get("port")):
            tip = "端口修改会在下次启动服务时生效。"
        InfoBar.success("已保存", tip or "新设置已写入 desktop/config.json。",
                        parent=self, duration=2500)

    def open_console(self) -> None:
        self.open_page("/demo")

    def _open_native(self, name: str) -> None:
        page = {"hand": self.handPage, "camera": self.cameraPage,
                "arm": self.armPage}.get(name)
        if page is not None:
            self.switchTo(page)

    def open_page(self, path: str) -> None:
        running = self.manager.running or self.manager.external
        port = self.active_port if running else int(self.cfg.get("port") or 8766)
        url = f"http://127.0.0.1:{port}{path}"
        how = runtime.open_console(url, bool(self.cfg.get("edge_app", True)))
        self._on_log(f"[shell] 已用{how}打开 {url}")

    def _show_error(self, title: str, content: str) -> None:
        InfoBar.error(title, content, parent=self, duration=6000,
                      position=InfoBarPosition.TOP_RIGHT)

    def _show_window(self) -> None:
        self.showNormal()
        self.activateWindow()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._show_window()

    def _quit(self) -> None:
        self._closing = True
        self._stop_poller()
        self._shutdown_pages()
        self.manager.stop()
        if self.trayIcon is not None:
            self.trayIcon.hide()
        QApplication.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        if (not self._closing and self.cfg.get("minimize_to_tray")
                and self.trayIcon is not None):
            self.hide()
            self.trayIcon.showMessage(
                "HandLink 仍在运行", "窗口已最小化到托盘；右键托盘图标可退出。",
                QSystemTrayIcon.MessageIcon.Information, 2500)
            event.ignore()
            return
        self._closing = True
        self._stop_poller()
        self._shutdown_pages()
        self.manager.stop()
        if self.trayIcon is not None:
            self.trayIcon.hide()
        event.accept()
