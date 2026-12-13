"""桌面视频导出子进程。独立录制谱面、匹配音轨，再交给成片合成器。"""
from __future__ import annotations

import argparse
from fractions import Fraction
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import traceback

import numpy as np
from scipy import signal

from . import export_movie as composer
from . import render_preview as recorder
from .align_audio import ALIGN_SAMPLE_RATE, estimate_track_offset, extract_audio_mono
from .build_cache import BuildCache, file_fingerprint, fingerprint_digest, media_fingerprint
from .desktop_backend import emit
from .difficulty import difficulty_output_dir, find_preview_video
from .ffmpeg_capabilities import require_binary
from .simai_parser import parse_maidata


def _duration(path: Path) -> float:
    """检查的是录制素材，不能把无声节奏条或低帧率视频当作实时谱面。"""
    info = composer.probe_video(path)
    streams = info.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not video or not audio:
        raise ValueError("录制素材缺少画面或声音")
    rate = video.get("avg_frame_rate")
    fps = Fraction(rate if rate and rate != "0/0" else video.get("r_frame_rate", "0"))
    if min(video["width"], video["height"]) < 1080 or fps < 59.9:
        raise ValueError("录制素材低于 1080p 或 60 帧")
    duration = min(float(s.get("duration") or info["format"]["duration"]) for s in (video, audio))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("无法读取录制素材时长")
    return duration


def _align(path: Path, song_dir: Path, song, chart) -> float:
    duration = _duration(path)
    video, sr = extract_audio_mono(path, sr=ALIGN_SAMPLE_RATE)
    track, _ = extract_audio_mono(song_dir / "track.mp3", sr=sr)
    if video is None or track is None or not len(video) or not len(track):
        raise ValueError("无法提取原曲或录制音频")
    # 首次敲击并不能证明视频里的曲目正确，外部预览要通过整曲匹配。
    shift, score = estimate_track_offset(video, track, sr)
    if shift is None or score < .15:
        # 原有包络匹配要求曲长至少十秒。短谱面与键音较密时直接匹配音频波形。
        corr = signal.correlate(video, track, mode="full", method="fft")
        peak = int(np.argmax(corr))
        shift = (peak - len(track) + 1) / sr
        score = corr[peak] / (np.linalg.norm(video) * np.linalg.norm(track) + 1e-9)
    if not math.isfinite(shift) or not math.isfinite(score) or score < .15:
        raise ValueError("录制音频与原曲无法匹配")
    offset = shift + song.first_offset
    first = chart.notes[0].time_sec + offset
    last = max(n.time_sec + n.duration_sec for n in chart.notes) + offset
    if first < -.05 or last > min(duration, len(video) / sr) + .05:
        raise ValueError("录制素材没有覆盖所有音符")
    print(f"音轨匹配度 {score:.3f}，谱面起点 {offset:+.4f} 秒")
    return offset


def prepare_preview(song_dir: Path, difficulty: int, force: bool, progress) -> tuple[Path, float]:
    """返回合格的谱面视频和视频相对于谱面零点的偏移秒数。"""
    progress(.01, "正在检查谱面和音频")
    maidata, track = song_dir / "maidata.txt", song_dir / "track.mp3"
    for source in (maidata, track):
        if not source.is_file():
            raise FileNotFoundError(f"缺少 {source.name}")
    song = parse_maidata(str(maidata))
    chart = song.charts.get(difficulty)
    if not chart or not chart.notes:
        raise ValueError("所选难度不存在或没有音符")
    if not math.isfinite(song.first_offset):
        raise ValueError("谱面起点 &first 无效")

    # 本模块仅在独立导出进程运行，调高过低的录制规格不会更改用户配置。
    recorder.RECORD_WIDTH = max(1920, recorder.RECORD_WIDTH)
    recorder.RECORD_HEIGHT = max(1080, recorder.RECORD_HEIGHT)
    recorder.RECORD_FPS = max(60, recorder.RECORD_FPS)
    recorder.ENABLE_KEY_SOUNDS = True
    cover = recorder.find_recording_image(song_dir)
    inputs = fingerprint_digest({
        "revision": 1, "difficulty": difficulty, "viewer": recorder.MAJDATA_VERSION,
        "score": file_fingerprint(maidata), "track": media_fingerprint(track),
        "cover": media_fingerprint(cover),
        "recording": [recorder.RECORD_WIDTH, recorder.RECORD_HEIGHT, recorder.RECORD_FPS,
                      recorder.RECORD_QUALITY, recorder.DEFAULT_TAP_SPEED, recorder.DEFAULT_TOUCH_SPEED],
    })
    cache = BuildCache(song_dir, difficulty)
    cached = difficulty_output_dir(song_dir, difficulty) / ".movie-cache" / "preview.mp4"
    if not force:
        candidates = []
        if cache.matches("movie_preview", inputs, [cached]):
            candidates.append(cached)
        existing = find_preview_video(str(song_dir), difficulty)
        if existing:
            preview = song_dir / existing
            if all(p.stat().st_mtime_ns <= preview.stat().st_mtime_ns
                   for p in (maidata, track, cover) if p):
                candidates.append(preview)
        for path in candidates:
            progress(.04, "正在检查已有录制并对齐音轨")
            try:
                offset = _align(path, song_dir, song, chart)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError,
                    ZeroDivisionError, subprocess.SubprocessError) as exc:
                print(f"跳过已有录制 {path.name}，{exc}")
                continue
            print(f"复用录制素材 {path.name}")
            return path, offset

    # 录制器按输入目录写入输出。用临时歌曲目录隔离，避免强制重录时改动用户的预览与偏移。
    progress(.06, "正在使用 MajdataViewX 录制谱面和键音")
    home = recorder.require_majdata_view()
    # 队列指定了同盘的临时目录，命令行直接调用时也要保证原子替换不跨盘。
    cached.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.gettempdir())
    if tmp.stat().st_dev != cached.parent.stat().st_dev:
        tmp = cached.parent
    end = max(n.time_sec + n.duration_sec for n in chart.notes) + song.first_offset
    expected = max(1, end + recorder.RECORDING_LEAD_IN_SECONDS)

    def recording(frame):
        seconds = frame / recorder.RECORD_FPS
        progress(.06 + .40 * min(1., seconds / expected),
                 f"正在录制谱面和键音  已录制 {int(seconds)} 秒")

    with tempfile.TemporaryDirectory(prefix="score-", dir=tmp) as folder:
        stage = Path(folder)
        for source in (maidata, track, cover):
            if source:
                shutil.copy2(source, stage / source.name)
        recorded = recorder.record_preview(home, stage, difficulty, keep_original=True,
                                            on_frame=recording)
        progress(.48, "正在对齐录制音轨和节奏条")
        offset = _align(recorded, stage, song, chart)
        recorded.replace(cached)
    cache.update("movie_preview", inputs, [cached])
    cache.save()
    return cached, offset


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出完整节奏解析视频")
    parser.add_argument("--song-dir", type=Path, required=True)
    parser.add_argument("--difficulty", type=int, required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    song_dir = args.song_dir.resolve()

    def progress(value, message):
        emit("progress", value=value, step=message)

    try:
        # align_audio 的解码函数直接调用 ffmpeg，便携包无需另装系统 FFmpeg。
        ffmpeg = require_binary("ffmpeg")
        os.environ["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + os.environ.get("PATH", "")
        preview, offset = prepare_preview(song_dir, args.difficulty, args.force, progress)
        progress(.5, "正在合成节奏解析视频")
        result = composer.export_movie(
            song_dir, args.difficulty, lambda value, message: progress(.5 + value * .49, message),
            preview_path=preview, offset_sec=offset,
        )
        emit("completed", moviePath=str(result.resolve()))
        return 0
    except Exception as exc:
        emit("error", message=str(exc), error_type=type(exc).__name__, traceback=traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
