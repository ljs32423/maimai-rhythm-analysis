"""桌面实时预览的 MajdataViewX 会话。所有阻塞操作由同一后台线程串行调用。"""
from __future__ import annotations

from contextlib import suppress
from pathlib import Path
import subprocess
import threading
import time

from .thumbnail import locate_viewer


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

    def __init__(self, abort: threading.Event):
        self._abort = abort
        self._process: subprocess.Popen | None = None
        self._ws = None
        self._loaded: dict | None = None
        self._setting: dict | None = None
        self._paused = False
        self._volume = 1.0
        self._keys = True

    def _check_abort(self) -> None:
        if self._abort.is_set():
            raise InterruptedError("已取消实时预览")

    def alive(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def start(self) -> int:
        self._check_abort()
        from .. import render_preview as rp

        self._check_abort()
        if self.alive():
            return locate_viewer(self._process.pid)
        self.close()
        home = rp.require_majdata_view()
        if rp.majdatax_ws_ready():
            raise RuntimeError(
                f"实时预览端口 {rp.MAJDATA_X_WS_PORT} 已被占用，请先关闭其他 "
                "MajdataViewX 实例或占用该端口的程序。"
            )
        self._check_abort()
        self._process = _launch(home)
        try:
            deadline = time.monotonic() + 30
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
                    return hwnd
                self._abort.wait(0.08)
            raise TimeoutError("MajdataViewX 启动超时，请检查版本及实时预览端口。")
        except Exception:
            self.close()
            raise

    def _request(self, kind: int, reply: int, data: dict | None = None) -> dict:
        from .. import render_preview as rp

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
            name: level * weight if self._keys else 0.0
            for name, weight in self._setting["VolumeSetting"].items()
        }
        mix["Track"] = level
        self._request(0, 200, {**self._setting, "VolumeSetting": mix})

    def play(self, folder: Path, difficulty: int, position_ms: float, rate: float,
             speed: float, volume: float, keys: bool, paused: bool) -> float:
        from .. import render_preview as rp

        self.stop()
        self._check_abort()
        folder = folder.resolve()
        setting, load, play = rp.majdatax_record_payload(folder, difficulty, folder, None)
        setting["ViewSetting"].update(TapSpeed=speed, TouchSpeed=speed)
        play.update(Mode=0, StartAt=max(0.0, position_ms) / 1000.0, Speed=rate)
        self._setting = setting
        self._volume, self._keys = volume, keys
        # 暂停定位也要先 Play 才有谱面画面，须在 Play 前把音轨和按键音都静音。
        self._configure(muted=paused)
        if self._loaded != load:
            self._request(1, 206, load)
            self._loaded = load
        status = self._request(2, 201, play)
        # v6 的 Timeline 固定为 0，使用播放确认时刻作为本地时钟锚点。
        anchor = time.perf_counter()
        if status.get("State", 3) != 3:
            raise RuntimeError(status.get("ErrMsg") or "MajdataViewX 未能播放该谱面。")
        if paused:
            self._request(3, 204)
            self._paused = True
        return anchor

    def pause(self) -> float:
        if self._setting is not None and not self._paused:
            self._request(3, 204)
            self._paused = True
            anchor = time.perf_counter()
            self._configure(muted=True)
            return anchor
        return time.perf_counter()

    def resume(self) -> float:
        if self._paused:
            self._configure(muted=False)
            self._request(4, 202)
            self._paused = False
        return time.perf_counter()

    def audio(self, volume: float, keys: bool) -> float:
        """更新混音，返回音轨被临时暂停的秒数，用于节奏条校时。"""
        change_track = self._volume != volume
        if not change_track and self._keys == keys:
            return 0.
        self._volume, self._keys = volume, keys
        if self._setting is None or self._paused:
            return 0.
        # v6 只在播放或恢复时应用 Track 音量，键音设置则立即生效。
        if change_track:
            self._request(3, 204)
            paused_at = time.perf_counter()
            self._paused = True
            return self.resume() - paused_at
        self._configure(muted=False)
        return 0.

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
