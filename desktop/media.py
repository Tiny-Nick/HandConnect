"""图片与视频流：MJPEG 解帧、PNG 轮询、单文件下载。

相机页和视觉页要“不开浏览器也能看到画面”，这里用 Qt 自己的网络栈直连
``handlink serve``：

* :class:`MjpegStream` 解 ``multipart/x-mixed-replace``，每帧发一个 QImage
* :class:`ImagePoller` 定时取一张 PNG/JPEG（视觉页的标注图）
* :class:`BytesFetcher` 取一份字节，给“截图另存为”用
* :class:`ImageStage` 是一个等比显示、可点选原图坐标的画布

用 Qt 而不是 requests 的原因：网络请求跑在 Qt 事件循环里，回调天然在 GUI
线程，不用另起线程池，也不用担心跨线程碰 QImage。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QSizePolicy, QWidget


def _no_cache(url: str) -> QNetworkRequest:
    req = QNetworkRequest(QUrl(url))
    req.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                     QNetworkRequest.CacheLoadControl.AlwaysNetwork)
    req.setRawHeader(b"User-Agent", b"handlink-desktop")
    return req


class MjpegStream(QObject):
    """持续读取 ``/camera.mjpg``，把每帧 JPEG 解成 QImage。

    服务端每帧都带 ``Content-Length``，所以按长度切帧，不靠猜边界。
    """

    frame = Signal(QImage)
    failed = Signal(str)

    MAX_BUFFER = 8 * 1024 * 1024

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._reply = None
        self._buf = bytearray()
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def start(self, url: str) -> None:
        self.stop()
        self._buf.clear()
        self._reply = self._nam.get(_no_cache(url))
        self._reply.readyRead.connect(self._on_ready)
        self._reply.errorOccurred.connect(self._on_error)
        self._reply.finished.connect(self._on_finished)
        self._active = True

    def stop(self) -> None:
        self._active = False
        reply, self._reply = self._reply, None
        self._buf.clear()
        if reply is None:
            return
        for sig in (reply.readyRead, reply.errorOccurred, reply.finished):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        reply.abort()
        reply.deleteLater()

    # ------------------------------------------------------------ 网络回调
    def _on_ready(self) -> None:
        reply = self._reply
        if reply is None or not self._active:
            return
        try:
            chunk = bytes(reply.readAll())
        except RuntimeError:
            return
        if chunk:
            self._buf += chunk
        if len(self._buf) > self.MAX_BUFFER:
            # 流不对劲时别把内存吃光，留最后一兆继续找帧头
            del self._buf[:-1024 * 1024]

        while True:
            pos = self._buf.find(b"Content-Length:")
            if pos < 0:
                return
            end = self._buf.find(b"\r\n\r\n", pos)
            if end < 0:
                return
            head = bytes(self._buf[pos:end])
            try:
                length = int(head.split(b":", 1)[1].split(b"\r\n")[0].strip())
            except (IndexError, ValueError):
                del self._buf[:end + 4]
                continue
            start = end + 4
            if len(self._buf) < start + length:
                return
            jpg = bytes(self._buf[start:start + length])
            del self._buf[:start + length]
            img = QImage.fromData(jpg, "JPG")
            if not img.isNull():
                self.frame.emit(img)

    def _on_error(self, _err) -> None:
        reply = self._reply
        if reply is None or not self._active:
            return
        err = reply.error()
        if err == QNetworkReply.NetworkError.OperationCanceledError:
            return
        self._active = False
        self.failed.emit(reply.errorString() or "画面断了")

    def _on_finished(self) -> None:
        if not self._active:
            return
        self._active = False
        reply = self._reply
        self._reply = None
        if reply is not None:
            reply.deleteLater()


class ImagePoller(QObject):
    """定时取一张图（视觉页的 ``/vision/snapshot.png``）。

    上一张还没回来就跳过这一拍，避免服务端被堆请求压住。
    """

    frame = Signal(QImage)
    failed = Signal(str)

    def __init__(self, interval_ms: int = 320, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._timer = QTimer(self)
        self._timer.setInterval(max(80, int(interval_ms)))
        self._timer.timeout.connect(self._tick)
        self._reply = None
        self._url = ""
        self._fails = 0

    @property
    def active(self) -> bool:
        return self._timer.isActive()

    def start(self, url: str) -> None:
        self._url = url
        self._fails = 0
        self._timer.start()
        self._tick()

    def stop(self) -> None:
        self._timer.stop()
        reply, self._reply = self._reply, None
        if reply is not None:
            try:
                reply.finished.disconnect()
            except (RuntimeError, TypeError):
                pass
            reply.abort()
            reply.deleteLater()

    def _tick(self) -> None:
        if self._reply is not None or not self._url:
            return
        self._reply = self._nam.get(_no_cache(self._url))
        self._reply.finished.connect(self._on_finished)

    def _on_finished(self) -> None:
        reply, self._reply = self._reply, None
        if reply is None:
            return
        try:
            # PySide6 的 enum 不是 IntEnum：bool(NoError) 是 True，必须显式比较
            err = reply.error()
            if err != QNetworkReply.NetworkError.NoError:
                self._fails += 1
                if self._fails in (1, 10, 50):
                    self.failed.emit(reply.errorString() or "取图失败")
                return
            img = QImage.fromData(bytes(reply.readAll()))
        finally:
            reply.deleteLater()
        if img.isNull():
            self._fails += 1
        else:
            self._fails = 0
            self.frame.emit(img)


class BytesFetcher(QObject):
    """取一份字节：截图另存、导出标注图。"""

    done = Signal(object, str)          # bytes | None, error

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._reply = None

    def fetch(self, url: str) -> None:
        if self._reply is not None:
            return
        self._reply = self._nam.get(_no_cache(url))
        self._reply.finished.connect(self._on_finished)

    def _on_finished(self) -> None:
        reply, self._reply = self._reply, None
        if reply is None:
            return
        try:
            err = reply.error()
            if err != QNetworkReply.NetworkError.NoError:
                self.done.emit(None, reply.errorString() or "下载失败")
                return
            self.done.emit(bytes(reply.readAll()), "")
        finally:
            reply.deleteLater()


class ImageStage(QWidget):
    """等比显示画面；点击时把窗口坐标换算成原图像素坐标。

    黑底 + 居中，未出图时显示占位文字——和网页里 ``object-fit: contain``
    的观感一致，点击换算也用同一套公式。
    """

    clicked = Signal(int, int)

    def __init__(self, placeholder: str = "没有画面", hint: str = "",
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._image: Optional[QImage] = None
        self._placeholder = placeholder
        self._hint = hint
        self._crosshair = False
        self.setMinimumSize(420, 280)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAutoFillBackground(False)

    # ------------------------------------------------------------ 外部接口
    def set_image(self, image: QImage) -> None:
        self._image = image
        self.update()

    def clear(self) -> None:
        self._image = None
        self.update()

    def set_placeholder(self, text: str, hint: str = "") -> None:
        self._placeholder = text
        self._hint = hint
        self.update()

    def set_crosshair(self, on: bool) -> None:
        self._crosshair = bool(on)
        self.setCursor(Qt.CursorShape.CrossCursor if on
                       else Qt.CursorShape.ArrowCursor)

    def image_size(self) -> QSize:
        return self._image.size() if self._image is not None else QSize(0, 0)

    def _target_rect(self) -> QRectF:
        img = self._image
        if img is None or img.isNull():
            return QRectF()
        iw, ih = img.width(), img.height()
        if not iw or not ih:
            return QRectF()
        scale = min(self.width() / iw, self.height() / ih)
        w, h = iw * scale, ih * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor("#05080F"))

        img = self._image
        if img is not None and not img.isNull():
            target = self._target_rect()
            painter.drawImage(target, img)

            # 细边框，让画面和卡片有边界
            painter.setPen(QPen(QColor(255, 255, 255, 28), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(target.adjusted(0.5, 0.5, -0.5, -0.5))
            return

        painter.setPen(QColor("#8D9BBD"))
        font = painter.font()
        font.setPointSizeF(max(9.0, font.pointSizeF()))
        painter.setFont(font)
        hint_font = QFont(font)
        hint_font.setPointSizeF(max(8.0, font.pointSizeF() - 1.5))

        main_h = painter.fontMetrics().height()
        hint_h = QFontMetrics(hint_font).height() if self._hint else 0
        gap = 6 if self._hint else 0
        top = (self.height() - main_h - hint_h - gap) / 2
        painter.drawText(QRectF(0, top, self.width(), main_h),
                         Qt.AlignmentFlag.AlignCenter, self._placeholder)
        if self._hint:
            painter.setFont(hint_font)
            painter.setPen(QColor("#66739A"))
            painter.drawText(QRectF(0, top + main_h + gap, self.width(), hint_h),
                             Qt.AlignmentFlag.AlignCenter, self._hint)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton or self._image is None:
            return
        target = self._target_rect()
        if not target.contains(event.position()):
            return
        img = self._image
        scale = target.width() / max(1, img.width())
        x = int((event.position().x() - target.left()) / max(scale, 1e-6))
        y = int((event.position().y() - target.top()) / max(scale, 1e-6))
        x = max(0, min(img.width() - 1, x))
        y = max(0, min(img.height() - 1, y))
        self.clicked.emit(x, y)
