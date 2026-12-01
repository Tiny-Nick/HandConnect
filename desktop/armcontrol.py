"""协作臂的常用控制面板：使能、速度、拖动示教、归位、停止、清报警。

概览页和三维机械臂页共用同一份实现——这两处的按钮如果各写一套，迟早会出现
「网页能清报警、客户端不能」这种不一致。所有动作都走 HTTP，不直接碰硬件。

安全约定（真机上踩过坑，别改回去）：

* **自动动作前先压速度**：控制器里的 SpeedFactor 跨会话保留，原厂软件调过 100%
  我们看不到；归位这种大跨度 MovJ 全速跑一次就会触发报错。服务端还会再压一次
  （``MOTION_SPEED_CAP``），这里只是把滑条限制在同一个范围内。
* **归位 / 拖动示教必须二次确认**：一个是自己会动，一个是人要去碰。
* **停止按钮不做确认**：它的价值就在于一点就停。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QMessageBox, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, FluentIcon as FIF,
    PrimaryPushButton, PushButton, SimpleCardWidget, Slider, StrongBodyLabel,
    SwitchButton,
)

from .client import ServiceClient, describe_failure

SPEED_MIN = 1
SPEED_MAX = 30          # 和服务端 arm.MOTION_SPEED_CAP 保持一致

PILL = {
    "ok": "background:#E8F5E9;color:#1B5E20;",
    "warn": "background:#FFF4E5;color:#8A4B00;",
    "bad": "background:#FDECEA;color:#A4262C;",
    "idle": "background:#F3F3F3;color:#5F5E5A;",
}


class ArmControlPanel(SimpleCardWidget):
    """一块紧凑的臂控制面板。状态由外部 ``apply_state()`` 推进来。"""

    notice = Signal(str, bool)          # 文案, 是否成功
    stateChanged = Signal(dict)         # 每次动作后的 /arm/state

    def __init__(self, client: ServiceClient, compact: bool = False,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.client = client
        self.compact = compact
        self.active = False
        self._error = 0
        self._error_text = ""
        self._enabled = False
        self._online = False
        self._dragging = False
        self._busy = False
        self._speed_dirty = False
        self._mode_name = "—"

        self._build()

        # 滑条停下来再发，别拖一下就刷十条指令
        self._speed_timer = QTimer(self)
        self._speed_timer.setSingleShot(True)
        self._speed_timer.setInterval(320)
        self._speed_timer.timeout.connect(self._push_speed)

        # 停止按钮按下去会先置灰，等响应回来再恢复。万一响应根本没回来
        # （服务忙/超时），兜底把它解回来——急停按钮不能自己锁死自己。
        self._stop_guard = QTimer(self)
        self._stop_guard.setSingleShot(True)
        self._stop_guard.setInterval(16000)
        self._stop_guard.timeout.connect(lambda: self.btnStop.setEnabled(self._online))

        self.client.response.connect(self._on_response)

    # ------------------------------------------------------------ 界面
    def _pill(self, text: str = "—", kind: str = "idle") -> BodyLabel:
        label = BodyLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFixedHeight(22)
        label.setStyleSheet(PILL[kind] + "border-radius:9px;padding:0 9px;font-size:12px;")
        return label

    def _build(self) -> None:
        box = QVBoxLayout(self)
        # 三维页右栏只有 372 px，留白收紧一点，四个按钮才不挤
        box.setContentsMargins(*(14, 10, 14, 10) if self.compact else (16, 13, 16, 13))
        box.setSpacing(7 if self.compact else 9)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(StrongBodyLabel("协作臂", self))
        self.modePill = self._pill("未连接")
        self.statePill = self._pill("—")
        head.addWidget(self.modePill)
        head.addWidget(self.statePill)
        head.addStretch(1)
        self.alarmPill = self._pill("无报警", "ok")
        head.addWidget(self.alarmPill)
        box.addLayout(head)

        self.alarmRow = QWidget(self)
        ar = QHBoxLayout(self.alarmRow)
        ar.setContentsMargins(0, 0, 0, 0)
        ar.setSpacing(8)
        self.alarmText = CaptionLabel("", self.alarmRow)
        self.alarmText.setWordWrap(True)
        self.alarmText.setStyleSheet("color:#A4262C;")
        self.btnClear = PushButton("清除报警", self.alarmRow)
        self.btnClear.setIcon(FIF.SYNC.icon())
        self.btnClear.clicked.connect(self.clear_alarm)
        ar.addWidget(self.alarmText, 1)
        ar.addWidget(self.btnClear)
        self.alarmRow.hide()
        box.addWidget(self.alarmRow)

        # 离线时把原因写出来，别让人对着四个灰按钮猜
        self.offlineHint = CaptionLabel(
            "仿真 / 离线：没有连上协作臂，使能、归位这些按钮暂时不可用。", self)
        self.offlineHint.setWordWrap(True)
        box.addWidget(self.offlineHint)

        # ---- 速度
        speed = QHBoxLayout()
        speed.setSpacing(8)
        speed.addWidget(CaptionLabel("速度倍率", self))
        self.speedSlider = Slider(Qt.Orientation.Horizontal, self)
        self.speedSlider.setRange(SPEED_MIN, SPEED_MAX)
        self.speedSlider.setValue(20)
        self.speedSlider.valueChanged.connect(self._on_speed_changed)
        self.speedValue = BodyLabel("20%", self)
        self.speedValue.setFixedWidth(46)
        speed.addWidget(self.speedSlider, 1)
        speed.addWidget(self.speedValue)
        box.addLayout(speed)

        # ---- 按钮
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btnEnable = PrimaryPushButton("使能", self)
        self.btnEnable.setIcon(FIF.PLAY.icon())
        self.btnDisable = PushButton("下使能", self)
        self.btnHome = PushButton("归位", self)
        self.btnHome.setIcon(FIF.HOME.icon())
        self.btnStop = PushButton("停止", self)
        self.btnStop.setStyleSheet(
            "PushButton{background:#C42B1C;color:#fff;border:1px solid #B02718;}"
            "PushButton:hover{background:#D13428;}"
            "PushButton:pressed{background:#A82015;}"
            "PushButton:disabled{background:#E5B3AE;color:#fff;border-color:#E5B3AE;}")
        self.btnEnable.clicked.connect(lambda: self._enable(True))
        self.btnDisable.clicked.connect(lambda: self._enable(False))
        self.btnHome.clicked.connect(self.home)
        self.btnStop.clicked.connect(self.emergency_stop)
        for btn in (self.btnEnable, self.btnDisable, self.btnHome, self.btnStop):
            row.addWidget(btn)
        box.addLayout(row)

        # ---- 拖动示教
        drag = QHBoxLayout()
        drag.setSpacing(8)
        drag.addWidget(CaptionLabel("拖动示教", self))
        self.dragSwitch = SwitchButton(self)
        self.dragSwitch.setOnText("开")
        self.dragSwitch.setOffText("关")
        self.dragSwitch.checkedChanged.connect(self._on_drag_toggled)
        drag.addWidget(self.dragSwitch)
        self.dragHint = CaptionLabel(
            "电机变柔顺后可以用手掰；退出时保持当前姿态。", self)
        self.dragHint.setWordWrap(True)
        drag.addWidget(self.dragHint, 1)
        box.addLayout(drag)
        box.addStretch(1)          # 卡片被拉高时内容贴顶，别把按钮均匀散开

        self.setEnabled(False)

    # ------------------------------------------------------------ 外部
    def set_service(self, port: int, active: bool) -> None:
        self.client.set_port(port)
        if active == self.active:
            return
        self.active = bool(active)
        self.setEnabled(self.active)
        if not active:
            self._online = self._enabled = False
            self._error = 0
            self._dragging = False
            self._render()

    def apply_state(self, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        self._online = bool(payload.get("online"))
        self._enabled = bool(payload.get("enabled"))
        # /arm/state 里 error 是人话字符串、error_id 是数字，两个都可能缺
        raw_err = payload.get("error_id")
        if raw_err in (None, ""):
            raw_err = payload.get("error")
        try:
            self._error = int(raw_err or 0)
        except (TypeError, ValueError):
            self._error = 0
        self._error_text = str(payload.get("error") or "")
        mode = int(payload.get("mode") or 0)
        self._dragging = mode == 6
        self._mode_name = str(payload.get("mode_name") or "—")
        speed = payload.get("speed_scaling")
        if speed and not self._speed_dirty:
            self._set_slider(float(speed))
        self._render()

    def _render(self) -> None:
        if not self._online:
            self.modePill.setText("离线")
            self.modePill.setStyleSheet(PILL["idle"] + "border-radius:9px;padding:0 9px;font-size:12px;")
            self.statePill.setText("—")
            self.statePill.setStyleSheet(PILL["idle"] + "border-radius:9px;padding:0 9px;font-size:12px;")
        else:
            self.modePill.setText(self._mode_name)
            self.modePill.setStyleSheet(PILL["warn" if self._error else "ok"]
                                        + "border-radius:9px;padding:0 9px;font-size:12px;")
            self.statePill.setText("已使能" if self._enabled else "未使能")
            self.statePill.setStyleSheet(
                PILL["ok" if self._enabled else "idle"]
                + "border-radius:9px;padding:0 9px;font-size:12px;")

        if self._error:
            self.alarmPill.setText(f"报警 {self._error}")
            self.alarmPill.setStyleSheet(PILL["bad"] + "border-radius:9px;padding:0 9px;font-size:12px;")
            self.alarmText.setText(
                f"{self._error_text or f'控制器报错 {self._error}'}。"
                "先排除碰撞 / 急停 / 安全门等人为原因，再点「清除报警」。")
            self.alarmRow.show()
        else:
            self.alarmPill.setText("无报警")
            self.alarmPill.setStyleSheet(PILL["ok"] + "border-radius:9px;padding:0 9px;font-size:12px;")
            self.alarmRow.hide()

        self.btnEnable.setEnabled(self._online and not self._enabled and not self._busy)
        self.btnDisable.setEnabled(self._online and self._enabled and not self._busy)
        self.btnHome.setEnabled(self._online and self._enabled and not self._error
                                and not self._busy)
        # 停止永远可用：它就是为了在「归位跑到一半」这种时候能按下去
        self.btnStop.setEnabled(self._online)
        self.offlineHint.setVisible(not self._online)

        if self.dragSwitch.isChecked() != self._dragging:
            self.dragSwitch.blockSignals(True)
            self.dragSwitch.setChecked(self._dragging)
            self.dragSwitch.blockSignals(False)

    # ------------------------------------------------------------ 动作
    def _post(self, path: str, body: Dict[str, Any], tag: str,
              timeout: float = 12.0) -> None:
        if not self.active:
            self.notice.emit("服务没在运行。", False)
            return
        self._busy = True
        self._render()
        self.client.post(path, body, tag, timeout=timeout)

    def _enable(self, on: bool) -> None:
        self._post("/arm/enable", {"on": on, "speed": self.speedSlider.value()}, "enable")

    def _on_speed_changed(self, value: int) -> None:
        self.speedValue.setText(f"{value}%")
        self._speed_dirty = True
        self._speed_timer.start()

    def _push_speed(self) -> None:
        self._speed_dirty = False
        if not self.active or not self._online:
            return
        self.client.post("/arm/speed", {"speed": self.speedSlider.value()}, "speed")

    def _set_slider(self, value: float) -> None:
        v = int(max(SPEED_MIN, min(SPEED_MAX, round(value))))
        self.speedSlider.blockSignals(True)
        self.speedSlider.setValue(v)
        self.speedSlider.blockSignals(False)
        self.speedValue.setText(f"{v}%")

    def emergency_stop(self) -> None:
        # 不走 _post：那会把 _busy 置真，等于把"停止"自己锁住。归位/组动作还在
        # 路上时也要能按下，所以先解除忙状态，再单独发一条 Stop()。
        self._busy = False
        self._render()
        if not self.active:
            self.notice.emit("服务没在运行。", False)
            return
        # 服务端要开一次 29999（运动线程每段都会 close，但有几毫秒窗口），
        # 所以超时给宽一点；成败由响应统一回报，别先报"已发送"。
        self.btnStop.setEnabled(False)
        self._stop_guard.start()
        self.client.post("/arm/stop", {}, "stop", timeout=15.0)

    def clear_alarm(self) -> None:
        self._post("/arm/clear", {}, "clear", timeout=14.0)

    def home(self) -> None:
        box = QMessageBox(self.window())
        box.setWindowTitle("确认归位")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("机械臂将抬起到高位归位姿态。")
        box.setInformativeText(
            f"当前速度倍率 {self.speedSlider.value()}%。\n"
            "下发前会先按安全上限重设速度因子，然后按算好的避障路径分段移动。\n"
            "请确认工作空间里没有人，手不要放在桌面上。")
        box.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
        box.button(QMessageBox.StandardButton.Ok).setText("开始归位")
        box.button(QMessageBox.StandardButton.Cancel).setText("取消")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Ok:
            return
        self._post("/arm/home", {"apply": True}, "home", timeout=90.0)

    def _on_drag_toggled(self, checked: bool) -> None:
        if checked == self._dragging:
            return
        if checked:
            box = QMessageBox(self.window())
            box.setWindowTitle("进入拖动示教")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText("进入后电机会变柔顺，机械臂会因自重下沉。")
            box.setInformativeText("请先用手扶住机械臂，再点「进入」。")
            box.setStandardButtons(QMessageBox.StandardButton.Ok
                                   | QMessageBox.StandardButton.Cancel)
            box.button(QMessageBox.StandardButton.Ok).setText("进入")
            box.button(QMessageBox.StandardButton.Cancel).setText("取消")
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() != QMessageBox.StandardButton.Ok:
                self.dragSwitch.blockSignals(True)
                self.dragSwitch.setChecked(False)
                self.dragSwitch.blockSignals(False)
                return
        self._post("/arm/drag", {"on": checked}, "drag")

    # ------------------------------------------------------------ 回复
    def _on_response(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        if tag not in ("enable", "home", "stop", "clear", "drag", "speed"):
            return
        if tag != "speed":
            self._busy = False
            self._render()
        if tag == "speed":
            if not ok:
                self.notice.emit(f"速度设置失败：{describe_failure(payload, status)}", False)
            return
        if tag == "stop":
            self._stop_guard.stop()
            self.btnStop.setEnabled(self._online)
            self.notice.emit("已停止。" if ok else
                             f"停止失败：{describe_failure(payload, status)}", ok)
            self._refresh()
            return
        if tag == "clear":
            if ok:
                msg = payload.get("note") or "报警已清除。"
                self.notice.emit(str(msg), True)
            else:
                hint = payload.get("hint") or describe_failure(payload, status)
                self.notice.emit(str(hint), False)
            self._refresh()
            return
        if tag == "home":
            if ok:
                self.notice.emit("归位完成。", True)
            else:
                self.notice.emit(f"归位没做完：{describe_failure(payload, status)}", False)
            self._refresh()
            return
        if tag == "drag":
            if ok:
                self.notice.emit("已进入拖动示教，可以用手掰了。" if payload.get("on")
                                 else "已退出拖动示教，保持当前姿态。", True)
            else:
                self.notice.emit(f"切换失败：{describe_failure(payload, status)}", False)
            self._refresh()
            return
        if tag == "enable":
            if ok:
                self.notice.emit(str(payload.get("note") or "已使能。"), True)
            else:
                self.notice.emit(f"使能失败：{describe_failure(payload, status)}", False)
            self._refresh()

    def _refresh(self) -> None:
        if self.active:
            self.client.get("/arm/state", "panel_state", timeout=2.0, skip_if_busy=True)

    def shutdown(self) -> None:
        self._speed_timer.stop()
