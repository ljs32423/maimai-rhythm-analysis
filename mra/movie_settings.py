"""桌面节奏解析视频的导出参数。独立预览仍使用 config.json 中的录制设置。"""
from __future__ import annotations

from dataclasses import dataclass

from .strip_sizing import MAX_BASE_HEIGHT, default_height, export_height


@dataclass(frozen=True)
class MovieSettings:
    width: int = 0
    height: int = 0
    fps: int = 60
    quality: str = ""
    strip_height: int = 0
    key_volume: int = 100

    def __post_init__(self):
        if type(self.width) is not int or type(self.height) is not int or (
                (self.width, self.height) != (0, 0) and (
                    not 640 <= self.width <= 7680 or not 360 <= self.height <= 4320
                    or self.width % 2 or self.height % 2)):
            raise ValueError("请使用偶数宽高，宽度 640–7680 px，高度 360–4320 px")
        if type(self.fps) is not int or not 24 <= self.fps <= 120:
            raise ValueError("帧率应为 24–120 之间的整数")
        if self.quality not in ("", "balanced", "high", "maximum"):
            raise ValueError("请选择有效的画质档位")
        if type(self.strip_height) is not int or not 0 <= self.strip_height <= MAX_BASE_HEIGHT * 2:
            raise ValueError("节奏条高度应为有效的整数像素值")
        if type(self.key_volume) is not int or not 0 <= self.key_volume <= 200:
            raise ValueError("键音音量应为 0–200% 之间的整数")

    def zoom_for(self, window_height: int, playback_zoom: float) -> float:
        """只修改录制窗口的缩放，精确保持用户指定的逻辑高度。"""
        if not self.strip_height:
            export_height(window_height, playback_zoom)
            return playback_zoom
        low, high = export_height(window_height, .5), export_height(window_height, 2)
        if not low <= self.strip_height <= high:
            raise ValueError(f"当前屏幕可用的节奏条高度为 {low}–{high} px，请修改导出设置")
        return self.strip_height / default_height(window_height)

    def output_size(self, source_size: tuple[int, int]) -> tuple[int, int]:
        if self.width:
            return self.width, self.height
        w, h = source_size
        return w + w % 2, h + h % 2
