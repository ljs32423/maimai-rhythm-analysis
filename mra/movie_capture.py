"""从桌面播放器自己的实时预览窗口取帧，按音轨时间选帧。"""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
import time

from PySide6.QtGui import QImage

from .desktop.viewer_clock import STAMP_HEIGHT, STAMP_TOP, STAMP_WIDTH, clock_ms
from .desktop.viewer_session import HEARTBEAT_MS, ViewerSession
from .render_preview import DEFAULT_TAP_SPEED


def _regulate_playback(session, pending, stopped):
    """编码进程阻塞写管道时也要能暂停预览，避免录制队列在两次取帧之间溢出。"""
    playing = False
    last_check = time.monotonic()
    while not stopped.is_set():
        depth = pending.qsize()
        if playing and depth >= 12:
            session.pause()
            playing = False
        elif not playing and depth <= 2:
            session.resume()
            playing = True
        if time.monotonic() - last_check >= HEARTBEAT_MS / 1000:
            session.keep_alive()
            last_check = time.monotonic()
        stopped.wait(.02)


def _samples(session: ViewerSession, hwnd: int, side: int):
    """只采集本任务启动的窗口。缩放后交给编码线程，队列不会随曲长增长。"""
    if not hwnd or not session.alive():
        raise RuntimeError("未找到实时预览窗口")
    try:
        import cv2
        from windows_capture import WindowsCapture
    except ImportError as exc:
        raise RuntimeError("缺少 Windows 窗口采集组件，请安装项目依赖或使用完整发行包。") from exc

    # 不按窗口标题搜索，避免捕获其他窗口。鼠标、弹窗和系统音频均不参与录制。
    capture = WindowsCapture(window_hwnd=hwnd, cursor_capture=False)
    pending = Queue(maxsize=32)
    last_ms = -1.
    error = ""

    @capture.event
    def on_frame_arrived(frame, control):
        nonlocal last_ms, error
        try:
            if (frame.width, frame.height) != (1080, 1080):
                raise RuntimeError("预览窗口分辨率发生变化，请重新导出")
            pixels = frame.frame_buffer
            # 这里直接用本帧时码，消除捕获延迟、音频缓冲和渲染帧率差异。
            stamp = pixels[STAMP_TOP:STAMP_TOP + STAMP_HEIGHT, :STAMP_WIDTH].copy()
            ms = clock_ms(QImage(stamp.data, STAMP_WIDTH, STAMP_HEIGHT,
                                 stamp.strides[0], QImage.Format_RGB32))
            if ms is None or ms <= last_ms:
                return
            last_ms = ms
            image = cv2.resize(pixels, (side, side), interpolation=cv2.INTER_AREA)
            pending.put_nowait((ms / 1000, image))
        except Full:
            error = "视频编码速度过慢，无法连续录制"
        except Exception as exc:
            error = str(exc) or "无法读取实时预览画面"
        if error:
            control.stop()

    @capture.event
    def on_closed():
        nonlocal error
        error = error or "实时预览窗口已关闭"

    stopped = Event()

    def regulate():
        nonlocal error
        try:
            _regulate_playback(session, pending, stopped)
        except Exception as exc:
            error = str(exc) or "无法控制实时预览"

    controller = Thread(target=regulate, name="movie-playback")
    stream = capture.start_free_threaded()
    try:
        while True:
            if error:
                raise RuntimeError(error)
            try:
                yield pending.get(timeout=5)
            except Empty:
                raise RuntimeError(error or "未收到带时码的预览画面，请确认 Windows 支持窗口捕获") from None
            # 首帧写入后再开始播放。整个采集阶段只有控制线程操作预览会话。
            if controller.ident is None:
                controller.start()
    finally:
        stopped.set()
        if controller.ident is not None:
            controller.join()
        stream.stop()


def _resample(samples, frames: int, fps: int):
    """选择时间最近的预览帧，保持恒定输出帧率，不累计重复帧或丢帧的误差。"""
    after = before = next(samples)
    for index in range(frames):
        target = index / fps
        while after[0] < target:
            before, after = after, next(samples)
        nearest = before if target - before[0] < after[0] - target else after
        if abs(nearest[0] - target) > .15:
            raise RuntimeError(f"实时预览在 {target:.2f} 秒附近缺少连续画面，请重新导出")
        yield nearest[1]


def live_frames(song_dir: Path, difficulty: int, frames: int, fps: int, side: int):
    """沿用桌面版的静音实时播放，音轨由原曲和谱面键音单独提供。"""
    with closing(ViewerSession(Event())) as session:
        hwnd = session.start()
        session.play(song_dir, difficulty, 0., 1., DEFAULT_TAP_SPEED, 0., False, paused=True)
        with closing(_samples(session, hwnd, side)) as samples:
            yield from _resample(samples, frames, fps)
