"""按视频时间戳离屏合成滚动节奏条，向 FFmpeg 提供独立的 BGRA 帧。"""
from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

from .desktop.strip import _BLEED, _TILE_WIDTH, _Scene, _StripLayout


class MovieStrip:
    """复用桌面矢量布局。只缓存当前窗口覆盖的图块和一个 BPM 读数。"""

    def __init__(self, manifest: dict, scene: dict, width: int, height: int, zoom: float | None = None):
        if width <= 0 or height <= 0 or (zoom is not None and (not math.isfinite(zoom) or zoom <= 0)):
            raise ValueError("节奏条尺寸或缩放无效")
        if not isinstance(QGuiApplication.instance(), QGuiApplication):
            raise RuntimeError("导出节奏条前需要创建 QGuiApplication")
        self._scene = _Scene(manifest, scene)
        # 成片始终按原速播放，使用与桌面 1× 预览相同的最高 BPM、判定圈和预读限制。
        # 显式指定横向 zoom 的旧调用方仍可绘制固定比例的离屏图块。
        self._layout = _StripLayout(self._scene, width, height, zoom or 1., compact=False,
                                    playback_rate=1. if zoom is None else None)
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
