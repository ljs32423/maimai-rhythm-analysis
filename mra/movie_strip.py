"""绘制投稿封面所用的节奏条片段，视频直录使用桌面版 RhythmStrip。"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

from .desktop.strip import _BLEED, _TILE_WIDTH, _Scene, _StripLayout
from .meter import EPSILON
from .rhythm_complexity import WINDOW_BEATS, most_complex_window, nearest_event_index


def _excerpt_seconds(events, meters=()) -> float:
    window = most_complex_window(events, meters)
    return window.start_seconds if window else 0.


def cover_strip_image(scene: _Scene, start_seconds: float | None = None) -> QImage:
    """预览和封面共用五拍节选。指定谱面秒数时对齐最近落键，否则自动选段。"""
    if start_seconds is None:
        seconds = _excerpt_seconds(scene.events, scene.meters)
    else:
        index = nearest_event_index(scene.events, start_seconds)
        seconds = scene.events[index][0] if index >= 0 else 0.
    width, height = 1920, 192
    # 时间轴锚点保留九位小数，落键恰好在变速点时应取新 BPM。
    beat, bpm, _, _ = scene.state((seconds + 1e-9) * 1000)
    layout = _StripLayout(scene, width, height)
    # 判定圈之后留五拍和半个十六分音符，末尾正好容下最后一个圆。
    zoom = (width - layout.marker) / ((WINDOW_BEATS + .125) * scene.spacing * height / scene.height)
    layout = _StripLayout(scene, width, height, zoom)
    # 只限制落键中心的横坐标，保留首尾完整的圆圈和节奏条原有的音符大小。
    first = scene.pad + (beat - EPSILON) * scene.spacing
    last = scene.pad + (beat + WINDOW_BEATS + EPSILON) * scene.spacing
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(Qt.black)
    with QPainter(image) as painter:
        scene.paint_tile(painter, layout.offset(scene, beat), width, height, zoom, fit_labels=True,
                         note_x_range=(first, last))
        layout.paint_readout(painter, bpm)
    return image


class MovieStrip:
    """复用桌面矢量布局。只缓存当前窗口覆盖的图块和一个 BPM 读数。"""

    def __init__(self, manifest: dict, scene: dict, width: int, height: int, zoom: float | None = None):
        if width <= 0 or height <= 0 or (zoom is not None and (not math.isfinite(zoom) or zoom <= 0)):
            raise ValueError("节奏条尺寸或缩放无效")
        if not isinstance(QGuiApplication.instance(), QGuiApplication):
            raise RuntimeError("导出节奏条前需要创建 QGuiApplication")
        self._scene = _Scene(manifest, scene)
        self._layout = _StripLayout(self._scene, width, height, zoom)
        self._zoom = self._layout.zoom
        self.height = height
        self._image = QImage(width, height, QImage.Format.Format_RGB32)
        self._readout = QImage(self._layout.readout_width, height,
                               QImage.Format.Format_ARGB32_Premultiplied)
        if self._image.isNull() or self._readout.isNull():
            raise MemoryError("无法分配节奏条图像")
        self._bpm = None
        self._tiles: dict[int, QImage] = {}

    def _tile(self, index: int) -> QImage:
        tile = QImage(_TILE_WIDTH + 2 * _BLEED, self._image.height(), QImage.Format.Format_RGB32)
        tile.fill(QColor("#10151e"))
        with QPainter(tile) as painter:
            self._scene.paint_tile(painter, index * _TILE_WIDTH - _BLEED,
                                   tile.width(), tile.height(), self._zoom, fit_labels=True)
        return tile

    def state(self, chart_seconds: float) -> tuple[float, float, int, str]:
        """返回当前拍位、BPM、小节号和拍号，供画面其他区域同步显示。"""
        if not math.isfinite(chart_seconds):
            raise ValueError("无效的谱面时间")
        return self._scene.state(chart_seconds * 1000)

    def cover_frame(self, start_seconds: float | None = None) -> QImage:
        """封面用相同谱面和标记，以固定拍距绘制静态节选，不受预览滚速和轨道高度影响。"""
        return cover_strip_image(self._scene, start_seconds)

    def frame(self, chart_seconds: float) -> bytes:
        """输入已扣除视频偏移的谱面秒数。允许负值前导和任意跳转。"""
        beat, bpm, _, _ = self.state(chart_seconds)
        offset = self._layout.offset(self._scene, beat)
        left = math.floor(offset)
        first = left // _TILE_WIDTH
        last = (left + self._image.width() - 1) // _TILE_WIDTH
        self._tiles = {i: self._tiles.get(i) or self._tile(i) for i in range(first, last + 1)}
        if bpm != self._bpm:
            self._readout.fill(Qt.GlobalColor.transparent)
            with QPainter(self._readout) as painter:
                self._layout.paint_readout(painter, bpm)
            self._bpm = bpm

        with QPainter(self._image) as painter:
            # QPainter 纯平移会吸附到整数像素。混合相邻两列以保留亚像素位移，
            # 分块最右列从重叠区取样，避免接缝处重复混合。
            for index, tile in self._tiles.items():
                x = index * _TILE_WIDTH - left
                painter.drawImage(x, 0, tile, _BLEED, 0, _TILE_WIDTH, tile.height())
                if offset > left:
                    painter.setOpacity(offset - left)
                    painter.drawImage(x, 0, tile, _BLEED + 1, 0, _TILE_WIDTH, tile.height())
                    painter.setOpacity(1.0)
            painter.drawImage(0, 0, self._readout)
        # 小端平台 RGB32 的内存排列为 B,G,R,255。复制后允许编码器保留上一帧。
        return bytes(self._image.constBits())
