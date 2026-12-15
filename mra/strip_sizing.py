"""分析页的节奏条尺寸与预读目标。单位为窗口逻辑像素和实际播放秒数。"""

# 窄窗口给音符留出预读距离，宽窗口也不超过原版 200 BPM、1 倍速的滚速。
# 原版每拍 108 个源像素，显示比例 1.8，故上限为 648 个逻辑像素/秒。
READ_AHEAD_SECONDS = 1.8
MAX_SCROLL_SPEED = 648
HEIGHT_RATIO = .18
MAX_BASE_HEIGHT = 162


def preview_zoom(available_width: float, pixels_per_beat: float, peak_bpm: float,
                 playback_rate: float) -> float:
    """返回相对轨道高度的等比缩放，同一谱面的所有变速段共用一个拍距。"""
    speed = min(MAX_SCROLL_SPEED, available_width / READ_AHEAD_SECONDS)
    return min(1., speed * 60 / (pixels_per_beat * peak_bpm * playback_rate))
