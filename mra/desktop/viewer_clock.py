"""MajdataViewX 6.0 的音频时钟。逐帧插值，使用左下角时码校准。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PySide6.QtGui import QImage


# v6.0 的 AudioManager 将 BASS 播放缓冲设为 40 ms。它消耗的是实际时间，
# 应在乘倍速之前扣除，且不能让刚恢复的节奏条退到暂停点之前。
_BUFFER_SECONDS = .040
# 1080×1080 预览客户区中的时码矩形。暂停校时和直录必须读取同一块区域。
STAMP_TOP, STAMP_WIDTH, STAMP_HEIGHT = 996, 200, 27


@dataclass(frozen=True)
class ViewerClock:
    ms: float
    start: float = 0.
    rate: float = 0.
    correction_ms: float = 0.

    def at(self, now: float) -> float:
        elapsed = max(0., now - self.start) * self.rate * 1000
        # 最多以 ±10% 的速度消化偏差，不能倒退或在同一帧瞬移。
        limit = elapsed * .1
        return self.ms + elapsed + min(limit, max(-limit, self.correction_ms))

    def play(self, now: float, rate: float) -> ViewerClock:
        return ViewerClock(self.ms, now + _BUFFER_SECONDS, rate)

    def pause(self, now: float, measured_ms: float | None) -> ViewerClock:
        estimate = self.at(now)
        # 忽略尚未刷新的旧画面或不可信的读数，保留本地时钟。
        if (measured_ms is None or measured_ms < self.ms - 1
                or abs(measured_ms - estimate) > 500
                or (now - self.start > .1 and measured_ms <= self.ms + 1)):
            return ViewerClock(estimate)
        return ViewerClock(max(0., measured_ms))


# 按上、左上、右上、中、左下、右下、下七个笔画识别 v6 时间字体。
_DIGITS = {
    "1110111": "0", "1011101": "2", "1011011": "3",
    "0111010": "4", "1101011": "5", "1101111": "6", "1010010": "7",
    "1111111": "8", "1111011": "9",
}


def _digit(mask: np.ndarray, margin: int) -> str:
    width = mask.shape[1]
    if abs(width - 11) <= margin:  # 1 是唯一窄体数字
        stem = mask[6:, width - 4:width - 1]
        return "1" if stem.mean() > .9 and mask[1:4, 2:6].mean() > .65 else "?"
    if abs(width - 16) > margin:
        return "?"
    # 只采样笔画内侧，避开两侧受发光、抗锯齿影响的边缘。
    strokes = (
        mask[1:4, 6:10], mask[8:11, 2:5], mask[8:11, width - 5:width - 2],
        mask[11:16, 6:11], mask[16:19, 2:5], mask[16:19, width - 5:width - 2],
        mask[23:26, 6:10],
    )
    # 0 中间有一条斜线，不能当成 8 的横画。
    key = "".join("1" if part.mean() > .75 else "0" for part in strokes)
    if key == "1111111" and mask[11:16, 5:width - 5].mean() < .86:
        return "0"
    return _DIGITS.get(key, "?")


def clock_ms(image: QImage, *, recording: bool = False) -> float | None:
    """解析 1080 方形预览左下角的 m:ss.ffff，单位与 QML 的 clockMs 一致。"""
    if (image.width(), image.height()) != (STAMP_WIDTH, STAMP_HEIGHT):
        return None
    gray = image.convertToFormat(QImage.Format_Grayscale8)
    if gray.isNull():
        return None
    pixels = np.frombuffer(gray.constBits(), np.uint8).reshape(STAMP_HEIGHT, -1)
    # 实时录制时，谱面特效可能连续遮住时码边缘。允许一列抗锯齿误差，
    # 保留标点和秒数校验。预览暂停时沿用严格的字宽校验。
    thresholds = (155, 170, 180, 185, 195) if recording else (155, 185)
    for threshold in thresholds:
        value = _read_stamp(pixels[:, :STAMP_WIDTH] > threshold, 1 if recording else 0)
        if value is not None:
            return value
    return None


def _read_stamp(mask: np.ndarray, margin: int) -> float | None:
    edges = np.flatnonzero(np.diff(mask.any(axis=0), prepend=False, append=False))
    if len(edges) not in (18, 20):
        return None
    # 正常字符间隔为 2–5 列。画面右侧的特效可能进入空白区。
    if margin and len(edges) == 20 and edges[-2] - edges[-3] > 8:
        edges = edges[:-2]
    parts = [mask[:, a:b] for a, b in edges.reshape(-1, 2)]
    colon, point = parts[-8], parts[-5]
    if (abs(colon.shape[1] - 5) > margin or abs(point.shape[1] - 5) > margin
            or not colon[12:17].any() or point[:20].any() or not point[22:].any()):
        return None
    digits = "".join(_digit(p, margin) for p in parts[:-8] + parts[-7:-5] + parts[-4:])
    if not digits.isdigit() or int(digits[-6:-4]) >= 60:
        return None
    return int(digits[:-6]) * 60000 + int(digits[-6:]) / 10
