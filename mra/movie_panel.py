"""解析视频右栏。曲目信息只排版一次，小节、拍号和进度按视频帧更新。"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPen

from .difficulty import difficulty_name


PANEL_WIDTH, ROW_HEIGHT = 640, 180
_LEFT, _RIGHT = 36, PANEL_WIDTH - 36
_WIDTH = _RIGHT - _LEFT
_TEXT = "#f5f5f7"
_MONO = ["Consolas", "Microsoft YaHei", "monospace"]
_SANS = ["Microsoft YaHei", "Yu Gothic", "Noto Sans CJK SC", "sans-serif"]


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


def _header(painter, song, difficulty):
    chart = song.charts[difficulty]
    title = song.title or "未命名"
    # 较长曲名允许换行。为下一行的难度名保留固定基线。
    area = QRectF(_LEFT, 0, _WIDTH, 88)
    flags = int(Qt.AlignLeft | Qt.AlignBottom) | int(Qt.TextWrapAnywhere)
    painter.setPen(QColor(_TEXT))
    for size in range(42, 21, -1):
        painter.setFont(_font(size))
        if painter.boundingRect(area, flags, title).height() <= area.height():
            painter.drawText(area, flags, title)
            break
    else:
        _text(painter, area, title, 22)
    _text(painter, QRectF(_LEFT, 91, _WIDTH, 27),
          f"{difficulty_name(difficulty)}  ·  Lv.{chart.level or '—'}", 18, "#bcc0d1")
    painter.fillRect(_LEFT, 129, _WIDTH, 1, QColor("#303038"))
    bpms = [bpm for _, bpm in chart.bpm_timeline] or [song.bpm]
    bpm = f"{min(bpms):g}" if min(bpms) == max(bpms) else f"{min(bpms):g} – {max(bpms):g}"
    end = max(note.time_sec + note.duration_sec for note in chart.notes)
    fields = (("艺术家", song.artist), ("谱师", chart.designer),
              ("BPM 范围", bpm), ("谱面时长", _time(end)),
              ("分类", song.genre), ("版本", song.version))
    for i, (label, value) in enumerate(fields):
        x, y = _LEFT + (i % 2) * 300, 145 + (i // 2) * 70
        _text(painter, QRectF(x, y, 268, 22), label, 14, "#999baa")
        _text(painter, QRectF(x, y + 22, 268, 30), value, 19)
        painter.fillRect(x, y + 61, 268, 1, QColor("#22232a"))


def _pill(painter, x, width, label, value, color, edge):
    area = QRectF(x, 25, width, 46)
    painter.setBrush(QColor(color))
    painter.setPen(QPen(QColor(edge), 1))
    painter.drawRoundedRect(area, 23, 23)
    _text(painter, QRectF(x + 17, 25, 39, 46), label, 16, "#d2d5e5")
    _text(painter, QRectF(x + 55, 25, width - 70, 46), value, 23,
          mono=True, align=Qt.AlignHCenter)


class MoviePanel:
    """每帧返回并排的三个 640×180 区块，便于与 1920 宽的节奏条共用一条管道。"""

    def __init__(self, song, difficulty: int, measures: int, duration: float):
        self._total = measures
        self._duration = duration
        self._last = None
        self._frame = QImage(PANEL_WIDTH * 3, ROW_HEIGHT, QImage.Format_RGB32)
        self._frame.fill(Qt.black)
        info = QImage(PANEL_WIDTH, ROW_HEIGHT * 2, QImage.Format_RGB32)
        info.fill(Qt.black)
        with QPainter(info) as painter:
            _header(painter, song, difficulty)
        with QPainter(self._frame) as painter:
            for i in range(2):
                painter.drawImage(i * PANEL_WIDTH, 0, info, 0, i * ROW_HEIGHT, PANEL_WIDTH, ROW_HEIGHT)

    def frame(self, elapsed: float, measure: int, signature: str) -> memoryview:
        """缓冲区在下一帧复用。调用方在继续绘制之前将它写入编码器。"""
        with QPainter(self._frame) as painter:
            painter.translate(PANEL_WIDTH * 2, 0)
            painter.setRenderHint(QPainter.Antialiasing)
            state = int(elapsed), measure, signature
            if self._last != state:
                painter.fillRect(0, 0, PANEL_WIDTH, ROW_HEIGHT, Qt.black)
                painter.setPen(QPen(QColor("#2c2e3d"), 1))
                painter.setBrush(QColor("#12131b"))
                painter.drawRoundedRect(QRectF(_LEFT, 5, _WIDTH, 140), 20, 20)
                _pill(painter, _LEFT + 20, 192, "小节", f"{measure} / {self._total}",
                      "#24233e", "#49426f")
                _pill(painter, _LEFT + 224, 136, "拍号", signature, "#112c2e", "#245455")
                _text(painter, QRectF(_LEFT + 366, 25, 181, 46),
                      f"{_time(elapsed)} / {_time(self._duration)}", 20, "#d5d7e3",
                      mono=True, align=Qt.AlignRight)
                self._last = state
            x, y, length = _LEFT + 28, 106, _WIDTH - 56
            painter.fillRect(_LEFT + 10, y - 12, _WIDTH - 20, 24, QColor("#12131b"))
            gradient = QLinearGradient(x, y, x + length, y)
            gradient.setColorAt(0, QColor("#63baff"))
            gradient.setColorAt(1, QColor("#9f94ff"))
            head = x + min(1., max(0., elapsed / self._duration)) * length
            for brush, end in ((QColor("#373947"), x + length), (gradient, head)):
                pen = QPen(brush, 5)
                pen.setCapStyle(Qt.RoundCap)
                painter.setPen(pen)
                painter.drawLine(QPointF(x, y), QPointF(end, y))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#f3f6ff"))
            painter.drawEllipse(QPointF(head, y), 8, 8)
        return self._frame.constBits()
