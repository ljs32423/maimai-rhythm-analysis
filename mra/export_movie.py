"""逐帧合成桌面播放器的 F11 画面，编码视频并单独生成两张封面。"""
from __future__ import annotations

from contextlib import closing
from itertools import count
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
from fractions import Fraction

from .analysis_layout import chart_details
from .difficulty import movie_cover_paths, movie_path
from .ffmpeg_capabilities import detect_capabilities, encoder_args, require_binary
from .majdata_runtime import require_viewer
from .movie_audio import prepare_audio
from .movie_cover import render_covers
from .movie_panel import read_artwork
from .movie_render import disc_frames, render_disc
from .movie_settings import MovieSettings
from .movie_strip import MovieStrip
from .render_preview import RECORD_QUALITY
from .simai_parser import parse_maidata_content
from .strip_sizing import default_height


COVER_WIDTH, COVER_HEIGHT = 1920, 1080
DEFAULT_SETTINGS = MovieSettings()
FPS = DEFAULT_SETTINGS.fps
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


def _command(ffmpeg, codec, audio, output, duration, size, settings=DEFAULT_SETTINGS):
    width, height = size
    out_width, out_height = settings.output_size(size)
    if (out_width, out_height) == DEFAULT_SETTINGS.output_size(size):
        # 原生分辨率只转换颜色，奇数尺寸补齐右边或下边的一像素。
        filters = "scale=out_color_matrix=bt709"
        if width % 2 or height % 2:
            filters = "pad=ceil(iw/2)*2:ceil(ih/2)*2," + filters
    else:
        # 始终从完整窗口取帧，编码时等比适配目标尺寸，保留圆盘比例和全部控件。
        filters = (f"scale={out_width}:{out_height}:flags=lanczos:force_original_aspect_ratio=decrease:"
                   f"force_divisible_by=2:out_color_matrix=bt709,setsar=1,"
                   f"pad={out_width}:{out_height}:(ow-iw)/2:(oh-ih)/2")
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-nostdin",
        "-f", "rawvideo", "-pixel_format", "bgra", "-video_size", f"{width}x{height}",
        "-framerate", str(settings.fps), "-i", "pipe:0", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0", "-filter_threads", "3", "-vf", filters,
        # 输入和输出均锁定同一帧率。FFmpeg 自动推断时可能把 119 fps 按 120 fps 量化。
        "-r:v", str(settings.fps),
        *encoder_args(codec, settings.quality or RECORD_QUALITY), "-g", str(settings.fps * 2), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "256k", "-ac", "2", "-ar", "48000",
        "-af", "aresample=async=1:first_pts=0,apad", "-t", f"{duration:.9f}",
        "-map_metadata", "-1", "-movflags", "+faststart", str(output),
    ]


class _EncodingError(RuntimeError):
    pass


def _write_frames(pipe, source, recorder, frames, progress, fps=FPS):
    for index, pixels in enumerate(source):
        image = recorder.frame(pixels, index * 1000 / fps)
        pipe.write(image.constBits())
        if index % (fps // 2) == 0:
            progress(index / frames,
                     f"正在合成 F11 播放界面  {index // fps} / {math.ceil(frames / fps)} 秒")


def _encode(command, source, recorder, frames, progress, fps=FPS):
    from .desktop.window_capture import WindowCapture, available

    capture = None
    if available(recorder.window):
        capture = WindowCapture(recorder, frames, fps, progress)
        command = command.copy()
        command[command.index("-pixel_format") + 1] = "rgba"
    else:
        print("当前窗口不支持 Direct3D 采集，使用兼容取帧。", flush=True)
    # stderr 不能与高吞吐量的 stdin 同时使用无人读取的 PIPE。
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=log, creationflags=NO_WINDOW)
        try:
            try:
                with proc.stdin as pipe:
                    if capture:
                        capture.record(source, pipe)
                    else:
                        _write_frames(pipe, source, recorder, frames, progress, fps)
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


def _verify(path, frames, size, fps=FPS):
    encoded_size = tuple(n + n % 2 for n in size)
    streams = probe_video(path)["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    if (video.get("codec_name") != "h264" or video.get("pix_fmt") != "yuv420p"
            or (video.get("width"), video.get("height")) != encoded_size
            or Fraction(video.get("avg_frame_rate", "0")) != fps
            or int(video.get("nb_frames", 0)) != frames):
        raise _EncodingError(f"成片规格或帧数不符，预期 {encoded_size[0]}×{encoded_size[1]}、{fps} fps、"
                             f"{frames} 帧，得到 {video.get('nb_frames', 0)} 帧")
    if (audio.get("codec_name") != "aac" or audio.get("channels") != 2
            or abs(float(audio.get("duration", 0)) - frames / fps) > .05):
        raise _EncodingError("成片音轨缺失或音画时长不一致")
    # 等长的两条轨道也可能有不同的起点。允许容器时间戳有 1 ms 舍入误差。
    if abs(float(audio.get("start_time", 0)) - float(video.get("start_time", 0))) > .001:
        raise _EncodingError("成片音轨和画面的起始时间不一致")


def _publish_file(output: Path, target: Path, keep_both: bool):
    """同卷发布，保留两份时即使录制期间新增了同名文件也不能覆盖。"""
    if not keep_both:
        output.replace(target)
    elif os.name == "nt":
        output.rename(target)  # Windows 下已存在时拒绝覆盖
    else:
        os.link(output, target)


def _available_names(target: Path):
    """只排除已有的封面。补封面可以沿用同名 MP4，录制时由文件系统保证不覆盖。"""
    for number in count(1):
        candidate = target if number == 1 else target.with_stem(f"{target.stem} ({number})")
        if not any(os.path.lexists(path) for path in movie_cover_paths(candidate).values()):
            yield candidate


def _publish_movie(output: Path, target: Path, keep_both: bool) -> Path:
    """MP4 和两个比例的封面共用编号，遇到单独保留的封面也另取新名。"""
    if not keep_both:
        return output.replace(target)
    for candidate in _available_names(target):
        try:
            _publish_file(output, candidate, True)
            return candidate
        except FileExistsError:
            continue


def _publish_covers(images: dict[str, Path], movie: Path, keep_both: bool) -> dict[str, Path]:
    targets = movie_cover_paths(movie)
    for ratio, target in targets.items():
        _publish_file(images[ratio], target, keep_both)
    return targets


def _inputs(song_dir, difficulty, output_dir, output_name, cover_start_seconds):
    if cover_start_seconds is not None and not math.isfinite(cover_start_seconds):
        raise ValueError("封面起点必须是有限的谱面秒数")
    if not (song_dir / "maidata.txt").is_file():
        raise FileNotFoundError("缺少 maidata.txt")
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    chart = song.charts.get(difficulty)
    if not chart or not chart.notes:
        raise ValueError("所选难度不存在或没有音符")
    if not math.isfinite(song.first_offset):
        raise ValueError("谱面起点 &first 无效")
    details = chart_details(song_dir, content, song, difficulty)
    target = movie_path(song_dir, difficulty, song.title, output_dir, kind=details["chartType"])
    if output_name is not None:
        if (Path(output_name).name != output_name or not output_name.lower().endswith(".mp4")
                or any(c in output_name for c in '/\\:')):
            raise ValueError("无效的成片文件名")
        target = target.with_name(output_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    return song, details, target


def _drawing_app():
    from PySide6.QtCore import QStandardPaths
    from PySide6.QtGui import QFontDatabase, QGuiApplication

    app = QGuiApplication.instance()
    if app is None:
        from PySide6.QtQuickControls2 import QQuickStyle

        os.environ.setdefault("QSG_RENDER_LOOP", "basic")
        os.environ.setdefault("QSG_NO_VSYNC", "1")
        app = QGuiApplication(["mra-export"])
        QQuickStyle.setStyle("Basic")
    if not isinstance(app, QGuiApplication):
        raise RuntimeError("需要 Qt 图形环境来绘制解析视频和封面")
    if os.name == "nt" and app.platformName() == "offscreen" and not QFontDatabase.families():
        # Windows 的 offscreen 平台不会自动枚举系统字体，缺字会被画成方块。
        for folder in QStandardPaths.standardLocations(QStandardPaths.FontsLocation):
            for font in ("msyhbd.ttc", "ariblk.ttf", "consolab.ttf", "simhei.ttf", "YuGothB.ttc"):
                QFontDatabase.addApplicationFont(str(Path(folder) / font))
    return app


def export_covers(song_dir: Path, difficulty: int, output_dir: Path | None = None,
                  *, output_name: str | None = None, keep_both: bool = False,
                  cover_start_seconds: float | None = None) -> dict[str, Path]:
    """给已录好的视频单独补封面，不要求音频、播放器或编码器。"""
    from .export_player import _find_cover, player_scene

    song_dir = Path(song_dir).resolve()
    song, details, target = _inputs(song_dir, difficulty, output_dir, output_name, cover_start_seconds)
    _app = _drawing_app()  # 保留应用引用直到绘制结束
    manifest, scene = player_scene(song_dir, song, difficulty, live=True)
    strip = MovieStrip(manifest, scene, COVER_WIDTH, default_height(COVER_HEIGHT))
    art = read_artwork(_find_cover(song_dir))
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".cover-") as work:
        excerpt = strip.cover_frame(start_seconds=cover_start_seconds)
        images = render_covers(Path(work) / "export.mp4", details, art, excerpt)
        if keep_both:
            target = next(_available_names(target))
        return _publish_covers(images, target, keep_both)


def export_movie(song_dir: Path, difficulty: int, progress, output_dir: Path | None = None,
                 *, output_name: str | None = None, keep_both: bool = False,
                 strip_zoom: float = 1., screen_name: str = "", on_cover_warning=print,
                 frame_source=None, cover_start_seconds: float | None = None,
                 settings: MovieSettings = DEFAULT_SETTINGS) -> Path:
    """默认逐帧渲染圆盘，也可提供已校时的播放器帧源。校验后发布成片和两张封面。"""
    from .desktop.recording import recording_screen, recording_window
    from .desktop.workspace import load_chart
    from .export_player import _find_cover

    progress(.01, "正在检查谱面和音频")
    song_dir = Path(song_dir).resolve()
    if not (song_dir / "track.mp3").is_file():
        raise FileNotFoundError("缺少 track.mp3")
    _app = _drawing_app()
    screen = recording_screen(screen_name)
    strip_zoom = settings.zoom_for(screen.size().height(), strip_zoom)
    fps = settings.fps
    song, details, target = _inputs(song_dir, difficulty, output_dir, output_name, cover_start_seconds)
    chart = song.charts[difficulty]
    if target.is_dir():
        raise ValueError("导出目录中已有同名文件夹")
    require_binary("ffprobe")
    caps = detect_capabilities()
    home = require_viewer(lambda text: progress(.01, text or "正在准备导出"))
    loaded = load_chart(song_dir.parent, song_dir.name, difficulty)
    info, manifest, scene = loaded
    if info.get("stripError"):
        raise ValueError(info["stripError"])
    for warning in manifest["sweep_state"].warnings:
        print(f"扫键标记提示  {warning}", flush=True)
    tmp = Path(tempfile.gettempdir())
    if tmp.stat().st_dev != target.parent.stat().st_dev:
        tmp = target.parent
    with tempfile.TemporaryDirectory(dir=tmp, prefix="movie-") as work:
        output = Path(work) / "export.mp4"
        audio = Path(work) / "mix.wav"
        progress(.02, "正在准备原曲和键音")
        duration = prepare_audio(song_dir / "track.mp3", chart.notes, song.first_offset,
                                 home / "SFX", audio, key_volume=settings.key_volume)
        frames = math.ceil(duration * fps - .0001)
        with recording_window(song_dir.parent, loaded, strip_zoom, screen) as recorder:
            output_size = settings.output_size(recorder.size)
            # 在启动编码器前完成耗时的第一阶段，硬编失败时也只需重做合成。
            if frame_source is None:
                disc = render_disc(song_dir, difficulty, frames, fps, work=Path(work), bpm=song.bpm,
                                   tap_speed=recorder.player.property("speed"), progress=progress)
            start = .51 if frame_source is None else .04
            completed = start

            def compose_progress(fraction, message):
                nonlocal completed
                completed = max(completed, start + (.98 - start) * fraction)
                progress(completed, message)

            for codec in dict.fromkeys((caps.selected, "libx264")):
                compose_progress(0., "正在准备合成全屏播放界面")
                print(f"逐帧合成 {recorder.size}，轨道 {recorder.height} px，成片 {output_size}，{fps} fps，"
                      f"视频编码器 {codec}，共 {frames} 帧", flush=True)
                command = _command(caps.ffmpeg, codec, audio, output, frames / fps, recorder.size, settings)
                try:
                    if frame_source is None:
                        source = disc_frames(disc, frames, fps)
                    else:
                        source = frame_source(song_dir, difficulty, frames, fps)
                    with closing(source):
                        _encode(command, source, recorder, frames, compose_progress, fps)
                    progress(.99, "正在校验画面、帧数和音轨")
                    _verify(output, frames, output_size, fps)
                    break
                except _EncodingError as exc:
                    if codec == "libx264":
                        raise
                    print(f"{codec} 编码失败，改用软件编码。{exc}", flush=True)
        progress(.995, "正在制作 B 站封面 · 16:9 和 4:3")
        try:
            strip = MovieStrip(manifest, scene, COVER_WIDTH, default_height(COVER_HEIGHT))
            excerpt = strip.cover_frame(start_seconds=cover_start_seconds)
            images = render_covers(output, details, read_artwork(_find_cover(song_dir)), excerpt)
        except Exception as exc:
            images = None
            on_cover_warning(f"封面制作失败，{exc}")
        target = _publish_movie(output, target, keep_both)
        if images:
            try:
                _publish_covers(images, target, keep_both)
            except OSError as exc:
                images = None
                on_cover_warning(f"封面未全部保存，{exc}")
    progress(1., "视频和两张投稿封面已导出" if images else "视频已导出，请检查封面")
    return target
