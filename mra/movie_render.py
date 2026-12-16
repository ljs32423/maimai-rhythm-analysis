"""先生成固定步长的圆盘素材，再按原曲零点逐帧交给 F11 播放页。"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import closing, suppress
import math
from pathlib import Path
import re
import subprocess
from threading import Event
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QImage

from . import render_preview as rp
from .desktop.viewer_clock import STAMP_HEIGHT, STAMP_TOP, STAMP_WIDTH, clock_ms
from .desktop.viewer_session import ViewerSession
from .simai_parser import NoteType, parse_inote


def _with_tail(fumen: str, bpm: float, end: float) -> str:
    """v6 会在末键后停止录制。只在发送的谱面副本中给原曲尾奏留出时间。"""
    body = re.sub(r"\|\|[^\n]*", "", fumen)
    # E1–E8 是触摸音符，单独的 E 才结束谱面。
    body = re.split(r"E(?![\dhf])", body, maxsplit=1)[0].rstrip()
    if not body.endswith(","):
        body += ","
    notes, timeline, _ = parse_inote(body + "S,E", bpm)
    if not notes or notes[-1].note_type != NoteType.SWEEP_MARKER:
        raise ValueError("无法定位录制谱面的末尾")
    # 用全音符步长延长尾奏，留足低流速下的入场时间，避免额外音符进入成片。
    count = max(1, math.ceil((end + 6 - notes[-1].time_sec) * timeline[-1][1] / 240))
    return body + "{1}" + "," * count + "1,E"


def _encoded_frames(log: Path) -> int:
    """v6 的 FFmpeg 报告有逐帧编号。只读末尾，日志不可读时仍可完成录制。"""
    try:
        with log.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 8192))
            numbers = re.findall(rb"frame=\s*(\d+)", stream.read())
            return int(numbers[-1]) if numbers else 0
    except OSError:
        return 0


def _wait_for_video(session, work: Path, frames: int, fps: int, progress) -> None:
    # v6.0 先等视频编码进程成功退出，才开始写 temp.wav。此时 temp.mp4 已封口，
    # 不再等它把静音轨合并一次并自动打开资源管理器。
    wav = work / "temp.wav"
    video = work / "temp.mp4"
    lead = round(rp.RECORDING_LEAD_IN_SECONDS * fps)
    last_change = next_check = time.monotonic()
    encoded = size = 0
    log = None
    while not wav.exists():
        now = time.monotonic()
        if now >= next_check:
            QCoreApplication.processEvents()
            if not session.alive():
                raise RuntimeError("圆盘逐帧渲染时 MajdataViewX 意外退出")
            log = log or next(work.glob("ffmpeg-*.log"), None)
            current = _encoded_frames(log) if log else 0
            length = video.stat().st_size if video.exists() else 0
            if current > encoded or length > size:
                last_change = now
                encoded, size = max(current, encoded), length
            if now - last_change > 120:
                raise TimeoutError("圆盘渲染已停滞两分钟，请检查可用空间和 MajdataViewX 编码器")
            done = min(frames, max(0, encoded - lead))
            message = (f"正在逐帧渲染圆盘  {done // fps} / {math.ceil(frames / fps)} 秒"
                       if done < frames else "正在完成圆盘渲染")
            progress(.04 + .46 * done / frames, message)
            next_check = now + .5
        time.sleep(.05)


def render_disc(song_dir: Path, difficulty: int, frames: int, fps: int, *,
                work: Path, bpm: float, tap_speed: float, progress) -> Path:
    setting, load, play = rp.majdatax_record_payload(song_dir, difficulty, song_dir, None)
    setting["ViewSetting"].update(OutputFps=fps, TapSpeed=tap_speed, TouchSpeed=tap_speed)
    setting["VolumeSetting"] = dict.fromkeys(setting["VolumeSetting"], 0.)
    play["MaidataPath"] = str(work)
    play["Fumen"] = _with_tail(play["Fumen"], bpm, frames / fps - play["Offset"])
    progress(.03, "正在启动圆盘逐帧渲染")
    with closing(ViewerSession(Event())) as session:
        session.start_recording(setting, load, play)
        _wait_for_video(session, work, frames, fps, progress)
    if (work / "out.mp4").exists():
        # 极短的录制可能已合并完成。只处理本次导出的临时目录。
        with suppress(OSError, subprocess.TimeoutExpired):
            rp.close_explorer_window_for_path(work)
    return work / "temp.mp4"


def _timestamp(image):
    stamp = image[STAMP_TOP:STAMP_TOP + STAMP_HEIGHT, :STAMP_WIDTH].copy()
    return clock_ms(QImage(stamp.data, STAMP_WIDTH, STAMP_HEIGHT,
                           stamp.strides[0], QImage.Format_BGR888), recording=True)


def _origin(samples, fps: int) -> int:
    """左下角是原曲时码，已经包含引导段的影响，不能再次扣除 &first。"""
    votes = Counter()
    for index, ms in samples:
        if ms is not None:
            offset = round(ms * fps / 1000)
            if abs(ms - offset * 1000 / fps) < .5:
                votes[index - offset] += 1
    if votes:
        origin, count = votes.most_common(1)[0]
        if count >= 4 and count * 2 > sum(votes.values()):
            return origin
    raise RuntimeError("无法从圆盘时码确认歌曲零点，请检查 MajdataViewX 版本")


def disc_frames(path: Path, frames: int, fps: int):
    """顺序解码，不按墙钟取最近帧。编码器重试时从同一份素材重新读取。"""
    import cv2

    video = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    try:
        if (not video.isOpened() or (video.get(cv2.CAP_PROP_FRAME_WIDTH),
                                     video.get(cv2.CAP_PROP_FRAME_HEIGHT)) != (1080, 1080)
                or abs(video.get(cv2.CAP_PROP_FPS) - fps) > .001):
            raise RuntimeError(f"圆盘素材无效，预期 1080×1080、{fps} fps")
        # 跳过大部分引导段，再用连续时码实测起点，容许首帧被特效遮挡。
        start = round(rp.RECORDING_LEAD_IN_SECONDS * fps) - 4
        if not video.set(cv2.CAP_PROP_POS_FRAMES, start):
            raise RuntimeError("无法定位圆盘素材的引导段")
        first = deque()
        for _ in range(18):
            ok, image = video.read()
            if not ok:
                raise RuntimeError("圆盘素材缺少开头画面")
            first.append(image)
        origin = _origin(((start + i, _timestamp(image)) for i, image in enumerate(first)), fps)
        if not start <= origin < start + len(first):
            raise RuntimeError("圆盘时码不在预期的引导段内")
        if origin + frames > video.get(cv2.CAP_PROP_FRAME_COUNT):
            raise RuntimeError("圆盘素材提前结束，无法覆盖完整音轨")
        print(f"圆盘时码校验通过，跳过 {origin} 帧引导画面", flush=True)
        for _ in range(origin - start):
            first.popleft()
        for index in range(frames):
            if first:
                image = first.popleft()
            else:
                ok, image = video.read()
                if not ok:
                    raise RuntimeError(f"圆盘素材在第 {index + 1} 帧解码失败")
            yield cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
    finally:
        video.release()
