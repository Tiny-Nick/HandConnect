"""生成 HandLink.exe 用的图标（tools/launcher/HandLink.ico）。

为什么不直接找个 png：exe 的图标必须是 .ico（多尺寸），而仓库里没有现成的
品牌图。这里用 Qt 现画一个——深色圆角底 + 白色手掌剪影，16 px 下也认得出。

跑法（构建脚本会自动调）：``.venv\\Scripts\\python.exe tools\\launcher\\make_icon.py``

ICO 用的是 Vista 以后支持的「PNG 压缩帧」，所以不需要 Pillow：Qt 直接出 PNG
字节，这里只负责拼 ICO 头。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath

SIZES = (16, 24, 32, 48, 64, 128, 256)
OUT = Path(__file__).resolve().parent / "HandLink.ico"


def _round_rect(p: QPainter, rect: QRectF, r: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)
    return path


def draw(size: int) -> QImage:
    """按 256 的设计稿等比缩放出某个尺寸的一帧。"""
    s = 256.0
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / s, size / s)

    # 底：圆角方块 + 从青绿到深青的渐变
    grad = QLinearGradient(0.0, 0.0, s, s)
    grad.setColorAt(0.0, QColor("#14B8A6"))
    grad.setColorAt(1.0, QColor("#0B6B63"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawPath(_round_rect(p, QRectF(8.0, 8.0, 240.0, 240.0), 54.0))

    # 手掌：白色圆角矩形 + 四根手指 + 一根拇指（手上戴的"灵巧手"意象）
    p.setBrush(QColor("#FFFFFF"))
    p.drawPath(_round_rect(p, QRectF(76.0, 116.0, 108.0, 88.0), 26.0))
    fingers = ((84.0, 66.0, 20.0, 74.0), (110.0, 50.0, 20.0, 90.0),
               (136.0, 56.0, 20.0, 84.0), (162.0, 76.0, 20.0, 64.0))
    for x, y, w, h in fingers:
        p.drawPath(_round_rect(p, QRectF(x, y, w, h), 10.0))
    # 拇指：转 30° 的圆角条，从掌心左下伸出去
    p.save()
    p.translate(80.0, 150.0)
    p.rotate(32.0)
    p.drawPath(_round_rect(p, QRectF(-11.0, -34.0, 22.0, 62.0), 10.0))
    p.restore()

    # 腕部的"关节环"：让图标不至于像一只手绘的手
    p.setBrush(QColor("#0B6B63"))
    p.drawPath(_round_rect(p, QRectF(96.0, 186.0, 68.0, 12.0), 6.0))

    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(data)


def write_ico(path: Path) -> None:
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    frames = [(size, png_bytes(draw(size))) for size in SIZES]

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = len(header) + 16 * len(frames)
    entries, blobs = b"", b""
    for size, blob in frames:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0,
                               1, 32, len(blob), offset)
        blobs += blob
        offset += len(blob)
    path.write_bytes(header + entries + blobs)
    print(f"icon written: {path}（{len(frames)} 帧，{path.stat().st_size} 字节）")
    del app


if __name__ == "__main__":
    write_ico(OUT)
