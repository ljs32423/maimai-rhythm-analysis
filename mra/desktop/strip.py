"""原生节奏条。输入为 export_player 的清单和已扣除播放偏移的谱面时间。"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from concurrent.futures import Future, ThreadPoolExecutor
from copy import copy
from functools import lru_cache
import json
import math
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import Property, QPointF, QRectF, QSizeF, Qt, Signal, Slot
from PySide6.QtGui import (
    QBrush, QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QTransform,
)
from PySide6.QtQuick import QQuickItem, QQuickPaintedItem

from ..strip_sizing import default_height
from ..sweeps import beat_key


# 底板和判定圈以原版 108 像素高的轨道为基准，实际窗口再按布局缩放。
# 避免窗口启动时为取得常量而提前加载整套 matplotlib 分析模块。
_STRIP_HEIGHT = 108
_PLATE_WIDTH = round(_STRIP_HEIGHT * 173.2 / 130.8)
_MARKER_DIAMETER = 52
_PULSE_MS = 800
_HALO_REACH = 14


def _number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("节奏数据中存在无效数值")
    return value


@lru_cache(maxsize=64)
def _readout(bpm: float, compact: bool):
    """预生成分析页左端的两行文字轮廓，只在变速点和布局切换时重新排版。"""
    caption, gap, number = (8, 4, 26) if compact else (11, 5, 34)
    x = (_PLATE_WIDTH - (10 if compact else 20)) / 2
    top = (_STRIP_HEIGHT - caption - gap - number * .95) / 2
    font = QFont(["Noto Sans ExtraCondensed", "Consolas", "monospace"])
    font.setPixelSize(caption)
    font.setWeight(QFont.Weight.ExtraBold)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, caption * .18)
    title = QPainterPath()
    title.addText(0, 0, font, "BPM")
    title.translate(QPointF(x, top + caption / 2) - title.boundingRect().center())
    text = f"{bpm:.2f}".rstrip("0").rstrip(".")
    value = _label(text, number, "Noto Sans ExtraCondensed,Consolas,monospace",
                   "bold", "normal", "middle")
    return title, value.translated(x, top + caption + gap + number * .95 / 2)


class _TempoPulse(NamedTuple):
    direction: int  # +1 加速，-1 减速
    elapsed_ms: float

    @property
    def strength(self):
        # 数字在 100 ms 到达峰值后，底色和箭头平滑淡出。
        t = max(0., (self.elapsed_ms - 100) / (_PULSE_MS - 100))
        return 1 - t * t * (3 - 2 * t)

    @property
    def bounce(self):
        if self.elapsed_ms < 100:
            return 1 - (1 - self.elapsed_ms / 100) ** 2
        return max(0., (300 - self.elapsed_ms) / 200) ** 2


def _draw_halo(painter, point, radius, pulse):
    t = pulse.elapsed_ms / 500
    if t >= 1:
        return
    color = QColor("#ff642b" if pulse.direction > 0 else "#26d7ff")
    r = radius + 2 + (_HALO_REACH - 6) * (1 - (1 - t) ** 2)
    # 圈顶经过原谱上的拍号和变速标注，向上淡出以保留文字。
    glow = QLinearGradient(0, 17, 0, 25)
    color.setAlpha(0)
    glow.setColorAt(0., color)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for width, alpha in ((8., 45), (4., 85), (1.6, 255)):
        color.setAlpha(round(alpha * (1 - t) ** 2))
        glow.setColorAt(1., color)
        painter.setPen(QPen(QBrush(glow), width))
        painter.drawEllipse(point, r, r)


def _draw_chevrons(painter, pulse, title, box, peak_width, half_space):
    """成对的双箭头沿变速方向掠过，尖端朝向也用于无色辨识。"""
    travel = 1 - (1 - pulse.elapsed_ms / _PULSE_MS) ** 2
    if peak_width / 2 + 13 <= half_space:
        offset = min(half_space - 5, peak_width / 2 + 10)
        y = box.center().y() + pulse.direction * (3 - 20 * travel)
    else:
        # 长小数两侧留白不足时，双箭头只在标题以上移动。
        offset = 22
        y = title.center().y() - 4 + pulse.direction * (4 - 8 * travel)
    painter.save()
    painter.translate(title.center().x(), y)
    painter.scale(1, pulse.direction)
    path = QPainterPath()
    for side in (-offset, offset):
        path.moveTo(side - 5, 0)
        path.lineTo(side, -4)
        path.lineTo(side + 5, 0)
        path.lineTo(side + 5, 3.5)
        path.lineTo(side, -.5)
        path.lineTo(side - 5, 3.5)
        path.closeSubpath()
    painter.setOpacity(painter.opacity() * pulse.strength)
    painter.fillPath(path.translated(0, -3.5), Qt.white)
    painter.fillPath(path.translated(0, 3.5), QColor(255, 255, 255, 165))
    painter.restore()


def _draw_plate(painter: QPainter, bpm: float, compact: bool, width: float, pulse):
    """按原页的三层五边形裁剪路径和水平偏移覆盖已经滚过判定点的部分。"""
    path = QPainterPath()
    path.lineTo(width * .875, 0)
    path.lineTo(width, _STRIP_HEIGHT / 2)
    path.lineTo(width * .875, _STRIP_HEIGHT)
    path.lineTo(0, _STRIP_HEIGHT)
    path.closeSubpath()
    dark = QColor("#282828")
    painter.fillPath(path, dark)
    ratio = width / _PLATE_WIDTH
    painter.fillPath(path.translated(-round(_STRIP_HEIGHT * 7.2 / 130.8, 1) * ratio, 0), Qt.white)
    face = path.translated(-round(_STRIP_HEIGHT * 18 / 130.8, 1) * ratio, 0)
    painter.fillPath(face, dark)
    if pulse:
        # 高光落在运动方向一端，中心留深色托住白字。
        gradient = QLinearGradient(0, 0, 0, _STRIP_HEIGHT)
        if pulse.direction > 0:
            stops = [(0., "#ff792b"), (.45, "#b82d12"), (1., "#571624")]
        else:
            stops = [(0., "#10285d"), (.55, "#005eac"), (1., "#12cfff")]
        for position, color in stops:
            gradient.setColorAt(position, QColor(color))
        painter.save()
        painter.setOpacity(painter.opacity() * pulse.strength)
        painter.fillPath(face, gradient)
        painter.restore()
    title, value = _readout(bpm, compact)
    # 放大轨道时底板可以更窄。数字仍按原宽高比居中，小数 BPM 也留在深色区内。
    painter.save()
    caption = title.boundingRect()
    center = caption.center().x()
    factor = min(1., ratio * 1.25)
    painter.translate(center * ratio, _STRIP_HEIGHT / 2)
    painter.scale(factor, factor)
    painter.translate(-center, -_STRIP_HEIGHT / 2)
    painter.fillPath(title, QColor(255, 255, 255, 235))
    box = value.boundingRect()
    space = width / factor
    fit = min(1., space * .74 / box.width()) if ratio < 1. else 1.
    if pulse:
        peak = max(fit, min(1.2 * fit, space * .76 / box.width()))
        _draw_chevrons(painter, pulse, caption, box, box.width() * peak, space * (.37 if compact else .4))
        fit += (peak - fit) * pulse.bounce
        painter.translate(0, -4 * pulse.direction * pulse.bounce)
    if fit != 1.:
        painter.translate(box.center())
        painter.scale(fit, fit)
        painter.translate(-box.center())
    painter.fillPath(value, Qt.white)
    painter.restore()


@lru_cache(maxsize=512)
def _label(text, size, family, weight, style, anchor, max_width=None):
    """在较大字号下生成一次矢量轮廓，缩放和水平滚动时保留小数位置。"""
    font = QFont(family.split(","))
    font.setPixelSize(100)
    font.setBold(weight == "bold")
    font.setItalic(style == "italic")
    path = QPainterPath()
    path.addText(0, 0, font, text)
    box = path.boundingRect()
    x = {"start": box.left(), "end": box.right(), "middle": box.center().x()}[anchor]
    sx = sy = size / 100
    if max_width is not None and not box.isEmpty():
        # 密集区先按原字号排版，仅在实际字形过宽或过高时压缩相应方向。
        sx = min(sx, max_width / box.width())
        sy = min(sy, .75 * size / box.height())
    return QTransform.fromScale(sx, sy).map(path.translated(-x, -box.center().y()))


@lru_cache(maxsize=128)
def _symbol(kind, radius):
    path = QPainterPath()
    if kind in ("dot", "circle", "ring"):
        path.addEllipse(QPointF(), radius, radius)
    elif kind in ("diamond", "diamond_ring", "star"):
        count = 10 if kind == "star" else 4
        path.moveTo(0, -radius)
        for i in range(1, count):
            angle = math.tau * i / count
            r = radius * 0.45 if kind == "star" and i % 2 else radius
            path.lineTo(r * math.sin(angle), -r * math.cos(angle))
        path.closeSubpath()
    elif kind == "tri":
        path.moveTo(0, -radius)
        path.lineTo(0, radius)
        path.lineTo(1.3 * radius, 0)
        path.closeSubpath()
    else:
        raise ValueError(f"未知节奏图元 {kind}")
    return path


@lru_cache(maxsize=128)
def _pen(stroke, width, dash):
    if stroke == "none" or width <= 0:
        return QPen(Qt.PenStyle.NoPen)
    pen = QPen(QColor(stroke), width, Qt.PenStyle.SolidLine,
               Qt.PenCapStyle.FlatCap, Qt.PenJoinStyle.MiterJoin)
    if dash:
        # Qt 使用线宽的倍数，导出器使用绝对像素。
        pen.setDashPattern([_number(v) / width for v in dash.split()])
    return pen


class _Glyph(NamedTuple):
    x: float
    y: float
    path: QPainterPath
    pen: QPen
    brush: QBrush
    kind: str


def _glyph(p):
    kind = p["type"]
    pen = _pen(p.get("stroke", "none"), _number(p.get("stroke_width", 0)), p.get("dash"))
    brush = QBrush()
    if p.get("fill", "none") != "none":
        color = QColor(p["fill"])
        color.setAlphaF(_number(p.get("alpha", 1)))
        brush = QBrush(color)

    if kind == "line":
        # schema 1 中 x1 是线段起点，不是包围盒右界。
        x, y = _number(p["x1"]), _number(p["y1"])
        path = QPainterPath()
        path.lineTo(_number(p["x2"]) - x, _number(p["y2"]) - y)
    else:
        x, y = _number(p["x"]), _number(p["y"])
        if kind == "rect":
            path = QPainterPath()
            path.addRect(0, 0, _number(p["width"]), _number(p["height"]))
        elif kind == "text":
            path = _label(str(p["text"]), _number(p["font_size"]),
                          p.get("font_family", "SimHei,Microsoft YaHei"),
                          p["weight"], p["style"], p["anchor"],
                          _number(p["max_width"]) if "max_width" in p else None)
        else:
            path = _symbol(kind, _number(p["size" if kind == "tri" else "radius"]))
    return _Glyph(x, y, path, pen, brush, kind)


class _Scene:
    """为本地生成的场景先建横向索引，按视口构造矢量路径。"""

    def __init__(self, manifest, scene, *, lazy=False):
        if manifest["schema_version"] != 1 or scene["schema_version"] != 1:
            raise ValueError("不支持的播放器数据版本")
        self.height = _number(scene["height"])
        self.spacing = _number(scene["px_per_beat"])
        self.pad = _number(scene["pad_x"])
        if self.height <= 0 or self.spacing <= 0 or not scene["primitives"]:
            raise ValueError("节奏图为空或尺寸无效")

        timing = manifest["timing"]
        self.tempos = [(_number(t["time_sec"]), _number(t["beat"]), _number(t["bpm"]))
                       for t in timing["bpm_timeline"]]
        if not self.tempos or any(t[2] <= 0 for t in self.tempos):
            raise ValueError("BPM 时间轴无效")
        self.boundaries = [_number(v) for v in timing["measure_boundaries"]]
        self.meters = [(_number(m["start_beat"]), str(m["signature"]))
                       for m in timing["meter_sections"]] or [(0, "4/4")]
        self.events = timing.get("rhythm_events", [])
        self.sweeps = [sec * 1000 for sec, _, marked in self.events if marked]
        self.changes = []
        self._change_directions = []
        for prev, current in zip(self.tempos, self.tempos[1:]):
            if current[2] != prev[2]:
                self.changes.append(round(current[0] * 1000, 6))
                self._change_directions.append(1 if current[2] > prev[2] else -1)

        self.glyphs: list[_Glyph | dict] = []
        # 桌面长条为单行，按绘制顺序每个节奏点恰好有一个外环。保留原记录，
        # 即使图块已经把字典转换成 Qt 路径，也能只替换选中位置的笔色。
        self._rings = []
        spans = []
        self.max_span = 0
        self.backgrounds = []
        labels = []
        self.center_y = self.height * 23 / 60
        for record in sorted(scene["primitives"], key=lambda p: p["order"]):
            kind = record["type"]
            if kind == "rect" and record["x"] == 0 and record["width"] >= scene["width"]:
                # 整行底色延伸至视口边缘，起始和结束处不会露出空白。
                g = _glyph(record)
                if g.y == 0:
                    self.center_y = record["height"] / 2
                self.backgrounds.append((g.y, record["height"], g.brush))
                continue
            if (kind == "text" and record["y"] > 2 * self.center_y
                    and record["anchor"] == "middle"):
                labels.append(record["x"])
            if lazy:
                # 仅用于工作线程刚生成的数据。文字按最大字宽预留，line.x1 为起点。
                if kind == "text":
                    margin = record["font_size"] * (len(record["text"]) + 1)
                    left, right = record["x"] - margin, record["x"] + margin
                elif kind == "line":
                    margin = record["stroke_width"] + 2
                    left = min(record["x1"], record["x2"]) - margin
                    right = max(record["x1"], record["x2"]) + margin
                else:
                    left, right = record["x0"] - 2, record["x1"] + 2
                if kind in ("ring", "diamond_ring"):
                    self._rings.append((len(self.glyphs), record))
                self.glyphs.append(record)
            else:
                # 外部文件仍在加载时完整校验，不能让无效数据进入绘制回调。
                g = _glyph(record)
                box = g.path.boundingRect()
                margin = g.pen.widthF() + 2
                if kind == "text" and g.y > 2 * self.center_y:
                    # 预览时值文字最多额外放大 50%，跨分块的字形两侧都须入索引。
                    margin += box.width() * .25
                left = g.x + box.left() - margin
                right = g.x + box.right() + margin
                self.glyphs.append(g)
            self.max_span = max(self.max_span, right - left)
            spans.append((left, right, len(self.glyphs) - 1))
        self.spans = sorted(spans)
        self.starts = [s[0] for s in self.spans]
        # 时值标签可利用白底留白放大，左右各给相邻标签留出半个间距。
        labels.sort()
        self.label_space = {
            x: .85 * min(x - prev, nxt - x)
            for prev, x, nxt in zip([-math.inf] + labels, labels, labels[1:] + [math.inf])
        }

    def with_sweeps(self, marked: frozenset[float]):
        """复用布局和已绘制的图元，返回独立的事件、跳转索引和外环列表。"""
        from ..visualize import BREAK_RING_COLOR, event_ring_color

        if len(self.events) != len(self._rings):
            return None
        scene = copy(self)
        scene.glyphs = self.glyphs.copy()
        scene.events, scene.sweeps = [], []
        for (sec, beat, old), (index, ring) in zip(self.events, self._rings):
            active = beat_key(beat) in marked
            scene.events.append((sec, beat, active))
            if active:
                scene.sweeps.append(sec * 1000)
            if active != old:
                if abs((ring["x"] - self.pad) / self.spacing - beat) > .001:
                    return None
                color = event_ring_color(ring["stroke"] == BREAK_RING_COLOR, active)
                scene.glyphs[index] = {**ring, "stroke": color}
        return scene

    def visible(self, left, right, *, cache=True):
        # 先二分，再按导出器的绘制顺序恢复图层，避免网格盖住音符。
        start = bisect_left(self.starts, left - self.max_span)
        end = bisect_right(self.starts, right)
        indices = sorted(i for _, x2, i in self.spans[start:end] if x2 >= left)
        for i in indices:
            item = self.glyphs[i]
            if isinstance(item, dict):
                item = _glyph(item)
                if cache:
                    self.glyphs[i] = item
            yield item

    def paint_tile(self, painter: QPainter, x, width, height, zoom, *, fit_labels=False,
                   cache_glyphs=True):
        """按同一比例和图层顺序绘制区间。"""
        scale = height / self.height
        size = min(zoom, 1.0)
        left = x / (scale * zoom)
        right = left + width / (scale * zoom)
        painter.save()
        painter.scale(scale, scale)
        for y, h, brush in self.backgrounds:
            painter.fillRect(QRectF(0, y, width / scale, h), brush)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        glyphs = self.visible(left, right, cache=cache_glyphs)
        for g in glyphs:
            painter.save()
            painter.translate((g.x - left) * zoom, g.y)
            if g.kind in ("rect", "line"):
                painter.scale(zoom, 1)
            # 只有单行时值可利用白底留白放大，不能侵入另一行或次数标记。
            elif (fit_labels and zoom < 1 and g.kind == "text"
                  and g.y == self.center_y + self.height / 2):
                space = self.label_space.get(g.x, 0)
                fit = min(1.5, space / max(1., g.path.boundingRect().width()))
                text_size = min(1., zoom * max(1., fit))
                painter.scale(text_size, text_size)
            else:
                painter.scale(size, size)
            painter.setPen(g.pen)
            painter.setBrush(g.brush)
            painter.drawPath(g.path)
            painter.restore()
        painter.restore()

    def state(self, position_ms):
        seconds = position_ms / 1000
        # BPM 时间线保留九位小数。按相同精度比较，避免 640 / 60 这样的
        # 循环小数在恰好变速时把读数推迟一帧。
        index = bisect_right(self.tempos, round(seconds, 9), key=lambda t: t[0]) - 1
        start, beat, bpm = self.tempos[max(0, index)]
        # 前导视频期间保持第一拍，最后一小节之后不再增加编号。
        beat += max(0.0, seconds - start) * bpm / 60
        measure = max(1, bisect_right(self.boundaries, beat + 1e-6))
        section = bisect_right(self.meters, beat + 1e-6, key=lambda m: m[0]) - 1
        return beat, bpm, measure, self.meters[max(0, section)][1]

    def tempo_pulse(self, position_ms) -> _TempoPulse | None:
        """只取谱面时间之前最近的变速点，暂停和跳转均可复现。"""
        if not self.changes:
            return None
        # 和 state 一样按纳秒比较，避免循环小数让特效比读数晚一帧。
        ms = round(position_ms, 6)
        index = bisect_right(self.changes, ms) - 1
        if index >= 0:
            elapsed = round(ms - self.changes[index], 6)
            if elapsed < _PULSE_MS:
                return _TempoPulse(self._change_directions[index], elapsed)
        return None

    def measure_time(self, measure):
        if not 1 <= measure <= len(self.boundaries):
            return -1.
        beat = self.boundaries[measure - 1]
        index = bisect_right(self.tempos, beat, key=lambda t: t[1]) - 1
        start, anchor, bpm = self.tempos[max(0, index)]
        return (start + (beat - anchor) * 60 / bpm) * 1000


# 每段用独立的 Qt Quick 纹理。边缘留相同的重叠内容，避免非整数滑动时
# 双线性采样在相邻纹理之间露出缝隙。
_TILE_WIDTH = 512
_BLEED = 4
_TILE_EXTENT = _TILE_WIDTH + 2 * _BLEED


def _raster_tile(scene, index, height, zoom, dpr):
    """只在独立的 QImage 上画下一块，不从工作线程访问 Qt Quick 对象。"""
    size = QSizeF(_TILE_EXTENT * dpr, height * dpr).toSize()
    image = QImage(size, QImage.Format_RGB32)
    image.fill(QColor("#10151e"))
    with QPainter(image) as painter:
        # QQuickPaintedItem 将宽高分别取整到物理像素，非整数缩放下两轴比例可能不同。
        painter.scale(size.width() / _TILE_EXTENT, size.height() / height)
        # 预绘可能与跳转后的同步绘制重叠，只读共享的场景和字形缓存。
        scene.paint_tile(painter, index * _TILE_WIDTH - _BLEED, _TILE_EXTENT, height, zoom,
                         fit_labels=True, cache_glyphs=False)
    return image


class _StripTile(QQuickPaintedItem):
    """只在进入下一段、切谱或调整比例时提交新的图像。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.scene = None
        self.zoom = 1.0
        self._image = None
        self.setWidth(_TILE_EXTENT)
        self.setSmooth(True)
        self.setFillColor(QColor("#10151e"))
        self.setOpaquePainting(True)

    def place(self, scene, index, height, zoom, image=None):
        x = index * _TILE_WIDTH - _BLEED
        if (self.scene is scene and self.x() == x and self.height() == height
                and self.zoom == zoom):
            return
        self.scene, self.zoom = scene, zoom
        self._image = image
        self.setX(x)
        self.setHeight(height)
        self.update()

    def paint(self, painter: QPainter):
        if self.scene is not None and self.height() > 0:
            image, self._image = self._image, None
            if image is not None:
                bounds = self.boundingRect()
                if painter.deviceTransform().mapRect(bounds).size().toSize() == image.size():
                    painter.drawImage(bounds, image)
                    return
            self.scene.paint_tile(painter, self.x(), self.width(), self.height(), self.zoom,
                                  fit_labels=True)


class _StripLayout:
    """判定点、BPM 底板和节奏条的滚动坐标。"""

    def __init__(self, scene, width, height, zoom=None, compact=False):
        self.compact = compact
        self.scale = height / _STRIP_HEIGHT
        self.marker = width * (.20 if compact else .168)
        # 播放时拍距和外径只由轨道高度决定，变速只推进谱面时钟。
        self.zoom = 1. if zoom is None else zoom
        self.scale_x = height / scene.height * self.zoom
        self.point = QPointF(self.marker / self.scale, scene.center_y * _STRIP_HEIGHT / scene.height)
        self.radius = _MARKER_DIAMETER * min(self.zoom, 1.0) / 2
        self.plate_width = _PLATE_WIDTH * self.scale
        if zoom is None:
            # 尽量保留判定圈左边刚经过的一个十六分音符，窄窗口也不能盖住判定圈。
            self.plate_width = min(self.plate_width, width * (.16 if compact else .105),
                                   max(0., self.marker - self.radius * self.scale - 6))
        margin = _HALO_REACH if scene.changes else 2
        self.readout_width = math.ceil(max(self.plate_width, self.marker + (self.radius + margin) * self.scale))

    def offset(self, scene, beat):
        return (scene.pad + beat * scene.spacing) * self.scale_x - self.marker

    def paint_readout(self, painter: QPainter, bpm, pulse=None):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(self.scale, self.scale)
        if pulse:
            _draw_halo(painter, self.point, self.radius, pulse)
        if self.plate_width > 0:
            _draw_plate(painter, bpm, self.compact, self.plate_width / self.scale, pulse)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 184), 1))
        painter.drawEllipse(self.point, self.radius + .5, self.radius + .5)
        stroke = min(2., self.radius * .2)
        painter.setPen(QPen(Qt.white, stroke))
        painter.drawEllipse(self.point, self.radius - stroke / 2, self.radius - stroke / 2)
        painter.restore()


class _Readout(QQuickPaintedItem):
    """固定在视口上的 BPM 底板和定位圆，独立于滚动内容。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.bpm = 0.
        self.pulse = None
        self.layout = None

    def paint(self, painter: QPainter):
        if self.layout:
            self.layout.paint_readout(painter, self.bpm, self.pulse)


class RhythmStrip(QQuickItem):
    manifestPathChanged = Signal()
    positionMsChanged = Signal()
    timingChanged = Signal()
    prefetchChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._path = self._error = ""
        self._scene = None
        self._position = self._beat = 0.0
        self._timing = (0.0, 0, "")
        self.setImplicitHeight(_STRIP_HEIGHT)
        self.setClip(True)
        self._content = QQuickItem(self)
        self._tiles: list[_StripTile] = []
        self._first_tile = None
        self._prefetch = False
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="strip")
        self.destroyed.connect(self._worker.shutdown)
        self._next_tile: Future[QImage] | None = None
        self._readout = _Readout(self)
        self.widthChanged.connect(self._layout)
        self.heightChanged.connect(self._layout)

    ready = Property(bool, lambda self: self._scene is not None, notify=manifestPathChanged)
    error = Property(str, lambda self: self._error, notify=manifestPathChanged)
    bpm = Property(float, lambda self: self._timing[0], notify=timingChanged)
    measure = Property(int, lambda self: self._timing[1], notify=timingChanged)
    signature = Property(str, lambda self: self._timing[2], notify=timingChanged)

    @Property(bool, notify=prefetchChanged)
    def prefetch(self):
        return self._prefetch

    @prefetch.setter
    def prefetch(self, value):
        if value != self._prefetch:
            self._prefetch = value
            if not value:
                self._discard_next()
            self.prefetchChanged.emit()

    def _discard_next(self):
        if self._next_tile is not None:
            self._next_tile.cancel()
            self._next_tile = None

    @Slot(float, result=int)
    def defaultHeight(self, window_height):
        return default_height(window_height)

    @Slot(float, result=int)
    def measureAt(self, position_ms):
        """查询谱面时间对应的小节，不移动播放指针。"""
        return self._scene.state(position_ms)[2] if self._scene else 0

    @Slot(int, result=float)
    def measureTime(self, measure):
        return self._scene.measure_time(measure) if self._scene else -1.

    @Slot(str, int, result=float)
    def nearbyTime(self, kind, direction):
        """返回相邻目标的谱面毫秒时间，忽略当前点的毫秒取整误差。"""
        if not self._scene:
            return -1.
        points = self._scene.sweeps if kind == "sweep" else self._scene.changes
        index = (bisect_right(points, self._position + 1.) if direction > 0
                 else bisect_left(points, self._position - 1.) - 1)
        return points[index] if 0 <= index < len(points) else -1.

    @Slot(float, float, result="QVariantMap")
    def eventAt(self, x, y):
        """在缩放、变速及滚动后的实际圆点附近命中，不响应底部时值和 BPM 底板。"""
        scene, layout = self._scene, self._readout.layout
        if not scene or not scene.events or not layout or x < layout.plate_width:
            return {}
        unit = scene.spacing * layout.scale_x
        target = self._beat + (x - layout.marker) / unit
        i = bisect_left(scene.events, target, key=lambda e: e[1])
        index = min(range(max(0, i - 1), min(i + 1, len(scene.events))),
                    key=lambda n: abs(scene.events[n][1] - target))
        sec, beat, marked = scene.events[index]
        radius = layout.radius * layout.scale + 3
        if math.hypot((beat - target) * unit, y - layout.point.y() * layout.scale) > radius:
            return {}
        return {"index": index, "seconds": sec, "marked": marked}

    @Property(str, notify=manifestPathChanged)
    def manifestPath(self):
        return self._path

    @manifestPath.setter
    def manifestPath(self, value):
        self._load(value, {}, {})

    @Slot(object, object)
    def set_scene(self, manifest: dict, scene: dict | _Scene):
        """在 GUI 线程接收后台直接生成的场景，传入两个空字典即可清空。"""
        self._load("", manifest, scene)

    def _load(self, path, manifest, scene):
        self._path = path
        self._scene = None
        self._error = ""
        try:
            if path:
                source = Path(path)
                manifest = json.loads(source.read_text(encoding="utf-8"))
                scene_path = source.parent / manifest["scene"]["path"]
                scene = json.loads(scene_path.read_text(encoding="utf-8"))
            if path or manifest or scene:
                self._scene = scene if isinstance(scene, _Scene) else _Scene(manifest, scene)
        except (OSError, LookupError, ValueError, TypeError, AttributeError,
                OverflowError, RecursionError) as exc:
            self._error = f"无法加载节奏图：{exc}"
        self._layout()
        self._sync()
        self.manifestPathChanged.emit()

    @Property(float, notify=positionMsChanged)
    def positionMs(self):
        return self._position

    @positionMs.setter
    def positionMs(self, value):
        if math.isfinite(value) and self._position != value:
            self._position = value
            self._sync()
            self.positionMsChanged.emit()

    def _sync(self):
        state = self._scene.state(self._position) if self._scene else (0.0, 0.0, 0, "")
        self._beat = state[0]
        if self._timing != state[1:]:
            self._timing = state[1:]
            self.timingChanged.emit()
        pulse = self._scene.tempo_pulse(self._position) if self._scene else None
        if self._readout.bpm != state[1] or self._readout.pulse != pulse:
            self._readout.bpm = state[1]
            self._readout.pulse = pulse
            self._readout.update()
        self._scroll()

    @Slot()
    def _layout(self):
        width, height = self.width(), self.height()
        scene = self._scene
        self._discard_next()
        self._first_tile = None
        if not scene or width <= 0 or height <= 0:
            self._content.setVisible(False)
            self._readout.setVisible(False)
            self._readout.layout = None
            for tile in self._tiles:
                tile.scene = None
                tile._image = None
            return
        self._content.setVisible(True)
        self._readout.setVisible(True)
        count = math.ceil(width / _TILE_WIDTH) + 3
        while len(self._tiles) < count:
            self._tiles.append(_StripTile(self._content))
        while len(self._tiles) > count:
            self._tiles.pop().deleteLater()

        window = self.window()
        compact = width <= 700 or (window is not None and window.height() <= 620)
        plate = self._readout
        plate.layout = _StripLayout(scene, width, height, compact=compact)
        plate.setWidth(plate.layout.readout_width)
        plate.setHeight(height)
        plate.update()
        self._scroll()

    def _scroll(self):
        scene = self._scene
        if not scene or self._readout.layout is None:
            return
        layout = self._readout.layout
        offset = layout.offset(scene, self._beat)
        # 普通帧只平移一个父节点。跨段后按编号循环使用纹理，跳转时直接定位。
        self._content.setX(-offset)
        first = math.floor(offset / _TILE_WIDTH) - 1
        count = len(self._tiles)
        if self._first_tile == first:
            # 跨段、跳转和调整尺寸后的下一帧再准备右侧一块，避免与本帧上传纹理争用。
            if self._prefetch and self._next_tile is None and self.window():
                self._next_tile = self._worker.submit(
                    _raster_tile, scene, first + count, self.height(), layout.zoom,
                    self.window().effectiveDevicePixelRatio())
            return
        image = None
        pending = self._next_tile
        # 预绘只对应紧接着的右侧图块。跳转或画面尚未完成时沿用同步绘制，绝不等工作线程。
        if (pending is not None and self._first_tile == first - 1
                and pending.done() and not pending.cancelled() and pending.exception() is None):
            image = pending.result()
        self._discard_next()
        self._first_tile = first
        for index in range(first, first + count):
            self._tiles[index % count].place(scene, index, self.height(), layout.zoom,
                                             image if index == first + count - 1 else None)
