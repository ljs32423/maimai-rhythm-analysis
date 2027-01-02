"""实时预览的原曲解码、键音时序和临时音轨混合。"""
from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import subprocess

import numpy as np

from . import wavfile
from .media_tools import require_binary
from .viewer_protocol import MAJDATA_X_VOLUME
from .simai_parser import Note, NoteType


SAMPLE_RATE = 48000


def _audio_as_float(data: np.ndarray) -> np.ndarray:
    """将读取到的音频转换为 float32 双声道，单声道复制、更多声道取前两个。

    整数样本按数据类型幅度归一化，浮点样本保留原幅度；削波留给最终混音输出。
    """
    if np.issubdtype(data.dtype, np.floating):
        result = data.astype(np.float32, copy=False)
    elif data.dtype == np.uint8:
        result = (data.astype(np.float32) - 128) / 128
    else:
        info = np.iinfo(data.dtype)
        result = data.astype(np.float32) / max(abs(info.min), info.max)
    if result.ndim == 1:
        result = np.column_stack((result, result))
    elif result.shape[1] > 2:
        result = result[:, :2]
    return result


def _resample(sample: np.ndarray, rate: int, target: int) -> np.ndarray:
    """对短键音做零相位多相重采样，不引入滤波延迟，也不生成插零后的长音轨。"""
    if min(rate, target) <= 0:
        raise ValueError("音频采样率必须为正数")
    if rate == target:
        return sample
    divisor = math.gcd(rate, target)
    up, down = target // divisor, rate // divisor
    width = max(up, down)
    half = 10 * width
    # 截止频率取两个采样率中较低的奈奎斯特频率，沿用 5.0 Kaiser 窗。
    taps = np.sinc(np.arange(-half, half + 1) / width) * np.kaiser(2 * half + 1, 5.)
    taps = (taps * (up / taps.sum())).astype(np.float32)
    result = np.empty(((len(sample) * up + down - 1) // down, 2), np.float32)
    radius = (half + up - 1) // up
    # 每个声道连续存放，避免在长键音的每个滤波窗口中跨声道跳读。
    padded = np.pad(np.ascontiguousarray(sample.T), ((0, 0), (radius, radius)))
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * radius + 1, axis=1)
    taps = np.pad(taps, (up, 2 * up))
    offsets = np.arange(-radius, radius + 1) * up
    for i in range(min(up, len(result))):
        # 每隔 up 个输出点，输入中心前进 down 个采样并复用同一组系数。
        first, phase = divmod(i * down, up)
        weights = taps[up + half + phase - offsets]
        result[i::up] = np.einsum("cnw,w->nc", windows[:, first::down], weights)
    return result


def _decode_track(track: Path) -> np.ndarray:
    """从管道直接取得原曲采样，跳过封面和其它媒体流。"""
    if not track.is_file():
        raise FileNotFoundError(f"缺少原曲文件 {track}")
    result = subprocess.run(
        [require_binary("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error",
         "-i", str(track), "-map", "0:a:0", "-ac", "2", "-ar", str(SAMPLE_RATE),
         "-f", "f32le", "pipe:1"],
        capture_output=True, timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode or not result.stdout or len(result.stdout) % 8:
        reason = result.stderr.decode("utf-8", "replace").strip()[-400:]
        raise ValueError(f"无法解码原曲 {track.name} {reason}")
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2).copy()


def _sound(path: Path, playback_rate: float = 1.) -> np.ndarray:
    if not path.is_file():
        raise FileNotFoundError(f"缺少 MajdataViewX 键音 {path.name}")
    rate, data = wavfile.read(path)
    sample = _audio_as_float(data)
    # 预览中 BASS 会将整条音轨变速。仅预先反向伸缩键音波形，保持听到的
    # 音高和时长不变。事件起点仍在原曲采样坐标上，不能再乘一次倍速。
    target = round(SAMPLE_RATE * playback_rate)
    sample = _resample(sample, rate, target)
    # v6 按文件名前缀分组，例如 slide_break_start 使用 Slide 的音量。
    return sample * MAJDATA_X_VOLUME[path.stem.split("_", 1)[0].capitalize()]


def _events(notes: list[Note], first: float) -> dict[str, list[tuple[int, int | None]]]:
    """按音效列出起止采样位置。星形头已由解析器拆为独立按键。"""
    starts = defaultdict(set)
    holds = []
    for note in notes:
        if note.note_type == NoteType.SWEEP_MARKER:
            continue
        at = note.time_sec + first
        start = round(at * SAMPLE_RATE)
        end = round((at + note.duration_sec) * SAMPLE_RATE)
        if note.note_type == NoteType.SLIDE:
            segments = note.extra.get("segments", ())
            wait = next((s["wait"] for s in segments if s["dur"]), 0.)
            name = "slide_break_start" if note.is_break else "slide"
            starts[name].add(round((at + wait) * SAMPLE_RATE))
            if note.is_break:
                starts["slide_break_slide"].add(end)
                starts["break"].add(end)
            continue

        starts["answer"].add(start)
        if note.note_type == NoteType.TOUCH_HOLD:
            holds.append((start, end))
            starts["answer"].add(end)
            starts["touch_hanabi" if note.is_firework else "touch"].add(end)
        elif note.note_type == NoteType.TOUCH:
            starts["touch_hanabi" if note.is_firework else "touch"].add(start)
        else:
            if note.is_break:
                starts["break_tap"].add(start)
                starts["break"].add(start)
            if note.is_ex:
                starts["tap_ex"].add(start)
            elif not note.is_break:
                starts["tap_perfect"].add(start)
            if note.note_type == NoteType.HOLD:
                starts["answer"].add(end)
                starts["tap_perfect"].add(end)

    events = {}
    for name, times in starts.items():
        # 同种键音再次触发时从头播放。v6 将相隔不超过 1 ms 的应答音合并。
        ordered = []
        for t in sorted(times):
            if name == "answer" and ordered and t - ordered[-1] <= SAMPLE_RATE // 1000:
                continue
            ordered.append(t)
        events[name] = list(zip(ordered, ordered[1:] + [None]))
    if holds:
        # 多个触摸长按共用一条持续音，直到最后一个松开。
        intervals = []
        for start, end in sorted(holds):
            if intervals and start <= intervals[-1][1]:
                previous, stop = intervals[-1]
                intervals[-1] = (previous, max(end, stop))
            else:
                intervals.append((start, end))
        events["touch_Hold_riser"] = intervals
    return events


def _add_keys(mixed: np.ndarray, notes: list[Note], first: float, sfx: Path,
              key_volume: int, playback_rate: float) -> None:
    events = _events(notes, first) if key_volume else {}
    for name, intervals in events.items():
        sample = _sound(sfx / f"{name}.wav", playback_rate)
        sample *= key_volume / 100
        for start, stop in intervals:
            # 负 &first 可能让音效跨过原曲零点，只截去零点前的部分。
            left = max(0, start)
            right = min(len(mixed), start + len(sample), stop if stop is not None else len(mixed))
            if right > left:
                mixed[left:right] += sample[left - start:right - start]


def preview_audio(track: np.ndarray, notes: list[Note], first: float, sfx: Path,
                  output: Path, rate: float) -> None:
    """桌面练习可随时切回原曲。保留原曲电平，只对叠加后的大峰值做双声道软限幅。"""
    mixed = track.copy()
    _add_keys(mixed, notes, first, sfx, 100, rate)
    peak = np.maximum(np.abs(mixed[:, 0]), np.abs(mixed[:, 1]))
    loud = np.flatnonzero(peak > .9)
    high = peak[loud]
    mixed[loud] *= ((.9 + .1 * np.tanh((high - .9) * 10)) / high)[:, None]
    mixed *= 32767
    np.rint(mixed, out=mixed)
    wavfile.write(output, SAMPLE_RATE, mixed.astype(np.int16))
