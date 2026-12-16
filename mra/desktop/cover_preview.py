"""手动选择封面起点。只在打开选段窗口和调整起点时绘制。"""
from __future__ import annotations

from bisect import bisect_right
import math

from PySide6.QtCore import Property, Signal, Slot
from PySide6.QtGui import QImage, QPainter
from PySide6.QtQuick import QQuickPaintedItem

from ..meter import EPSILON
from ..movie_strip import cover_strip_image
from ..rhythm_complexity import WINDOW_BEATS, most_complex_window, nearest_event_index
from .strip import _Scene


class CoverStripPreview(QQuickPaintedItem):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = None
        self._auto_index = None
        self._selection = {}
        self._image = QImage()

    selection = Property("QVariantMap", lambda self: self._selection, notify=changed)

    @Slot(object, object)
    def set_scene(self, manifest, scene):
        self._scene = scene if isinstance(scene, _Scene) else None
        self._auto_index = None
        if self._selection:
            self._selection = {}
            self._image = QImage()
            self.changed.emit()
            self.update()

    @Slot(result=bool)
    def automatic(self):
        if not self._scene or not self._scene.events:
            return False
        if self._auto_index is None:
            window = most_complex_window(self._scene.events, self._scene.meters)
            self._auto_index = nearest_event_index(self._scene.events, window.start_seconds)
        return self.select(self._auto_index)

    @Slot(float, result=bool)
    def seek(self, seconds):
        if not self._scene or not math.isfinite(seconds):
            return False
        return self.select(nearest_event_index(self._scene.events, seconds))

    @Slot(int, result=bool)
    def select(self, index):
        scene = self._scene
        if not scene or not 0 <= index < len(scene.events):
            return False
        if index == self._selection.get("index"):
            return True
        events = scene.events
        seconds, beat, _ = events[index]
        end = bisect_right(events, beat + WINDOW_BEATS + EPSILON, lo=index, key=lambda e: e[1])
        self._image = cover_strip_image(scene, seconds)
        self._selection = dict(index=index, seconds=seconds, measure=scene.state(seconds * 1000)[2],
                               hits=end - index, count=len(events), first=events[0][0], last=events[-1][0])
        self.changed.emit()
        self.update()
        return True

    def paint(self, painter: QPainter):
        if not self._image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.boundingRect(), self._image)
