"""把 MajdataViewX 谱面录像和按时间戳绘制的节奏解析合成为成片。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from fractions import Fraction

from .difficulty import difficulty_file_stem, difficulty_output_dir
from .ffmpeg_capabilities import detect_capabilities, encoder_args, require_binary
from .movie_panel import MoviePanel, PANEL_WIDTH, ROW_HEIGHT
from .movie_strip import MovieStrip
from .simai_parser import parse_maidata


WIDTH, HEIGHT, FPS = 1920, 1080, 60
STRIP_HEIGHT = 144
SIDE = HEIGHT - STRIP_HEIGHT
LEFT_MARGIN = 134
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


def movie_path(song_dir: Path, difficulty: int, title: str) -> Path:
    """成片和可复用的谱面预览分开保存。标题中允许有日文、空格及全角符号。"""
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title or song_dir.name)
    title = " ".join(title.split())[:70].strip(" .") or "未命名"
    name = f"【maimai节奏解析】{title} {difficulty_file_stem(difficulty)}.mp4"
    return difficulty_output_dir(song_dir, difficulty) / "movie" / name


def _graph() -> str:
    """在 FFmpeg 内缩放原录像，只从 Python 传输节奏条和信息栏。"""
    # 管道帧的上半部分是完整节奏条，下半部分是横排的三块曲目信息。
    # 全部裁切点为偶数，先转 4:2:0 再拼接，避免额外的整幅 RGBA 往返。
    left = LEFT_MARGIN + SIDE
    right = WIDTH - left
    x = 128
    y = (SIDE - ROW_HEIGHT * 3) // 2
    filters = [
        f"[0:v:0]fps=fps={FPS}:start_time=0:round=up,crop=min(iw\\,ih):min(iw\\,ih),"
        f"scale={SIDE}:{SIDE}:flags=lanczos:out_color_matrix=bt709,setsar=1,"
        f"format=yuv420p,pad={left}:{SIDE}:{LEFT_MARGIN}:0:black[score]",
        "[1:v:0]scale=out_color_matrix=bt709,format=yuv420p,split=4[bar][a][b][c]",
        f"[bar]crop={WIDTH}:{STRIP_HEIGHT}:0:0[strip]",
    ]
    for i, label in enumerate("abc"):
        filters.append(f"[{label}]crop={PANEL_WIDTH}:{ROW_HEIGHT}:"
                       f"{i * PANEL_WIDTH}:{STRIP_HEIGHT}[row{i}]")
    filters += [
        f"[row0][row1][row2]vstack=inputs=3,pad={right}:{SIDE}:{x}:{y}:black[info]",
        "[score][info]hstack=inputs=2:shortest=1[top]",
        "[top][strip]vstack=inputs=2:shortest=1[out]",
    ]
    return ";".join(filters)


def _command(ffmpeg, codec, source, output, duration):
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
        "-i", str(source), "-f", "rawvideo", "-pixel_format", "bgra",
        "-video_size", f"{WIDTH}x{STRIP_HEIGHT + ROW_HEIGHT}", "-framerate", str(FPS),
        "-i", "pipe:0", "-filter_complex", _graph(), "-map", "[out]", "-map", "0:a:0",
        *encoder_args(codec, "high"), "-g", str(FPS * 2), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "256k", "-ac", "2", "-ar", "48000",
        "-af", "aresample=async=1:first_pts=0,apad", "-t", f"{duration:.9f}",
        "-map_metadata", "-1", "-movflags", "+faststart", str(output),
    ]


class _EncodingError(RuntimeError):
    pass


def _encode(command, strip, panel, offset, frames, progress):
    # stderr 不能与高吞吐量的 stdin 同时使用无人读取的 PIPE。
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=log, creationflags=NO_WINDOW)
        try:
            try:
                with proc.stdin as pipe:
                    for index in range(frames):
                        elapsed = index / FPS
                        chart_time = elapsed - offset
                        _, _, measure, signature = strip.state(chart_time)
                        pipe.write(strip.frame(chart_time))
                        pipe.write(panel.frame(elapsed, measure, signature))
                        if index % 30 == 0:
                            progress(index / frames * .98, f"正在合成解析视频  {index // FPS} / "
                                     f"{math.ceil(frames / FPS)} 秒")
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


def export_movie(song_dir: Path, difficulty: int, progress, *,
                 preview_path: Path, offset_sec: float) -> Path:
    """在独立进程中合成，成片校验成功后才替换旧文件。"""
    from PySide6.QtGui import QGuiApplication
    from .export_player import player_scene

    # 无需创建窗口。Windows 仍使用系统字体和字体回退，避免中日文变成方块。
    if os.name != "nt" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QGuiApplication.instance() or QGuiApplication(["mra-export"])
    if not isinstance(app, QGuiApplication):
        raise RuntimeError("需要 Qt 图形环境来绘制解析视频")
    song_dir, preview_path = Path(song_dir).resolve(), Path(preview_path).resolve()
    song = parse_maidata(str(song_dir / "maidata.txt"))
    manifest, scene = player_scene(song_dir, song, difficulty, live=True)
    info = probe_video(preview_path)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    duration = float(video.get("duration") or info["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(offset_sec):
        raise ValueError("录制时长或音频偏移无效")
    frames = math.ceil(duration * FPS - .0001)
    strip = MovieStrip(manifest, scene, WIDTH, STRIP_HEIGHT)
    measures = len(manifest["timing"]["measure_boundaries"])
    panel = MoviePanel(song, difficulty, measures, frames / FPS)
    target = movie_path(song_dir, difficulty, song.title)
    target.parent.mkdir(parents=True, exist_ok=True)
    caps = detect_capabilities()
    tmp = Path(tempfile.gettempdir())
    if tmp.stat().st_dev != target.parent.stat().st_dev:
        tmp = target.parent
    with tempfile.TemporaryDirectory(dir=tmp, prefix="movie-") as work:
        output = Path(work) / "export.mp4"
        for codec in dict.fromkeys((caps.selected, "libx264")):
            print(f"合成编码器 {codec}，共 {frames} 帧", flush=True)
            command = _command(caps.ffmpeg, codec, preview_path, output, frames / FPS)
            try:
                _encode(command, strip, panel, offset_sec, frames, progress)
                progress(.99, "正在校验画面、帧数和音轨")
                _verify(output, frames)
                break
            except _EncodingError as exc:
                if codec == "libx264":
                    raise
                print(f"{codec} 编码失败，改用软件编码。{exc}", flush=True)
        output.replace(target)
    progress(1., "节奏解析视频已导出")
    return target
