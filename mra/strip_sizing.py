"""桌面播放页、网页和直录使用的轨道高度，单位为窗口逻辑像素。"""

import math

HEIGHT_RATIO = .18
MAX_BASE_HEIGHT = 162


def default_height(window_height: float) -> int:
    return max(1, min(MAX_BASE_HEIGHT, math.floor(window_height * HEIGHT_RATIO + .5)))


def export_height(window_height: int, zoom: float) -> int:
    """在全屏逻辑高度下预告 Player.qml 的轨道高度，包括控制区的最小留白。"""
    if not math.isfinite(zoom) or not .5 <= zoom <= 2:
        raise ValueError("轨道高度比例应在 50% 到 200% 之间")
    base = default_height(window_height)
    limit = max(math.ceil(base / 2), min(base * 2, window_height - 520))
    return min(limit, math.floor(base * zoom + .5))
