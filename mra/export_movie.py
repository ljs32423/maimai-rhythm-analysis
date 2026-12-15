"""把桌面实时谱面、信息栏和节奏条直接写进同一条视频流。"""
from __future__ import annotations

from contextlib import closing
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
from fractions import Fraction

import numpy as np

from .analysis_layout import analysis_layout, chart_details
from .difficulty import movie_path
from .ffmpeg_capabilities import detect_capabilities, encoder_args, require_binary
from .majdata_runtime import require_viewer
from .movie_audio import prepare_audio
from .movie_capture import live_frames
from .movie_panel import MoviePanel
from .movie_strip import MovieStrip
from .render_preview import RECORD_QUALITY
from .simai_parser import parse_maidata_content
from .strip_sizing import export_height


WIDTH, HEIGHT, FPS = 1920, 1080, 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def probe_video(path: Path) -> dict:
    """同时检查媒体流和容器。部分格式只在容器上存储时长。"""
    result = subprocess.run(
        [require_binary("ffprobe"), "-v", "error", "-show_streams", "-show_format",
         "-of", "json", str(path.resolve())],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=45, creationflags=NO_WINDOW,
    )
    if result.returncode:
        raise ValueError(f"无法读取视频 {path.name}，{result.stderr.strip()[-300:]}")
    return json.loads(result.stdout)


def _command(ffmpeg, codec, audio, output, duration):
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
        "-f", "rawvideo", "-pixel_format", "bgra", "-video_size", f"{WIDTH}x{HEIGHT}",
        "-framerate", str(FPS), "-i", "pipe:0", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0", "-vf", "scale=out_color_matrix=bt709",
        *encoder_args(codec, RECORD_QUALITY), "-g", str(FPS * 2), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "256k", "-ac", "2", "-ar", "48000",
        "-af", "aresample=async=1:first_pts=0,apad", "-t", f"{duration:.9f}",
        "-map_metadata", "-1", "-movflags", "+faststart", str(output),
    ]


class _EncodingError(RuntimeError):
    pass


class _Playfield:
    """复用内接圆遮罩。只在圆周附近做亚像素混合，不改写帧源和原始时码。"""

    def __init__(self, side):
        y, x = np.ogrid[:side, :side]
        radius = side / 2
        coverage = radius + .5 - np.hypot(x + .5 - radius, y + .5 - radius)
        self._inside = (coverage >= 1).astype(np.uint8)
        self._edge = np.nonzero((coverage > 0) & (coverage < 1))
        self._alpha = coverage[self._edge].astype(np.float32)[:, None]

    def draw(self, target, source):
        import cv2

        # 目标四角在整条视频中保持初始的纯黑色。
        cv2.copyTo(source, self._inside, target)
        edge = self._edge
        target[edge[0], edge[1], :3] = source[edge[0], edge[1], :3] * self._alpha + .5


def _write_frames(pipe, source, strip, panel, offset, frames, progress):
    # 复用一张画布。圆角外不会混入采集窗口的计时器或工具按钮。
    canvas = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
    canvas[:, :, 3] = 255
    upper = HEIGHT - strip.height
    layout = analysis_layout(WIDTH, HEIGHT, strip.height)
    mask = _Playfield(layout.side)
    viewport = canvas[:layout.side, layout.left:layout.left + layout.side]
    y = (upper - panel.height) // 2
    info = canvas[y:y + panel.height, layout.card_x:layout.card_x + panel.width]
    for index, circle in enumerate(source):
        elapsed = index / FPS
        chart_time = elapsed - offset
        _, _, measure, signature = strip.state(chart_time)
        mask.draw(viewport, circle)
        bar = np.frombuffer(strip.frame(chart_time), np.uint8)
        canvas[upper:] = bar.reshape(strip.height, WIDTH, 4)
        info[:] = np.frombuffer(panel.frame(elapsed, measure, signature), np.uint8).reshape(info.shape)
        pipe.write(canvas)
        if index % 30 == 0:
            progress(.05 + index / frames * .93,
                     f"正在录制解析界面  {index // FPS} / {math.ceil(frames / FPS)} 秒")


def _encode(command, source, strip, panel, offset, frames, progress):
    # stderr 不能与高吞吐量的 stdin 同时使用无人读取的 PIPE。
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=log, creationflags=NO_WINDOW)
        try:
            try:
                with proc.stdin as pipe:
                    _write_frames(pipe, source, strip, panel, offset, frames, progress)
            except BrokenPipeError:
                # 编码器初始化失败时读取实际错误，再决定是否回退到软件编码。
                pass
            if proc.wait(timeout=90):
                log.seek(0)
                reason = log.read().decode("utf-8", "replace").strip()[-900:]
                raise _EncodingError(reason or f"FFmpeg 退出码 {proc.returncode}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _verify(path, frames):
    streams = probe_video(path)["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    if (video.get("codec_name") != "h264" or video.get("pix_fmt") != "yuv420p"
            or (video.get("width"), video.get("height")) != (WIDTH, HEIGHT)
            or Fraction(video.get("avg_frame_rate", "0")) != FPS
            or int(video.get("nb_frames", 0)) != frames):
        raise _EncodingError(f"成片规格或帧数不符，预期 {frames} 帧，得到 {video.get('nb_frames', 0)} 帧")
    if (audio.get("codec_name") != "aac" or audio.get("channels") != 2
            or abs(float(audio.get("duration", 0)) - frames / FPS) > .05):
        raise _EncodingError("成片音轨缺失或音画时长不一致")


def _publish_movie(output: Path, target: Path, keep_both: bool) -> Path:
    """同卷发布成片。保留两份时即使录制期间新增了同名文件也不能覆盖。"""
    if not keep_both:
        return output.replace(target)
    candidate = target
    number = 1
    while True:
        try:
            if os.name == "nt":
                output.rename(candidate)  # Windows 下已存在时拒绝覆盖
            else:
                os.link(output, candidate)
            return candidate
        except FileExistsError:
            number += 1
            candidate = target.with_stem(f"{target.stem} ({number})")


def export_movie(song_dir: Path, difficulty: int, progress, output_dir: Path | None = None,
                 *, output_name: str | None = None, keep_both: bool = False,
                 strip_zoom: float = 1.) -> Path:
    """仅写入待校验的成片，校验成功后原子替换旧文件。"""
    from PySide6.QtGui import QGuiApplication
    from .export_player import _find_cover, player_scene

    progress(.01, "正在检查谱面和音频")
    song_dir = Path(song_dir).resolve()
    for name in ("maidata.txt", "track.mp3"):
        if not (song_dir / name).is_file():
            raise FileNotFoundError(f"缺少 {name}")
    strip_height = export_height(HEIGHT, strip_zoom)
    layout = analysis_layout(WIDTH, HEIGHT, strip_height)
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    chart = song.charts.get(difficulty)
    if not chart or not chart.notes:
        raise ValueError("所选难度不存在或没有音符")
    if not math.isfinite(song.first_offset):
        raise ValueError("谱面起点 &first 无效")
    target = movie_path(song_dir, difficulty, song.title, output_dir)
    if output_name is not None:
        if (Path(output_name).name != output_name or not output_name.lower().endswith(".mp4")
                or any(c in output_name for c in '/\\:')):
            raise ValueError("无效的成片文件名")
        target = target.with_name(output_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_dir():
        raise ValueError("导出目录中已有同名文件夹")
    require_binary("ffprobe")
    caps = detect_capabilities()
    home = require_viewer(lambda text: progress(.01, text or "正在准备录制"))
    app = QGuiApplication.instance() or QGuiApplication(["mra-export"])
    if not isinstance(app, QGuiApplication):
        raise RuntimeError("需要 Qt 图形环境来绘制解析视频")
    manifest, scene = player_scene(song_dir, song, difficulty, live=True)
    for warning in manifest["sweep_state"].warnings:
        print(f"扫键标记提示  {warning}", flush=True)
    strip = MovieStrip(manifest, scene, WIDTH, strip_height)
    measures = len(manifest["timing"]["measure_boundaries"])
    tmp = Path(tempfile.gettempdir())
    if tmp.stat().st_dev != target.parent.stat().st_dev:
        tmp = target.parent
    with tempfile.TemporaryDirectory(dir=tmp, prefix="movie-") as work:
        output = Path(work) / "export.mp4"
        audio = Path(work) / "mix.wav"
        progress(.02, "正在准备原曲和键音")
        duration = prepare_audio(song_dir / "track.mp3", chart.notes, song.first_offset,
                                 home / "SFX", audio)
        frames = math.ceil(duration * FPS - .0001)
        panel = MoviePanel(chart_details(song_dir, content, song, difficulty), _find_cover(song_dir),
                           measures, frames / FPS, layout.card_width)
        for codec in dict.fromkeys((caps.selected, "libx264")):
            progress(.04, "正在启动实时预览")
            print(f"视频编码器 {codec}，共 {frames} 帧", flush=True)
            command = _command(caps.ffmpeg, codec, audio, output, frames / FPS)
            try:
                with closing(live_frames(song_dir, difficulty, frames, FPS, layout.side)) as source:
                    _encode(command, source, strip, panel, song.first_offset, frames, progress)
                progress(.99, "正在校验画面、帧数和音轨")
                _verify(output, frames)
                break
            except _EncodingError as exc:
                if codec == "libx264":
                    raise
                print(f"{codec} 编码失败，改用软件编码。{exc}", flush=True)
        target = _publish_movie(output, target, keep_both)
    progress(1., "节奏解析视频已导出")
    return target
