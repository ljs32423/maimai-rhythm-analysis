"""以谱面秒数驱动的只读圆形谱面预览。几何在切谱时生成，跳转不需要重放事件。"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import acos, atan2, cos, hypot, pi, sin, tau

from PySide6.QtCore import Property, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtQuick import QQuickPaintedItem

from ..simai_parser import Note, NoteType

RADIUS = 208.0
ORIGIN = QPointF()
MINT = "#62edce"
BLUE = "#56ccff"
PINK = "#ff75af"
GOLD = "#ffda59"
ORANGE = "#ff8953"


def polar(angle: float, radius: float = RADIUS) -> QPointF:
    return QPointF(cos(angle) * radius, sin(angle) * radius)


def button(number: float, radius: float = RADIUS) -> QPointF:
    return polar((number - 2.5) * pi / 4, radius)


def sensor(name: str) -> QPointF:
    group = name[:1]
    if group == "C" or not name[1:].isdigit():
        return ORIGIN
    radius = {"A": 179, "B": 93, "D": 197, "E": 139}.get(group, 0)
    return button(int(name[1:]) - (0.5 if group in "DE" else 0), radius)


def trace(start: int, op: str, end: int, via: int = 0) -> QPainterPath:
    """预览用的矢量路径。环线按键位方向，旋转和折线按相对角度构造。"""
    a, b = button(start), button(end)
    path = QPainterPath(a)
    if op in ("<", ">", "^"):
        steps = (end - start) % 8 or 8
        if op == "^":
            if steps > 4:
                steps -= 8
        elif (op == ">") != (start in (1, 2, 7, 8)):
            steps -= 8 if steps != 8 else 16
        path.arcTo(QRectF(-RADIUS, -RADIUS, 2 * RADIUS, 2 * RADIUS),
                   (2.5 - start) * 45, -45 * steps)
    elif op in ("p", "q", "pp", "qq"):
        # 以两条切线连接中间圆弧；双字母路径的弧心向侧方移动。
        sign = 1 if op[0] == "p" else -1
        center = button(start + 2 * sign, 85) if len(op) == 2 else ORIGIN
        r = 100 if len(op) == 2 else 87
        def tangent(p, turn):
            v = p - center
            return atan2(v.y(), v.x()) + turn * acos(min(1, r / hypot(v.x(), v.y())))
        first, last = tangent(a, sign), tangent(b, -sign)
        sweep = ((last - first) * sign) % tau
        if sweep < pi / 6:
            sweep += tau
        path.lineTo(center + polar(first, r))
        path.arcTo(QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r),
                   -first * 180 / pi, -sign * sweep * 180 / pi)
    elif op in ("s", "z"):
        mid = button(start + (1 if op == "s" else -1), 90)
        path.lineTo(mid)
        path.lineTo(-mid)
    elif op == "V":
        path.lineTo(button(via))
    elif op == "v":
        path.lineTo(ORIGIN)
    path.lineTo(b)
    return path


@dataclass
class Trail:
    start: float
    end: float
    marks: list[tuple[float, QPointF, float]]
    path: QPainterPath
    length: float

    def point(self, fraction: float) -> QPointF:
        return self.path.pointAtPercent(self.path.percentAtLength(self.length * fraction))


def trails(note: Note) -> list[Trail]:
    """连续滑条共用末尾标记的时长，按各段长度分配；分段时长则单独保留。"""
    result = []
    t, start = note.time_sec, note.button
    pending = QPainterPath(button(start))
    segments = note.extra.get("segments", [])
    for index, seg in enumerate(segments):
        end, op = seg["to"], seg["op"]
        pending.connectPath(trace(start, op, end, seg["pass"]))
        if seg["dur"] > 0 or index == len(segments) - 1:
            begin = t + seg["wait"]
            t = begin + max(0.001, seg["travel"])
            paths = [pending]
            if op == "w":
                paths.extend(trace(start, "-", end + side) for side in (-1, 1))
            for path in paths:
                length = path.length()
                count = max(1, round(length / 19))
                marks = []
                for i in range(count):
                    f = (i + .5) / count
                    pct = path.percentAtLength(f * length)
                    marks.append((f, path.pointAtPercent(pct), -path.angleAtPercent(pct)))
                result.append(Trail(begin, t, marks, path, length))
            pending = QPainterPath(button(end))
        start = end
    return result


@dataclass
class Preview:
    notes: list[Note]
    times: list[float]
    hits: list[float]
    slides: dict[int, list[Trail]]
    simultaneous: set[float]
    longest: float
    cover: QImage | None = None

    @classmethod
    def prepare(cls, notes: list[Note]) -> Preview:
        times, hits, slides, simultaneous = [], [], {}, set()
        last = None
        for i, note in enumerate(notes):
            times.append(note.time_sec)
            hits.append(note.time_sec + note.duration_sec)
            if note.note_type == NoteType.SLIDE:
                slides[i] = trails(note)
            else:
                if last == note.time_sec:
                    simultaneous.add(last)
                last = note.time_sec
        return cls(notes, times, sorted(hits), slides, simultaneous,
                   max((n.duration_sec for n in notes), default=0))


def pen(color: str, width: float) -> QPen:
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def star(p: QPainter, center: QPointF, radius: float, color: str, angle: float):
    p.setPen(pen("#edfbff", 2))
    p.setBrush(QColor(color))
    p.drawPolygon(QPolygonF([center + polar(i * pi / 5 + angle, radius * (.52 if i % 2 else 1))
                             for i in range(10)]))


class Playfield(QQuickPaintedItem):
    positionChanged = Signal()
    speedChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._sec = 0.
        self._speed = 7.5
        self.data = None
        self.setAntialiasing(True)

    def set_chart(self, data: Preview | None):
        self.data = data
        self.update()

    @Property(float, notify=positionChanged)
    def positionMs(self):
        return self._sec * 1000

    @positionMs.setter
    def positionMs(self, value):
        self._sec = value / 1000
        self.positionChanged.emit()
        self.update()

    @Property(float, notify=speedChanged)
    def speed(self):
        return self._speed

    @speed.setter
    def speed(self, value):
        self._speed = max(1., min(12., value))
        self.speedChanged.emit()
        self.update()

    def paint(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(self.width() / 2, self.height() / 2)
        scale = min(self.width(), self.height()) / 500
        if scale <= 0:
            return
        p.scale(scale, scale)
        t, data = self._sec, self.data
        self._dial(p, bisect_right(data.hits, t) if data else 0)
        if not data:
            return
        lead = 4.2 / self._speed
        first = bisect_left(data.times, t - data.longest - .2)
        last = bisect_right(data.times, t + lead)
        active = [i for i in range(first, last)
                  if data.notes[i].time_sec + data.notes[i].duration_sec >= t - .18]
        for i in active:
            if i in data.slides:
                self._slide(p, data.slides[i], data.notes[i])
        for i in reversed(active):
            if i not in data.slides:
                self._note(p, data.notes[i], lead, data.times[i] in data.simultaneous)

    def _dial(self, p, hits):
        if self.data and self.data.cover is not None:
            p.save()
            mask = QPainterPath()
            mask.addEllipse(ORIGIN, RADIUS, RADIUS)
            p.setClipPath(mask)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setOpacity(.58)
            p.drawImage(QRectF(-RADIUS, -RADIUS, RADIUS*2, RADIUS*2), self.data.cover)
            p.restore()
        p.setPen(pen("#7097acbf", 1))
        p.setBrush(QColor("#94101622"))
        p.drawEllipse(ORIGIN, RADIUS, RADIUS)
        p.setBrush(Qt.NoBrush)
        p.setPen(pen("#29b8defa", 1))
        p.drawEllipse(ORIGIN, 124, 124)
        p.setBrush(QColor("#92101622"))
        p.drawEllipse(ORIGIN, 57, 57)
        p.setBrush(Qt.NoBrush)
        for i in range(8):
            p.drawLine(button(i + .5, 60), button(i + .5, 206))
        for i in range(8):
            p.setPen(pen("#5291a8be", 6))
            p.drawArc(QRectF(-225, -225, 450, 450), (45 * i + 3) * 16, 39 * 16)
            p.setPen(pen("#817de7de", 2))
            p.drawArc(QRectF(-232, -232, 464, 464), (45 * i + 15) * 16, 15 * 16)
            p.setPen(pen("#b0d8e4f5", 2))
            p.drawLine(button(i, 220), button(i, 230))
            p.setPen(pen("#d8f5ff", 2))
            p.drawEllipse(button(i), 5, 5)
        p.setPen(pen("#8ce8da", 1))
        font = QFont("Segoe UI")
        font.setPixelSize(11)
        font.setLetterSpacing(QFont.AbsoluteSpacing, 2)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(-54, -28, 108, 20), Qt.AlignCenter, "NOTES")
        font.setLetterSpacing(QFont.AbsoluteSpacing, 0)
        font.setPixelSize(32)
        p.setFont(font)
        p.setPen(QColor("#f4faff"))
        p.drawText(QRectF(-54, -12, 108, 42), Qt.AlignCenter, str(hits))

    def _slide(self, p, paths, note):
        time = note.time_sec
        color = ORANGE if note.is_break else BLUE
        t = self._sec
        if t < time - .15:
            return
        for index, trail in enumerate(paths):
            if t >= trail.end:
                continue
            f = max(0., (t - trail.start) / (trail.end - trail.start))
            p.setOpacity(.75 if t >= time else .42)
            p.setPen(pen(color, 5))
            for pos, point, rotation in trail.marks:
                if pos < f:
                    continue
                p.save()
                p.translate(point)
                p.rotate(rotation)
                p.drawPolyline(QPolygonF([QPointF(-4, -8), QPointF(3, 0), QPointF(-4, 8)]))
                p.restore()
            p.setOpacity(1)
            show_wait = note.extra.get("star_variant") != "!" and index == 0
            if t >= time and (t >= trail.start or show_wait):
                star(p, trail.point(f), 18, color, t * 5)

    def _note(self, p, note, lead, each):
        age = self._sec - note.time_sec
        end_age = age - note.duration_sec
        progress = max(0., min(1., 1 + age / lead))
        touch = note.button == 0
        color = (ORANGE if note.is_break else GOLD if each else
                 BLUE if note.is_star else MINT if touch else PINK)
        point = sensor(note.extra.get("sensor", "C")) if touch else button(
            note.button, 38 + progress * (RADIUS - 38))
        p.setBrush(Qt.NoBrush)
        if end_age >= 0:
            f = min(1., end_age / .18)
            p.setOpacity(1 - f)
            p.setPen(pen(color, 4))
            p.drawEllipse(point, 16 + 23 * f, 16 + 23 * f)
            if note.is_firework:
                for i in range(12):
                    p.drawLine(point + polar(tau * i / 12, 18 + 28*f),
                               point + polar(tau * i / 12, 27 + 45*f))
            p.setOpacity(1)
            return
        p.setOpacity(min(1., progress * 5))
        if touch:
            gap = 7 + (1 - progress) * 25
            p.setPen(pen(color, 5))
            for i in range(4):
                angle = (i + .5) * pi / 2
                p.drawPolyline(QPolygonF([point + polar(angle - .45, gap + 13),
                                         point + polar(angle, gap),
                                         point + polar(angle + .45, gap + 13)]))
            if age >= 0:
                p.drawArc(QRectF(point.x() - 26, point.y() - 26, 52, 52),
                          1440, int(-5760 * age / max(.001, note.duration_sec)))
        else:
            r = 9 + 8 * progress
            if note.duration_sec:
                tail = button(note.button, 38 + max(0., 1 + end_age / lead) * (RADIUS - 38))
                p.setPen(pen(color, r * 1.55))
                p.drawLine(point, tail)
                p.setPen(pen("#95111622", r))
                p.drawLine(point, tail)
            if note.is_star:
                star(p, point, r * 1.3, color, self._sec * 4)
            else:
                p.setPen(pen("#f5f7ff", 8))
                p.drawEllipse(point, r, r)
                p.setPen(pen(color, 5))
                p.drawEllipse(point, r, r)
            if note.is_ex:
                p.setPen(pen("#ddacff", 3))
                p.drawEllipse(point, r + 7, r + 7)
        p.setOpacity(1)
