"""播放器使用的轨道高度，单位为窗口逻辑像素。"""

import math

HEIGHT_RATIO = .18
MAX_BASE_HEIGHT = 162


def default_height(window_height: float) -> int:
    return max(1, min(MAX_BASE_HEIGHT, math.floor(window_height * HEIGHT_RATIO + .5)))
