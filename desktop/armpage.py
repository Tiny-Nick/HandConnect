"""原生三维机械臂页：QOpenGLWidget 画场景，右侧面板管关节与姿态。

原来的实现是 ``QWebEngineView`` 内嵌 ``/arm3d``（three.js）。这一版把三维视图
和日常操作全部搬到原生：STL 由 :mod:`desktop.armscene` 直接渲染，关节角、
使能、归位、姿态、组动作都打 ``handlink serve`` 的接口——和网页同一套后端，
但界面里不再有浏览器进程。

对照关系（网页 → 这里）：

* three.js 场景 / 相机           → :class:`~desktop.armscene.ArmScene`
* 关节滑块 + ``/arm/joints``     → :class:`JointRow`（预览 apply=False，下发 apply=True）
* ``/arm/state`` 100ms 轮询       → 250ms 轮询，拖滑块时不被覆盖
* 使能 / 下使能 / 归位           → ``/arm/enable``、``/arm/home``
* 保存的姿态                     → ``/arm/poses``（存 / 取 / 删）
* 组动作                         → ``/arm/actions`` + ``/arm/action``

没搬过来的（还在网页版）：二维手绘轨迹、相机画面叠加、拖动示教、SSM 面板。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QGridLayout, QHBoxLayout, QLabel, QMessageBox, QStackedWidget,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    BodyLabel, CaptionLabel, ComboBox, InfoBar, InfoBarPosition, LineEdit,
    PrimaryPushButton, PushButton, SegmentedWidget, SimpleCardWidget, Slider,
    SmoothScrollArea, StrongBodyLabel, SwitchButton, TitleLabel, isDarkTheme,
)

from .armcontrol import ArmControlPanel
from .armscene import ArmScene
from .client import ServiceClient, describe_failure

PILL = {
    "ok": "background:#E8F5E9;color:#1B5E20;border:1px solid #C8E6C9;",
    "warn": "background:#FFF4E5;color:#8A4B00;border:1px solid #FFE0B2;",
    "bad": "background:#FDECEA;color:#A4262C;border:1px solid #F8C9C4;",
    "idle": "background:#F3F3F3;color:#5F5E5A;border:1px solid #E5E5E5;",
}

#: 网页版那几个常用位姿，坐标同样来自 ``/arm/model`` 的手册限位
PRESETS = (
    ("零位", (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)),
    ("预备", (0.0, -25.0, -40.0, 0.0, 65.0, 0.0)),
    ("前伸", (0.0, -60.0, -55.0, 0.0, 20.0, 0.0)),
    ("侧伸", (80.0, -35.0, -50.0, 0.0, 60.0, 0.0)),
    ("折叠", (0.0, -60.0, -120.0, 120.0, 80.0, 0.0)),
)

VIEW_LABELS = {"斜视": "iso", "俯视": "top", "前视": "front", "侧视": "side"}


def mono_color() -> str:
    return "#E6ECFF" if isDarkTheme() else "#1E1E1E"


class JointRow(QWidget):
    """一个关节：名字 + 滑块（0.5° 一格）+ 读数。"""

    moved = Signal(int, float)        # 拖动中：index, 角度
    released = Signal(int, float)     # 松手：index, 角度

    def __init__(self, index: int, name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.index = index
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # 原生 QLabel 取的是 QPalette.WindowText，Fluent 浅色主题下这个是白色，
        # 放到白卡上就"看不见"了；BodyLabel 自带主题色，跟着主题走。
        self.tag = BodyLabel(name, self)
        self.tag.setFixedWidth(24)
        self.slider = Slider(self)
        self.slider.setOrientation(Qt.Orientation.Horizontal)   # QSlider 默认是竖直的
        self.slider.setRange(-720, 720)
        self.value = QLabel("0.0°", self)
        self.value.setFixedWidth(54)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.value.setStyleSheet(
            f"font-family:Consolas,'Cascadia Mono',monospace;color:{mono_color()};")

        lay.addWidget(self.tag)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.value)

        self.slider.valueChanged.connect(self._on_value)
        self.slider.sliderReleased.connect(
            lambda: self.released.emit(self.index, self.degrees()))

    # ---------------------------------------------------------------- 数值
    def degrees(self) -> float:
        return self.slider.value() / 2.0

    def _on_value(self, raw: int) -> None:
        angle = raw / 2.0
        self.value.setText(f"{angle:.1f}°")
        self.moved.emit(self.index, angle)

    def set_limits(self, lo: float, hi: float) -> None:
        self.slider.setRange(int(round(lo * 2)), int(round(hi * 2)))

    def set_degrees(self, angle: float) -> None:
        lo, hi = self.slider.minimum(), self.slider.maximum()
        raw = max(lo, min(hi, int(round(float(angle) * 2))))
        if raw == self.slider.value():
            self.value.setText(f"{angle:.1f}°")
            return
        self.slider.blockSignals(True)
        self.slider.setValue(raw)
        self.slider.blockSignals(False)
        self.value.setText(f"{angle:.1f}°")


class ArmPage(QWidget):
    """三维机械臂页。"""

    logLine = Signal(str)          # 指令与结果写进「日志」页，方便事后对照

    def __init__(self, port: int = 8766, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("armPage")
        self.port = int(port)
        self.active = False
        self._model_ready = False
        self._hold_until = 0.0
        self._pending = False          # 滑块预览过、还没下发到真机
        self._joints: List[float] = [0.0] * 6
        self._limits = [(-360.0, 360.0), (-180.0, 180.0), (-160.0, 160.0),
                        (-360.0, 360.0), (-360.0, 360.0), (-360.0, 360.0)]
        self._poses: List[Dict[str, Any]] = []
        self.client = ServiceClient(self.port, self)
        self.client.response.connect(self._on_response)

        self._build_ui()

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._poll)

    # ================================================================ 界面
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(TitleLabel("三维机械臂", self))
        self.badgeSource = self._pill("未连接", "idle")
        self.badgeArm = self._pill("未使能", "idle")
        self.badgePending = self._pill("预览未下发", "warn")
        self.badgePending.hide()
        head.addWidget(self.badgeSource)
        head.addWidget(self.badgeArm)
        head.addWidget(self.badgePending)
        head.addStretch(1)

        self.viewBox = ComboBox(self)
        self.viewBox.addItems(list(VIEW_LABELS.keys()))
        self.viewBox.setFixedWidth(96)
        self.viewBox.currentTextChanged.connect(
            lambda text: self.scene.set_view(VIEW_LABELS.get(text, "iso")))
        head.addWidget(self.viewBox)

        self.btnView = PushButton("复位视角", self)
        self.btnView.clicked.connect(lambda: self.scene.reset_view())
        head.addWidget(self.btnView)

        self.btnRefresh = PushButton("刷新", self)
        self.btnRefresh.setToolTip("重新读取模型、工位和真机当前姿态（会放弃未下发的预览）")
        self.btnRefresh.clicked.connect(self._refresh_all)
        head.addWidget(self.btnRefresh)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)
        root.addLayout(body, 1)

        # ---- 三维视口
        stage = SimpleCardWidget(self)
        sv = QVBoxLayout(stage)
        sv.setContentsMargins(10, 10, 10, 10)
        sv.setSpacing(6)

        self.scene = ArmScene(stage)
        self.scene.failed.connect(self._on_scene_failed)
        self.overlay = QLabel("服务未运行\n\n在「概览」页启动服务后，这里会显示机械臂的三维模型。", stage)
        self.overlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.overlay.setWordWrap(True)
        self.overlay.setStyleSheet("background:transparent;color:#6B7280;font-size:13px;")

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.scene, 0, 0)
        grid.addWidget(self.overlay, 0, 0, Qt.AlignmentFlag.AlignCenter)
        sv.addLayout(grid, 1)

        body.addWidget(stage, 1)

        # ---- 右侧：常驻控制条 + 三页标签
        # 原来五张卡片竖着堆一列，滚动条拉到怀疑人生。现在把「每次都要用」的
        # 使能/速度/归位/停止/拖动 留在顶部常驻，细节分到三个标签页里。
        side = QWidget(self)
        side.setFixedWidth(372)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(10)

        # 状态行放在最上面：下发成功/被拦的消息以前贴在右栏最底部，很容易漏掉
        self.status = CaptionLabel("等待服务…", side)
        self.status.setWordWrap(True)
        sv.addWidget(self.status)

        self.panelClient = ServiceClient(self.port, self)
        self.armPanel = ArmControlPanel(self.panelClient, compact=True, parent=side)
        self.armPanel.notice.connect(self._on_notice)
        sv.addWidget(self.armPanel)

        self.tabs = SegmentedWidget(side)
        self.stack = QStackedWidget(side)
        # 别用 addItem(onClick=...)：那个回调会带一个"选中"布尔值进来，写在
        # lambda 默认参数里的 index 会被它顶掉，结果每次点击都切到第 1 页
        # （看上去就是"点一次之后钉死"）。改用 routeKey 映射。
        self._tab_pages = {}
        for index, (key, text) in enumerate((("joints", "关节"), ("poses", "姿态"),
                                             ("actions", "动作"))):
            self.tabs.addItem(key, text)
            self._tab_pages[key] = index
        self.tabs.currentItemChanged.connect(
            lambda key: self.stack.setCurrentIndex(self._tab_pages.get(key, 0)))
        self.tabs.setCurrentItem("joints")
        sv.addWidget(self.tabs)
        sv.addWidget(self.stack, 1)

        self.stack.addWidget(self._scroll_page(self._build_joint_card))
        self.stack.addWidget(self._scroll_page(self._build_saved_card))
        self.stack.addWidget(self._scroll_page(self._build_action_card))

        body.addWidget(side)

        self._set_enabled_ui(False)

    def _scroll_page(self, builder) -> SmoothScrollArea:
        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.enableTransparentBackground()
        inner = QWidget(scroll)
        inner.setStyleSheet("background:transparent;")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(2, 2, 8, 8)
        lay.setSpacing(10)
        lay.addWidget(builder(inner))
        lay.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def _on_notice(self, text: str, ok: bool) -> None:
        self._say(text, ok)

    def _pill(self, text: str, kind: str) -> QLabel:
        label = QLabel(text, self)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFixedHeight(24)
        label.setStyleSheet(PILL.get(kind, PILL["idle"])
                            + "border-radius:10px;padding:2px 10px;font-size:12px;")
        return label

    def _card(self, title: str, parent: QWidget) -> tuple[SimpleCardWidget, QVBoxLayout]:
        card = SimpleCardWidget(parent)
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(7)
        box.addWidget(StrongBodyLabel(title, card))
        return card, box

    def _build_joint_card(self, parent: QWidget) -> SimpleCardWidget:
        card, box = self._card("关节角（度）", parent)
        self.rows: List[JointRow] = []
        for i in range(6):
            row = JointRow(i, f"J{i + 1}", card)
            row.moved.connect(self._on_joint_moved)
            row.released.connect(self._on_joint_released)
            self.rows.append(row)
            box.addWidget(row)

        preset = QHBoxLayout()
        preset.setSpacing(6)
        for label, joints in PRESETS:
            btn = PushButton(label, card)
            btn.clicked.connect(lambda _=False, q=joints: self._apply_preset(q))
            preset.addWidget(btn)
        box.addLayout(preset)

        send = QHBoxLayout()
        self.btnSend = PrimaryPushButton("下发到真机", card)
        self.btnSend.clicked.connect(self._send_joints)
        self.btnSend.setToolTip("只对已使能的真机生效；仿真里只更新视图")
        send.addWidget(self.btnSend)
        send.addStretch(1)
        box.addLayout(send)
        return card

    def _build_saved_card(self, parent: QWidget) -> SimpleCardWidget:
        card, box = self._card("保存的姿态", parent)
        self.nameEdit = LineEdit(card)
        self.nameEdit.setPlaceholderText("名字（留空自动编号，例如 桌面抓取）")
        box.addWidget(self.nameEdit)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btnSavePose = PushButton("保存当前", card)
        self.btnSavePose.clicked.connect(self._save_pose)
        self.btnReloadPose = PushButton("刷新", card)
        self.btnReloadPose.clicked.connect(lambda: self._get("/arm/poses", "poses"))
        row.addWidget(self.btnSavePose)
        row.addWidget(self.btnReloadPose)
        row.addStretch(1)
        box.addLayout(row)

        self.poseBox = QVBoxLayout()
        self.poseBox.setSpacing(4)
        box.addLayout(self.poseBox)
        self.poseEmpty = CaptionLabel(
            "还没有保存的姿态。\n"
            "用「关节」页的滑块把臂摆到想要的位置，回来起个名字点「保存当前」。", card)
        self.poseEmpty.setWordWrap(True)
        box.addWidget(self.poseEmpty)
        return card

    def _build_action_card(self, parent: QWidget) -> SimpleCardWidget:
        card, box = self._card("组动作", parent)
        self.actionGrid = QGridLayout()
        self.actionGrid.setHorizontalSpacing(6)
        self.actionGrid.setVerticalSpacing(6)
        box.addLayout(self.actionGrid)
        self.actionEmpty = CaptionLabel("服务启动后加载 /arm/actions。", card)
        box.addWidget(self.actionEmpty)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(CaptionLabel("下发到真机", card))
        self.actionApply = SwitchButton(card)
        self.actionApply.setOnText("开")
        self.actionApply.setOffText("关")
        row.addWidget(self.actionApply)
        row.addStretch(1)
        box.addLayout(row)
        hint = CaptionLabel(
            "关：只在三维视图里播放，不发指令。\n"
            "开：按安全速度逐段驱动真机，点动作前会再确认一次。", card)
        hint.setWordWrap(True)
        box.addWidget(hint)
        return card

    # ================================================================ 服务
    def set_service(self, port: int, running: bool) -> None:
        port = int(port)
        changed = port != self.port
        if changed:
            self.port = port
            self.client.set_port(port)
            if hasattr(self, "panelClient"):
                self.panelClient.set_port(port)
            self._model_ready = False
            self._poses = []
        if running == self.active and not changed:
            return
        self.active = bool(running)
        self.overlay.setVisible(not running)
        self._set_enabled_ui(bool(running))
        if running:
            self.reload()
            self.timer.start()
        else:
            self.timer.stop()
            self._say("服务已停止。")
            self._pill_set(self.badgeSource, "未连接", "idle")
            self._pill_set(self.badgeArm, "未使能", "idle")

    def shutdown(self) -> None:
        self.timer.stop()
        if hasattr(self, "armPanel"):
            self.armPanel.shutdown()
        self.panelClient.shutdown()
        self.client.shutdown()

    def _refresh_all(self) -> None:
        self._set_pending(False)
        self._hold_until = 0.0
        self.reload()

    def reload(self) -> None:
        if not self.active:
            return
        self._say("读取模型与姿态…")
        self._get("/arm/model", "model")
        self._get("/arm/cell", "cell")
        self._get("/arm/poses", "poses")
        self._get("/arm/actions", "actions")

    def _poll(self) -> None:
        if self.active:
            self.client.get("/arm/state", "state", timeout=1.2, skip_if_busy=True)

    # ================================================================ 请求
    def _get(self, path: str, tag: str) -> None:
        if self.active:
            self.client.get(path, tag, timeout=4.0)

    def _post(self, path: str, body: Dict[str, Any], tag: str,
              timeout: float = 12.0) -> None:
        if not self.active:
            self._say("服务没在运行。", ok=False)
            return
        # 会真动臂的几条命令不排队：连点「下发/归位」时，后一条只是把同一条
        # 指令再发一遍，除了多出几条红色提示没有任何好处。
        once = tag in ("move", "home", "action", "enable")
        if once and self.client.busy(tag):
            self.logLine.emit(f"[arm] 忽略重复请求 {path}（上一条还没回）")
            return
        brief = ", ".join(f"{k}={v}" for k, v in body.items()
                          if k in ("joints", "apply", "on", "name"))
        self.logLine.emit(f"[arm] → {path} {brief}"[:220])
        self.client.post(path, body, tag, timeout=timeout, skip_if_busy=once)

    def _log_reply(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        if tag not in ("move", "home", "preview", "enable", "action", "pose_save",
                       "pose_del"):
            return
        if ok:
            extra = ""
            if payload.get("moved") is not None:
                extra = " 真机已动" if payload.get("moved") else " 真机未动"
            if payload.get("stages_done"):
                extra += f"（{payload['stages_done']} 段）"
            self.logLine.emit(f"[arm] ← {tag} 成功{extra}")
        else:
            self.logLine.emit(
                f"[arm] ← {tag} 失败：{describe_failure(payload, status)}")

    def _on_response(self, tag: str, ok: bool, status: int, payload: dict) -> None:
        self._log_reply(tag, ok, status, payload)
        if tag == "state":
            if ok:
                self._apply_state(payload)
            return
        if tag == "model":
            if ok:
                self._apply_model(payload)
            else:
                self._say(f"取模型失败：{describe_failure(payload, status)}", ok=False)
            return
        if tag == "cell":
            if ok:
                cell = payload.get("cell")
                if isinstance(cell, dict):
                    self.scene.set_cell(cell)
            return
        if tag == "poses":
            if ok:
                self._apply_poses(payload)
            return
        if tag == "actions":
            if ok:
                self._apply_actions(payload)
            return
        if tag == "preview":
            if not ok:
                self._say(f"预览失败：{describe_failure(payload, status)}", ok=False)
            else:
                self._say(str(payload.get("message") or "预览已更新。"))
            return
        if tag == "move":
            if ok:
                self._set_pending(False)
                self._hold_until = 0.0
                moved = payload.get("moved")
                self._say("已下发到真机。" if moved else
                          f"预览已记录，真机没动：{payload.get('reason') or '未使能'}")
            else:
                self._say(f"下发被拦下：{describe_failure(payload, status)}", ok=False)
            return
        if tag == "enable":
            self._say("已发送使能指令。" if ok else
                      f"使能失败：{describe_failure(payload, status)}", ok=ok)
            self._poll()
            return
        if tag == "home":
            if ok:
                self._set_pending(False)
                self._hold_until = 0.0
            self._say("已发送归位。" if ok else
                      f"归位失败：{describe_failure(payload, status)}", ok=ok)
            self._poll()
            return
        if tag == "pose_save":
            if ok:
                self._say("姿态已保存。")
                self._get("/arm/poses", "poses")
            else:
                self._say(f"保存失败：{describe_failure(payload, status)}", ok=False)
            return
        if tag == "pose_del":
            self._say("已删除。" if ok else
                      f"删除失败：{describe_failure(payload, status)}", ok=ok)
            self._get("/arm/poses", "poses")
            return
        if tag == "action":
            if ok:
                moved = bool(payload.get("moved"))
                self._say("已在真机上执行完。" if moved else "已在视图里播放。")
            else:
                self._say(f"组动作失败：{describe_failure(payload, status)}", ok=False)
            return

    # ================================================================ 数据
    def _apply_model(self, payload: dict) -> None:
        if not payload.get("joint_origins"):
            self._say("模型数据不完整。", ok=False)
            return
        self.scene.set_model(payload)
        limits = payload.get("limits") or []
        if len(limits) == 6:
            self._limits = [(float(a), float(b)) for a, b in limits]
            for row, (lo, hi) in zip(self.rows, self._limits):
                row.set_limits(lo, hi)
        self._model_ready = True
        self._say("模型已就绪。")

    def _apply_state(self, payload: dict) -> None:
        joints = [float(v) for v in (payload.get("joints") or [])][:6]
        # 预览未下发时不要用真机回来的角度把用户刚拖好的姿态顶掉——这正是
        # 「拖完自己又变回去」的原因。等下发成功或点「刷新」才恢复跟随。
        if len(joints) == 6 and not self._pending and time.monotonic() >= self._hold_until:
            self._joints = joints
            self.scene.set_joints(joints)
            for row, q in zip(self.rows, joints):
                row.set_degrees(q)

        hand = payload.get("hand") or {}
        curl = hand.get("curl") or []
        if curl:
            self.scene.set_hand(curl)

        online = bool(payload.get("online"))
        enabled = bool(payload.get("enabled"))
        self.scene.set_status(online, enabled)
        self._pill_set(self.badgeSource, "跟随真机" if online else "仿真",
                       "ok" if online else "warn")
        self._pill_set(self.badgeArm, "已使能" if enabled else "未使能",
                       "ok" if enabled else "idle")

        self.armPanel.apply_state(payload)
        self.btnSend.setEnabled(True)

    def _apply_poses(self, payload: dict) -> None:
        poses = payload.get("poses")
        if not isinstance(poses, list):
            return
        self._poses = poses
        while self.poseBox.count():
            item = self.poseBox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.poseEmpty.setVisible(not poses)
        for rec in poses:
            self.poseBox.addWidget(self._pose_row(rec))

    def _pose_row(self, rec: Dict[str, Any]) -> QWidget:
        name = str(rec.get("name") or "?")
        row = QWidget(self)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        btn = PushButton(name, row)
        btn.clicked.connect(lambda _=False, r=rec: self._use_pose(r))
        dele = PushButton("×", row)
        dele.setFixedWidth(30)
        dele.clicked.connect(lambda _=False, n=name: self._post(
            "/arm/poses/delete", {"name": n}, "pose_del"))
        lay.addWidget(btn, 1)
        lay.addWidget(dele)
        return row

    def _apply_actions(self, payload: dict) -> None:
        actions = payload.get("actions") or []
        while self.actionGrid.count():
            item = self.actionGrid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.actionEmpty.setVisible(not actions)
        for i, act in enumerate(actions):
            if not isinstance(act, dict):
                continue
            name = str(act.get("name") or "")
            label = str(act.get("label") or name)
            btn = PushButton(label, self)
            btn.setToolTip(str(act.get("description") or ""))
            btn.clicked.connect(lambda _=False, n=name, t=label: self._run_action(n, t))
            self.actionGrid.addWidget(btn, i // 3, i % 3)

    def _run_action(self, name: str, label: str) -> None:
        apply = self.actionApply.isChecked()
        if apply:
            box = QMessageBox(self.window())
            box.setWindowTitle("确认执行组动作")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(f"将在真机上执行「{label}」。")
            box.setInformativeText(
                "会按安全速度逐段运动，任一段没通过安全闸门就停在原地。\n"
                "请确认工作空间里没有人，手不要放在桌面上。")
            box.setStandardButtons(QMessageBox.StandardButton.Ok
                                   | QMessageBox.StandardButton.Cancel)
            box.button(QMessageBox.StandardButton.Ok).setText("执行")
            box.button(QMessageBox.StandardButton.Cancel).setText("取消")
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() != QMessageBox.StandardButton.Ok:
                return
        self._post("/arm/action", {"name": name, "apply": apply}, "action", timeout=60.0)
        self._say(f"正在执行「{label}」…" if apply else f"正在视图里播放「{label}」…")

    # ================================================================ 交互
    def _set_pending(self, on: bool) -> None:
        self._pending = bool(on)
        self.badgePending.setVisible(self._pending)

    def _on_joint_moved(self, index: int, angle: float) -> None:
        # 手上还在拖：先本地摆模型，轮询回来的角度晚 0.5 秒再接管
        self._hold_until = time.monotonic() + 0.5
        self._set_pending(True)
        self._joints[index] = angle
        self.scene.set_joints(self._joints)

    def _on_joint_released(self, index: int, angle: float) -> None:
        self._hold_until = time.monotonic() + 1.2
        self._set_pending(True)
        self._joints[index] = angle
        self.scene.set_joints(self._joints)
        self._post("/arm/joints", {"joints": list(self._joints), "apply": False},
                   "preview", timeout=8.0)

    def _apply_preset(self, joints: Sequence[float]) -> None:
        self._set_pending(True)
        self._joints = [float(v) for v in joints]
        for row, q in zip(self.rows, self._joints):
            row.set_degrees(q)
        self.scene.set_joints(self._joints)
        self._post("/arm/joints", {"joints": list(self._joints), "apply": False},
                   "preview", timeout=8.0)

    def _send_joints(self) -> None:
        self._post("/arm/joints", {"joints": list(self._joints), "apply": True},
                   "move", timeout=40.0)
        self._say("下发中…")

    def _use_pose(self, rec: Dict[str, Any]) -> None:
        joints = rec.get("joints") or []
        if len(joints) != 6:
            return
        self._apply_preset([float(v) for v in joints])
        self._say(f"已回填「{rec.get('name')}」，确认后点「下发到真机」。")

    def _save_pose(self) -> None:
        name = self.nameEdit.text().strip()
        self._post("/arm/poses", {"name": name, "joints": list(self._joints)},
                   "pose_save")

    # ================================================================ 杂项
    def _pill_set(self, label: QLabel, text: str, kind: str) -> None:
        label.setText(text)
        label.setStyleSheet(PILL.get(kind, PILL["idle"])
                            + "border-radius:10px;padding:2px 10px;font-size:12px;")

    def _say(self, text: str, ok: bool = True) -> None:
        self.status.setText(text if ok else f"⚠ {text}")
        # CaptionLabel 默认色在浅色主题下几乎是白的，白底上等于隐形
        if ok:
            self.status.setStyleSheet("color:#9AA4B2;" if isDarkTheme()
                                      else "color:#4B5563;")
        else:
            self.status.setStyleSheet("color:#FF99A4;" if isDarkTheme()
                                      else "color:#A4262C;")
        if not ok:
            # 同一句话 6 秒内只弹一次：真机上一个失败往往被连点/连发好几遍，
            # 之前会叠出四五条一模一样的红条，把面板整个盖住。
            now = time.time()
            last_text, last_at = getattr(self, "_fail_toast", ("", 0.0))
            if text == last_text and now - last_at < 6.0:
                return
            self._fail_toast = (text, now)
            InfoBar.error("操作没成功", text, duration=8000, isClosable=True,
                          position=InfoBarPosition.TOP_RIGHT, parent=self.window())

    def _set_enabled_ui(self, on: bool) -> None:
        for w in (self.btnSend, self.btnSavePose, self.btnReloadPose, self.btnRefresh,
                  self.actionApply):
            w.setEnabled(on)
        for row in getattr(self, "rows", []):
            row.slider.setEnabled(on)
        self.viewBox.setEnabled(on)
        if hasattr(self, "armPanel"):
            self.armPanel.set_service(self.port, on)

    def _on_scene_failed(self, message: str) -> None:
        self.overlay.setText("三维视图初始化失败\n\n" + message)
        self.overlay.show()
        self._say(f"三维视图失败：{message}", ok=False)
