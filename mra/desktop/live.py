"""用独立的 MajdataViewX 会话播放谱面，Qt 只负责布局、控制和节奏条。"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import time
from urllib.parse import quote

from PySide6.QtCore import QObject, Property, QPointF, QTimer, Signal, Slot
from PySide6.QtQuick import QQuickItem

from ..web_app import _safe_song
from .thumbnail import Thumbnail
from .viewer_clock import ViewerClock
from .viewer_session import HEARTBEAT_MS, ViewerSession


class LiveViewer(QObject):
    changed = Signal()
    preparing = Signal(str)
    warning = Signal(str)
    _result = Signal(int, str, object, object, str)

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self._root = root
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="majdata")
        self._abort = Event()
        self._session = None
        self._viewport = None
        self._thumbnail = Thumbnail()
        self._source = 0
        self._revision = 0
        self._key = self._error = ""
        self._difficulty = 0
        self._clock = ViewerClock(0.)
        self._frame_times: deque[float] = deque(maxlen=64)
        self._shown_time = 0.
        self._rate, self._speed = 1.0, 7.5
        self._volume, self._keys = .7, True
        self._busy = self._playing = self._closed = False
        self._result.connect(self._finish)
        self._watch = QTimer(self, interval=500)
        self._watch.timeout.connect(self._refresh)
        self._heartbeat = QTimer(self, interval=HEARTBEAT_MS)
        self._heartbeat.timeout.connect(self._keep_alive)
        self._mixer = QTimer(self, interval=100, singleShot=True)
        self._mixer.timeout.connect(self._mix)
        self._seek_timer = QTimer(self, interval=70, singleShot=True)
        self._seek_timer.timeout.connect(lambda: self._submit("load"))
        self._last_seek = 0.

    playing = Property(bool, lambda self: self._playing, notify=changed)
    busy = Property(bool, lambda self: self._busy, notify=changed)
    ready = Property(bool, lambda self: bool(self._source), notify=changed)
    error = Property(str, lambda self: self._error, notify=changed)

    def attach(self, item: QQuickItem):
        self._viewport = item
        for signal in (item.visibleChanged, item.widthChanged, item.heightChanged,
                       item.xChanged, item.yChanged, item.window().screenChanged,
                       item.window().widthChanged, item.window().heightChanged,
                       item.window().visibleChanged):
            signal.connect(self._refresh)

    @Slot()
    def _refresh(self):
        item = self._viewport
        if self._closed or not self._source or item is None:
            return
        if not self._session.alive() and not self._busy:
            self._fail("MajdataViewX 已退出")
            return
        win = item.window()
        if not win or not win.isVisible() or not item.isVisible():
            self._thumbnail.hide()
            return
        point = item.mapToScene(QPointF())
        scale = win.devicePixelRatio()
        rect = (point.x(), point.y(), item.width(), item.height())
        try:
            self._thumbnail.show(int(win.winId()), self._source,
                                 *(round(pixel * scale) for pixel in rect))
        except OSError as exc:
            self._fail(str(exc))

    @Slot(result=float)
    def position(self):
        return self._clock.at(time.perf_counter())

    @Slot(result=float)
    def framePosition(self):
        """仅平滑预览画面。暂停、定位和音频校准仍直接读原始时钟。"""
        now = time.perf_counter()
        frames = self._frame_times
        if frames and now - frames[-1] >= .05:
            frames.clear()  # 窗口恢复或长时间停顿后立即重新对时。
        shown = now
        if len(frames) >= 4 and frames[-1] >= self._clock.start:
            # 用实际刷新周期消除相邻回调一晚一早的抖动。每帧消化 1/8 的偏差，
            # 同时限制画面与播放时钟相差最多一帧且不超过 8 ms。
            interval = (now - frames[0]) / len(frames)
            error = now - (self._shown_time + interval)
            limit = min(interval, .008)
            shown = max(self._shown_time, now - max(-limit, min(limit, error * .875)))
        frames.append(now)
        self._shown_time = shown
        return self._clock.at(shown)

    @Slot(str, int, float, float, float, float, bool)
    def select(self, key, difficulty, ms, rate, speed, volume, keys):
        if self._closed:
            return
        if (key, difficulty) != (self._key, self._difficulty):
            self._source = 0
            self._thumbnail.hide()
        self._key, self._difficulty = key, difficulty
        self._rate, self._speed = rate, speed
        self._volume, self._keys = volume, keys
        self._playing = False
        self._error = ""
        self._last_seek = 0.
        self._load_at(ms)

    @Slot(float, float)
    def timing(self, rate, speed):
        ms = self.position()
        self._rate, self._speed = rate, speed
        self.seek(ms)

    @Slot(float)
    def seek(self, ms):
        if self._closed or not self._key:
            return
        now = time.monotonic()
        repeat = now - self._last_seek < .1
        self._last_seek = now
        if repeat and self._session:
            # 按住方向键时即时更新位置，忽略已在途的旧帧，停下后只请求最后一个目标。
            self._revision += 1
            self._busy = True
            self._clock = ViewerClock(max(0., ms))
            self._seek_timer.start()
            self.changed.emit()
            return
        self._load_at(ms)

    def _load_at(self, ms):
        self._clock = ViewerClock(max(0., ms))
        if self._session is None:
            self._abort = Event()
            self._session = ViewerSession(self._abort, self.preparing.emit, self.warning.emit)
        self._submit("load")

    @Slot()
    def toggle(self):
        if not self._session or self._error:
            return
        self._clock = ViewerClock(self.position())
        self._playing = not self._playing
        # 冷启动或定位尚未结束时，保留用户最后一次播放意图。
        if self._busy:
            self._submit("load")
        else:
            self._submit("resume" if self._playing else "pause")

    @Slot(float, bool)
    def audio(self, volume, keys):
        switch_track = keys != self._keys
        self._volume, self._keys = volume, keys
        if self._session is None:
            return
        if switch_track:
            # 键音已和原曲合成一条音轨，切换时沿用定位的防抖和播放状态。
            self._mixer.stop()
            self.seek(self.position())
        else:
            self._mixer.start()

    def _mix(self):
        if self._session is not None and not self._seek_timer.isActive():
            self._submit("mix")

    def _keep_alive(self):
        if self._source and not self._busy:
            self._submit("heartbeat")

    def _submit(self, action):
        if action == "load":
            self._seek_timer.stop()
        foreground = action not in ("mix", "heartbeat")
        if foreground:
            self._revision += 1
            self._busy = True
        revision = self._revision
        session = self._session
        key, difficulty = self._key, self._difficulty
        volume, keys = self._volume, self._keys
        args = self._clock.ms, self._rate, self._speed, volume, keys, not self._playing

        def run():
            if revision != self._revision:
                return
            try:
                hwnd = 0
                if action == "heartbeat":
                    clock = session.keep_alive(calibrate=True)
                    if clock is None:
                        return
                elif action == "load":
                    folder = _safe_song(self._root, quote(key, safe=""))
                    hwnd = session.start()
                    if revision != self._revision:
                        return
                    if not hwnd:
                        raise RuntimeError("未找到 MajdataViewX 渲染窗口")
                    clock = session.play(folder, difficulty, *args)
                elif action == "mix":
                    # 改主音量时 Unity 会暂时停住，校准完成前同步冻结节奏条。
                    clock = session.audio(volume, on_pause=lambda paused:
                                          self._result.emit(revision, "mix", 0, paused, ""))
                    if clock is None:
                        return
                elif action == "pause":
                    clock = session.pause()
                else:
                    session.audio(volume)
                    clock = session.resume()
                self._result.emit(revision, action, hwnd, clock, "")
            except Exception as exc:
                self._result.emit(revision, action, 0, None, str(exc) or type(exc).__name__)

        self._pool.submit(run)
        if foreground:
            self.changed.emit()

    @Slot(int, str, object, object, str)
    def _finish(self, revision, action, hwnd, clock, error):
        if self._closed or revision != self._revision:
            return
        if error:
            self._fail(error)
            return
        self._clock = clock
        self._frame_times.clear()
        if action in ("mix", "heartbeat"):
            return  # 播放时由 FrameAnimation 逐帧取最新时钟。
        if action == "load":
            self._source = hwnd
            self._watch.start()
            self._heartbeat.start()
        self._busy = False
        self._refresh()
        self.changed.emit()

    def _fail(self, reason):
        self._error = reason
        self.release()

    @Slot()
    def release(self):
        self._clock = ViewerClock(self.position())
        self._revision += 1
        self._abort.set()
        self._mixer.stop()
        self._seek_timer.stop()
        self._watch.stop()
        self._heartbeat.stop()
        self._thumbnail.hide()
        self._source = 0
        self._key = ""
        self._busy = self._playing = False
        if self._session is not None:
            self._pool.submit(self._session.close)
            self._session = None
        self.changed.emit()

    def close(self):
        if not self._closed:
            self._closed = True
            self.release()
            self._pool.shutdown(wait=True)
