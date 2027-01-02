"""桌面实时预览的 MajdataViewX 会话。所有阻塞操作由同一后台线程串行调用。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
import subprocess
import threading
import time

from ..majdata_runtime import require_viewer
from .preview_temp import PreviewDirectory
from .thumbnail import locate_viewer, paused_timestamp
from .viewer_clock import ViewerClock, clock_ms


# v6 的控制连接约每分钟发一次 Ping，保持亚秒级响应。
HEARTBEAT_MS = 400


def _launch(home: Path) -> subprocess.Popen:
    # 预览只显示正方形谱面。直接渲染中心画幅，保留原本的 1080 像素高度。
    # MajdataViewX 6.0.0 的 High 档开启垂直同步，避免 Unity 无限制抢占 GPU。
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    return subprocess.Popen(
        [str(home / "MajdataView.exe"), "-screen-fullscreen", "0", "-popupwindow",
         "-screen-width", "1080", "-screen-height", "1080", "-screen-quality", "High",
         "-screen-position", "-16000", "-16000", "-nolog"],
        cwd=home, startupinfo=startup,
    )


class ViewerSession:
    """持有本次启动的 Unity 进程、控制连接和已加载素材。"""

    def __init__(self, abort: threading.Event, notify: Callable[[str], None] = print,
                 warn: Callable[[str], None] = print):
        self._abort = abort
        self._notify = notify
        self._warn = warn
        self._process: subprocess.Popen | None = None
        self._hwnd = 0
        self._clock = ViewerClock(0)
        self._next_sample = 0.
        self._drift = None
        self._rate = 1.
        self._ws = None
        self._loaded: dict | None = None
        self._setting: dict | None = None
        self._paused = False
        self._volume = 1.0
        self._native_keys = False
        self._mix_dir = None
        self._track_key = self._samples = None
        self._mix_key = self._mix_file = None

    def _check_abort(self) -> None:
        if self._abort.is_set():
            raise InterruptedError("已取消实时预览")

    def alive(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def start(self, *, home: Path | None = None) -> int:
        self._check_abort()
        from .. import viewer_protocol as rp

        self._check_abort()
        if self.alive():
            self._hwnd = locate_viewer(self._process.pid)
            return self._hwnd
        self.close()
        if home is None:
            home = require_viewer(self._notify, self._check_abort)
        self._check_abort()
        if rp.majdatax_ws_ready():
            raise RuntimeError(
                f"实时预览端口 {rp.MAJDATA_X_WS_PORT} 已被占用，请先关闭其他 "
                "MajdataViewX 实例或占用该端口的程序。"
            )
        self._check_abort()
        self._process = _launch(home)
        self._sfx = home / "SFX"
        try:
            started = time.monotonic()
            deadline = started + 30
            waiting = False
            hwnd = 0
            while time.monotonic() < deadline:
                self._check_abort()
                if not self.alive():
                    raise RuntimeError("MajdataViewX 启动时退出，请检查安装和版本。")
                hwnd = locate_viewer(self._process.pid)
                if self._ws is None:
                    try:
                        self._ws = rp.SimpleWebSocket(
                            rp.MAJDATA_X_WS_HOST, rp.MAJDATA_X_WS_PORT,
                            rp.MAJDATA_X_WS_PATH, timeout=0.3,
                        )
                    except (OSError, RuntimeError):
                        pass  # Unity 会先创建窗口，稍后才开始接受控制请求。
                self._check_abort()
                if hwnd and self._ws is not None:
                    self._hwnd = hwnd
                    return hwnd
                # 磁盘繁忙时 Unity 可能早已建窗，资源和控制接口却仍在加载。
                # 仅给已经有启动进展的实例额外时间。绝对上限不随轮询重置。
                if not waiting and (hwnd or self._ws is not None) and time.monotonic() - started >= 10:
                    waiting = True
                    deadline = started + 90
                    self._notify("MajdataViewX 仍在加载，正在等待实时预览就绪…")
                self._abort.wait(0.08)
            missing = "未找到渲染窗口" if not hwnd else f"控制端口 {rp.MAJDATA_X_WS_PORT} 未就绪"
            raise TimeoutError(f"MajdataViewX 启动超时，{missing}。")
        except Exception:
            self.close()
            raise

    def _request(self, kind: int, reply: int, data: dict | None = None) -> dict:
        from .. import viewer_protocol as rp

        self._check_abort()
        if self._ws is None or not self.alive():
            raise RuntimeError("MajdataViewX 未启动或已退出。")
        response = rp.majdatax_request(self._ws, kind, data, {reply}, timeout=15)
        return (response or {}).get("responseData") or {}

    def _configure(self, muted: bool) -> None:
        if self._setting is None:
            return
        level = 0.0 if muted else self._volume
        mix = {
            name: level * weight if self._native_keys else 0.0
            for name, weight in self._setting["VolumeSetting"].items()
        }
        mix["Track"] = level
        self._request(0, 200, {**self._setting, "VolumeSetting": mix})

    def keep_alive(self, *, calibrate: bool = False) -> ViewerClock | None:
        # 长时间不操作也要读取心跳并应答 Ping，否则再按暂停时控制连接已断开。
        self._request(6, 200)
        if not calibrate or self._paused or not self._clock.rate:
            return None
        now = time.perf_counter()
        if now < self._next_sample:
            return None
        # v6 的 Timeline 一直为 0。只在后台低频读取本进程的时码，取样开始
        # 时刻对应 Unity 已提交的画面，不能把 PrintWindow 等待时间算进偏移。
        self._next_sample = now + 4.
        previous, self._drift = self._drift, None
        stamp = self._read_clock_ms()
        if stamp is None or time.perf_counter() - now > .06:
            return None
        delta = stamp - self._clock.at(now)
        # 忽略一帧内的波动。明显的偏差必须在下一次心跳得到确认，
        # 避免单张旧帧、特效遮挡或数字误读拉偏整首歌。
        if not 16 * self._rate < abs(delta) <= 500 * self._rate:
            return None
        if previous is None or abs(delta - previous) > 20 * self._rate:
            self._drift = delta
            self._next_sample = now + .25
            return None
        self._clock = ViewerClock(self._clock.at(now), now, self._rate, (previous + delta) / 2)
        return self._clock

    def _start_clock(self, now: float) -> None:
        self._clock = self._clock.play(now, self._rate)
        self._next_sample = now + .2
        self._drift = None

    def _mixed_track(self, folder: Path, difficulty: int, rate: float) -> Path:
        """复用当前曲目的采样和混音。定位、暂停、调音量和音符流速均无需重新混音。"""
        from .. import preview_audio
        from ..simai_parser import parse_maidata

        track = folder / "track.mp3"
        chart = folder / "maidata.txt"
        stat = track.stat()
        source = (track, stat.st_size, stat.st_mtime_ns)
        stat = chart.stat()
        key = (source, stat.st_size, stat.st_mtime_ns, difficulty, rate)
        if key == self._mix_key and self._mix_file.is_file():
            return self._mix_file
        if self._mix_dir is None:
            self._mix_dir = PreviewDirectory()
        # BASS 在加载下一首前仍持有旧文件。只轮换两个文件，不覆盖正在使用的音轨。
        directory = Path(self._mix_dir.name)
        output = directory / "a.wav"
        if self._mix_file == output:
            output = directory / "b.wav"
        if source != self._track_key:
            self._samples = self._track_key = None
            self._samples = preview_audio._decode_track(track)
            self._track_key = source
        self._check_abort()
        song = parse_maidata(chart)
        preview_audio.preview_audio(self._samples, song.charts[difficulty].notes,
                                  song.first_offset, self._sfx, output, rate)
        self._mix_key, self._mix_file = key, output
        return output

    def play(self, folder: Path, difficulty: int, position_ms: float, rate: float,
             speed: float, volume: float, keys: bool, paused: bool) -> ViewerClock:
        from .. import viewer_protocol as rp

        self.stop()
        self._check_abort()
        folder = folder.resolve()
        setting, load, play = rp.playback_payload(folder, difficulty, folder, None)
        setting["ViewSetting"].update(TapSpeed=speed, TouchSpeed=speed)
        play.update(Mode=0, StartAt=max(0.0, position_ms) / 1000.0, Speed=rate)
        self._setting = setting
        self._volume = volume
        self._native_keys = False
        # v6 逐帧检查播放位置后才触发键音，会额外经过一轮输出缓冲。
        # 同轨播放让原曲和键音共用采样时钟，同时关闭原生键音，避免双响。
        if keys:
            try:
                load["TrackPath"] = str(self._mixed_track(folder, difficulty, rate))
            except InterruptedError:
                raise
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                self._native_keys = True
                self._warn(f"无法预混键音，已切回 MajdataViewX 实时键音：{exc}")
        if not self._native_keys:
            # v6 将一个 60 Hz 帧加在原曲秒数上。随倍速换算，避免慢放时
            # 这帧补偿在 0.25× 下变成 66.7 ms。原生键音回退保留上游时序。
            setting["ViewSetting"]["GlobalAudioOffset"] = (rate - 1.) / 60
        # 暂停定位也要先 Play 才有谱面画面，须在 Play 前把音轨和按键音都静音。
        self._configure(muted=paused)
        if self._loaded != load:
            self._request(1, 206, load)
            self._loaded = load
            if self._mix_dir and self._mix_file and load["TrackPath"] == str(self._mix_file):
                self._mix_dir.discard_previous_mix(self._mix_file)
        status = self._request(2, 201, play)
        anchor = time.perf_counter()
        if status.get("State", 3) != 3:
            raise RuntimeError(status.get("ErrMsg") or "MajdataViewX 未能播放该谱面。")
        self._rate = rate
        self._clock = ViewerClock(max(0., position_ms))
        if paused:
            self._request(3, 204)
            self._paused = True
        else:
            self._start_clock(anchor)
        return self._clock

    def _read_clock_ms(self) -> float | None:
        if self._process is None or self._abort.is_set():
            return None
        try:
            return clock_ms(paused_timestamp(self._hwnd, self._process.pid))
        except (OSError, AttributeError, RuntimeError, TypeError, ValueError):
            # 部分系统或 Qt 版本无法取回 Unity 画面，不能因此中断播放。
            return None

    def _pause(self, muted: bool, on_pause: Callable[[ViewerClock], None] | None = None) -> None:
        self._request(3, 204)
        self._paused = True
        stopped = time.perf_counter()
        if on_pause:
            on_pause(ViewerClock(self._clock.at(stopped)))
        # 配置回执也给 Unity 留出一帧提交暂停画面。v6 的 Timeline 恒为 0，
        # 左下角显示的是 AudioTime，不能再扣一次谱面的 &first。
        self._configure(muted=muted)
        self._clock = self._clock.pause(stopped, self._read_clock_ms())

    def pause(self) -> ViewerClock:
        if self._setting is not None and not self._paused:
            self._pause(muted=True)
        return self._clock

    def _resume(self) -> None:
        self._request(4, 202)
        self._paused = False
        self._start_clock(time.perf_counter())

    def resume(self) -> ViewerClock:
        if self._paused:
            self._configure(muted=False)
            self._resume()
        return self._clock

    def audio(self, volume: float,
              on_pause: Callable[[ViewerClock], None] | None = None) -> ViewerClock | None:
        """只有音轨被临时暂停时才需要更新节奏条的时钟。"""
        if self._volume == volume:
            return None
        self._volume = volume
        if self._setting is None or self._paused:
            return None
        # v6 只在播放或恢复时应用 Track 音量。
        self._pause(muted=False, on_pause=on_pause)
        self._resume()
        return self._clock

    def stop(self) -> None:
        if self._setting is not None:
            self._request(5, 205)
            self._setting = None
            self._paused = False
            # 让 Unity 在下一帧回收旧音符。Stop 后音频和封面仍可复用。
            self._abort.wait(0.03)

    def close(self) -> None:
        ws, self._ws = self._ws, None
        process, self._process = self._process, None
        self._hwnd = 0
        self._loaded = self._setting = None
        self._paused = False
        if ws is not None:
            with suppress(OSError):
                ws.close()
        if process is not None and process.poll() is None:
            with suppress(ProcessLookupError):
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        self._track_key = self._samples = None
        self._mix_key = self._mix_file = None
        if self._mix_dir is not None:
            self._mix_dir.cleanup()
            self._mix_dir = None
