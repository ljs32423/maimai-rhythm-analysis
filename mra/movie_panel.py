"""导出的两张玻璃卡片。曲目信息只绘制一次，状态和进度按视频时码更新。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QImageReader, QLinearGradient, QPainter,
                          QPainterPath, QPen, QTextLayout, QTextOption)

from .analysis_layout import DIFFICULTY_COLORS

_TEXT = "#f6faff"
_MONO = ["Consolas", "Microsoft YaHei UI", "monospace"]
_SANS = ["Microsoft YaHei UI", "Yu Gothic", "Noto Sans CJK SC", "sans-serif"]
_INSET, _JACKET, _GAP = 28, 116, 22
_STATUS_HEIGHT = 144


@lru_cache(maxsize=64)
def _font(size, mono=False):
    font = QFont(_MONO if mono else _SANS)
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.Bold)
    return font


def _text(painter, rect, text, size, color=_TEXT, *, mono=False, align=Qt.AlignLeft):
    font = _font(size, mono)
    text = str(text or "—")
    while size > 15 and QFontMetricsF(font).horizontalAdvance(text) > rect.width():
        size -= 1
        font = _font(size, mono)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(rect, align | Qt.AlignVCenter,
                     QFontMetricsF(font).elidedText(text, Qt.ElideRight, rect.width()))


def _time(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes}:{seconds:02d}"


def _glass(width: int, height: int, density: float) -> QImage:
    """在黑底上离线计算 GlassPane 的圆角、折射亮边和上方高光，无需 GPU 或窗口。"""
    radius = 28
    y, x = np.ogrid[:height, :width]
    x, y = x.astype(np.float32) + .5, y.astype(np.float32) + .5
    dx = np.abs(x - width / 2) - width / 2 + radius
    dy = np.abs(y - height / 2) - height / 2 + radius
    corner = np.hypot(np.maximum(dx, 0), np.maximum(dy, 0))
    dist = radius - corner - np.minimum(np.maximum(dx, dy), 0)
    nx = np.where(corner > 0, np.maximum(dx, 0) / np.maximum(corner, .001), dx > dy)
    ny = np.where(corner > 0, np.maximum(dy, 0) / np.maximum(corner, .001), dy >= dx)
    facing = -.58 * nx * np.sign(x - width / 2) - .82 * ny * np.sign(y - height / 2)
    glint = np.abs(facing) ** 5
    bevel = np.clip(1 - dist / 16, 0, 1)
    bevel = bevel * bevel * (3 - 2 * bevel)
    rim = np.clip(1.55 - dist, 0, 1) * (.11 + .27 * glint + .10 * np.maximum(0, facing))
    light = .038 * bevel + .084 * bevel ** 2 * glint + rim
    sheen = (1 - y / height) ** 2
    mask = np.clip(dist + .5, 0, 1)
    pixels = np.empty((height, width, 4), dtype=np.uint8)
    for i, (tint, base, top, spec) in enumerate(((24, 10, 19, 1.), (20, 9, 18, .91), (18, 9, 18, .82))):
        color = tint * density + base + top * sheen + 255 * light * (spec + (1 - spec) * glint)
        pixels[:, :, i] = np.clip(color * mask + .5, 0, 255)
    pixels[:, :, 3] = 255
    return QImage(pixels.data, width, height, pixels.strides[0], QImage.Format_RGB32).copy()


def read_artwork(path: Path | None) -> QImage:
    """同一次导出只读取一次曲绘，录制期间更换图片也不会改变投稿封面。"""
    if not path:
        return QImage()
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    return reader.read()


def _artwork(painter, cover: QImage):
    rect = QRectF(_INSET, _INSET, _JACKET, _JACKET)
    clip = QPainterPath()
    clip.addRoundedRect(rect, 19, 19)
    painter.save()
    painter.setClipPath(clip)
    if not cover.isNull():
        side = min(cover.width(), cover.height())
        crop = QRectF((cover.width() - side) / 2, (cover.height() - side) / 2, side, side)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(rect, cover, crop)
    else:
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0, QColor("#324975"))
        gradient.setColorAt(1, QColor("#2c6973"))
        painter.fillRect(rect, gradient)
        _text(painter, rect, "♫", 56, "#d4ecff", align=Qt.AlignHCenter)
    painter.restore()


def _title_lines(title: str, width: int, *, sizes=(34, 31, 28, 25), max_lines=3) -> tuple[list[str], int]:
    """按字体度量换行，优先保留完整单词。成片信息卡和投稿封面共用。"""
    title = " ".join(title.split())
    for size in sizes:
        font = _font(size)
        layout = QTextLayout(title, font)
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(options)
        layout.beginLayout()
        lines = []
        while len(lines) < max_lines:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            # Qt 的字符索引按 UTF-16 计算，直接读取布局中对应的文本片段。
            start = line.textStart() * 2
            stop = start + line.textLength() * 2
            raw = title.encode("utf-16-le")
            lines.append(raw[start:stop].decode("utf-16-le").strip())
        remaining = len(lines) == max_lines and layout.createLine().isValid()
        layout.endLayout()
        if not remaining:
            break
        if size == sizes[-1]:
            lines[-1] = QFontMetricsF(font).elidedText(
                raw[start:].decode("utf-16-le"), Qt.ElideRight, width,
            )
    return lines or ["—"], size


def _badge(painter, rect, text, color, size):
    tint = QColor(color)
    tint.setAlphaF(.15)
    edge = QColor(color)
    edge.setAlphaF(.5)
    painter.setBrush(tint)
    painter.setPen(QPen(edge, 1.2))
    painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
    _text(painter, rect, text, size, color, align=Qt.AlignHCenter)


def _header(painter, details, cover, width, lines, title_size, header_end):
    _artwork(painter, cover)
    left = _INSET + _JACKET + 20
    available = width - left - _INSET
    line_height = title_size + 10
    y = _INSET + (header_end - _INSET - line_height * len(lines) - 48) / 2
    for line in lines:
        _text(painter, QRectF(left, y, available, line_height), line, title_size, "#ffffff")
        y += line_height
    y += 12
    kind = details["chartType"]
    _badge(painter, QRectF(left, y, 62, 36), kind, "#ffb563" if kind == "DX" else "#78d6ff", 16)
    label = f'{details["difficultyName"]} · Lv.{details["level"] or "—"}'
    badge_width = min(available - 74, QFontMetricsF(_font(17)).horizontalAdvance(label) + 34)
    _badge(painter, QRectF(left + 74, y, badge_width, 36), label,
           DIFFICULTY_COLORS[details["difficulty"]], 17)
    rule = header_end + 26
    painter.fillRect(_INSET, rule, width - 2 * _INSET, 1, QColor("#33ffffff"))
    fields = (("艺术家", "artist"), ("谱师", "designer"), ("BPM 范围", "bpmRange"),
              ("谱面时长", "chartDuration"), ("分类", "genre"), ("版本", "version"))
    column = (width - 2 * _INSET - 28) / 2
    for i, (name, key) in enumerate(fields):
        x = _INSET + (i % 2) * (column + 28)
        y = rule + 20 + (i // 2) * 72
        _text(painter, QRectF(x, y, column, 23), name, 15, "#b6bdc7")
        _text(painter, QRectF(x, y + 23, column, 31), details[key], 20)


def _status(painter, x, width, label, value, color):
    tint, edge = QColor(color), QColor(color)
    tint.setAlphaF(.095)
    edge.setAlphaF(.27)
    painter.setBrush(tint)
    painter.setPen(QPen(edge, 1.2))
    painter.drawRoundedRect(QRectF(x, 23, width, 44), 22, 22)
    _text(painter, QRectF(x + 16, 23, 38, 44), label, 16, color)
    _text(painter, QRectF(x + 56, 23, width - 72, 44), value, 21, mono=True, align=Qt.AlignHCenter)


class MoviePanel:
    """底图和字体只排版一次。按秒、小节、拍号刷新读数，逐帧移动进度条。"""

    def __init__(self, details: dict, cover: Path | None, measures: int, duration: float, width: int):
        self._total = measures
        self._duration = duration
        self._last = None
        self.jacket = read_artwork(cover)
        self.width = width
        lines, size = _title_lines(details["title"], width - _INSET * 2 - _JACKET - 20)
        header_end = _INSET + max(_JACKET, (size + 10) * len(lines) + 48)
        card_height = header_end + 26 + 20 + 2 * 72 + 54 + 30
        self._top = card_height + _GAP
        self.height = self._top + _STATUS_HEIGHT
        self._frame = QImage(width, self.height, QImage.Format_RGB32)
        self._frame.fill(Qt.black)
        self._controls = _glass(width, _STATUS_HEIGHT, .59)
        with QPainter(self._controls) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(QColor("#89000000"))
            painter.setPen(QPen(QColor("#40ffffff"), 1.2))
            painter.drawRoundedRect(QRectF(_INSET, 82, width - 2 * _INSET, 40), 20, 20)
        with QPainter(self._frame) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.drawImage(0, 0, _glass(width, card_height, .49))
            _header(painter, details, self.jacket, width, lines, size, header_end)

    def frame(self, elapsed: float, measure: int, signature: str) -> memoryview:
        """缓冲区在下一帧复用。调用方在继续绘制之前将它写入编码器。"""
        with QPainter(self._frame) as painter:
            painter.translate(0, self._top)
            painter.setRenderHint(QPainter.Antialiasing)
            state = int(elapsed), measure, signature
            if self._last != state:
                painter.drawImage(0, 0, self._controls)
                _status(painter, _INSET, 176, "小节", f"{measure} / {self._total}", "#b3ebff")
                _status(painter, _INSET + 190, 132, "拍号", signature, "#a3ebdc")
                _text(painter, QRectF(_INSET + 334, 23, self.width - 2 * _INSET - 334, 44),
                      f"{_time(elapsed)} / {_time(self._duration)}", 21, "#edf2fa",
                      mono=True, align=Qt.AlignRight)
                self._last = state
            else:
                painter.drawImage(0, 80, self._controls, 0, 80, self.width, 44)
            x, y, length = _INSET + 21, 102, self.width - 2 * (_INSET + 21)
            head = x + min(1., max(0., elapsed / self._duration)) * length
            for color, end in (("#505155", x + length), ("#86e8ff", head)):
                painter.setPen(QPen(QColor(color), 5, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(QPointF(x, y), QPointF(end, y))
            painter.setPen(QPen(QColor("#b5f2ff"), 1.5))
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QPointF(head, y), 7.5, 7.5)
        return self._frame.constBits()
