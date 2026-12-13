#!/usr/bin/env python3
"""预渲染节奏滚动条视频。

视频只承载节奏条画面，时间零点就是谱面零点，不包含 PV 的音频对齐偏移。
先把完整节奏条绘制成高分辨率 PNG，再按变速 BPM 时间线逐帧裁切并送给 FFmpeg。
该文件供双视频播放器使用；当前 HTML 默认使用分段 SVG，双视频实现保留在模板中。

绘制细节在 visualize.py；本模块负责把长条图变成视频：帧率/分辨率/判定线等
STRIP_VIDEO_* 常量定义于文件头部，改动它们会改变源指纹并使旧缓存自动失效。
编码输出先写 .tmp.mp4 临时文件，成功后再原子替换为最终视频，并用 JSON 元数据
记录实际文件名、规格与指纹，供 strip_video_path / strip_video_is_current 复用。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .difficulty import (
    DIFFICULTY_NAMES,
    default_target_difficulties,
    difficulty_output_path,
    legacy_difficulty_path,
    meter_file_path,
    strip_svg_path,
    sweep_maidata_path,
)
from .ffmpeg_capabilities import require_binary
from .meter import load_meter_map
from .simai_parser import parse_maidata, time_to_beat
from .song_library import PROJECT_ROOT, find_song_dirs
from .sweep_marks import apply_sweep_maidata
from .visualize import (
    LABEL_AREA_H,
    LABEL_GAP,
    NOTE_AREA_H,
    PAD_X,
    PX_PER_BEAT,
    compute_rhythm_events,
    ensure_sweep_maidata_for_song,
    render_compact_strip_png,
    render_strip_svg,
    row_width_px,
)


# 页面中节奏条的逻辑缩放与旧 SVG/WebGL 方案保持一致。
SVG_SCALE = 1.8

# 120 fps 保证高刷屏播放时不会先天缺帧。编码画面使用 2 倍超采样，浏览器再
# 按逻辑尺寸显示：既保留旧 SVG/WebGL 在 DPR=2 屏幕上的锐度，也让 yuv420p
# 的色度分辨率在缩小后仍接近每个 CSS 像素一份颜色信息。
STRIP_VIDEO_FPS = 120
STRIP_VIDEO_SUPERSAMPLE = 2
# 逻辑宽取旧页面铺满常见窗口的基准宽度；逻辑高 = 各可视化区段高度之和
# （音符区+标签间隔+标签区）× SVG_SCALE，让视频内节奏条比例与 SVG 页面一致。
STRIP_VIDEO_LOGICAL_WIDTH = 2048
STRIP_VIDEO_LOGICAL_HEIGHT = int(round(
    (NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H) * SVG_SCALE
))
# 实际编码尺寸 = 逻辑尺寸 × 超采样，直接用于 FFmpeg -s；RASTER_SCALE 则是
# 同一逻辑坐标换算到光栅像素的总放大倍数（SVG 缩放 × 超采样）。
STRIP_VIDEO_WIDTH = STRIP_VIDEO_LOGICAL_WIDTH * STRIP_VIDEO_SUPERSAMPLE
STRIP_VIDEO_HEIGHT = STRIP_VIDEO_LOGICAL_HEIGHT * STRIP_VIDEO_SUPERSAMPLE
STRIP_VIDEO_RASTER_SCALE = SVG_SCALE * STRIP_VIDEO_SUPERSAMPLE

# 2048px 视口下旧页面的判定圆位置。更窄的窗口通过平移视频适配，不缩放画面。
STRIP_VIDEO_MARKER_X = STRIP_VIDEO_LOGICAL_WIDTH * 0.168
# 片尾额外保留 8 秒：最后一个音符滚出画面后仍有一段静止背景，便于循环或淡出。
STRIP_VIDEO_TAIL_SECONDS = 8.0
# 产物格式版本：编码规格或画面布局变化时递增，让旧缓存（元数据指纹）失配后重建。
STRIP_VIDEO_FORMAT_VERSION = 3


def strip_video_path(song_dir, diff_id):
    """优先返回元数据指定的有效 MP4，否则返回默认输出路径。

    只接受当前目录中的文件名，避免元数据中的路径越出难度输出目录。
    允许动态文件名是为了兼容 Windows 下旧视频仍被浏览器占用的情况。
    """
    directory = difficulty_output_path(song_dir, diff_id, "strip", "")
    metadata = load_strip_video_metadata(song_dir, diff_id)
    if metadata:
        filename = metadata.get("filename")
        if (
            isinstance(filename, str)
            and Path(filename).name == filename
            and filename.lower().endswith(".mp4")
        ):
            active = directory / filename
            if active.is_file():
                return active
    return directory / "strip_video.mp4"


def strip_video_metadata_path(song_dir, diff_id):
    """定位保存帧率、尺寸、源指纹和实际视频文件名的 JSON。"""
    return difficulty_output_path(song_dir, diff_id, "strip", "strip_video.json")


def load_strip_video_metadata(song_dir, diff_id):
    """读取元数据字典；缺失或解析失败时返回 None，让调用方重新生成。"""
    path = strip_video_metadata_path(song_dir, diff_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _source_fingerprint(song_dir: Path, diff_id: int) -> str:
    """计算影响画面的配置及谱面、扫键、拍号文件内容摘要，缺失文件也参与签名。"""
    digest = hashlib.sha256()
    digest.update(json.dumps({
        "version": STRIP_VIDEO_FORMAT_VERSION,
        "difficulty": diff_id,
        "fps": STRIP_VIDEO_FPS,
        "width": STRIP_VIDEO_WIDTH,
        "height": STRIP_VIDEO_HEIGHT,
        "logical_width": STRIP_VIDEO_LOGICAL_WIDTH,
        "logical_height": STRIP_VIDEO_LOGICAL_HEIGHT,
        "supersample": STRIP_VIDEO_SUPERSAMPLE,
        "marker_x": STRIP_VIDEO_MARKER_X,
        "raster_scale": STRIP_VIDEO_RASTER_SCALE,
        "tail": STRIP_VIDEO_TAIL_SECONDS,
    }, sort_keys=True).encode("utf-8"))
    sources = (
        song_dir / "maidata.txt",
        sweep_maidata_path(song_dir, diff_id),
        meter_file_path(song_dir, diff_id),
    )
    for path in sources:
        digest.update(str(path.name).encode("utf-8"))
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"<missing>")
    return digest.hexdigest()


def strip_video_is_current(song_dir, diff_id, fingerprint=None):
    """检查视频存在且源指纹、格式版本、输出规格与当前配置一致。"""
    video_path = strip_video_path(song_dir, diff_id)
    metadata = load_strip_video_metadata(song_dir, diff_id)
    if not video_path.is_file() or not metadata:
        return False
    expected = fingerprint or _source_fingerprint(Path(song_dir), diff_id)
    return (
        metadata.get("version") == STRIP_VIDEO_FORMAT_VERSION
        and metadata.get("fingerprint") == expected
        and metadata.get("fps") == STRIP_VIDEO_FPS
        and metadata.get("width") == STRIP_VIDEO_WIDTH
        and metadata.get("height") == STRIP_VIDEO_HEIGHT
        and metadata.get("logical_width") == STRIP_VIDEO_LOGICAL_WIDTH
        and metadata.get("logical_height") == STRIP_VIDEO_LOGICAL_HEIGHT
        and metadata.get("supersample") == STRIP_VIDEO_SUPERSAMPLE
        and math.isclose(
            float(metadata.get("marker_x", -1)),
            STRIP_VIDEO_MARKER_X,
            abs_tol=1e-6,
        )
    )


def _build_scroll_timeline(chart):
    """构建谱面秒数到原始 SVG 横坐标的采样时间线。

    返回等长的 times/positions 列表；positions 是视口左边应裁切的位置，可为负。
    在固定 0.1 秒网格之外插入每个 BPM 变化点，使后续线性插值不会跨越变速拐点。
    尾部延长固定秒数让最后的音符离开画面；播放器负责减去音频偏移再定位视频。
    """
    timeline = chart.bpm_timeline
    chart_duration = max(
        (note.time_sec + note.duration_sec for note in chart.notes),
        default=0.0,
    )
    end_t = chart_duration + STRIP_VIDEO_TAIL_SECONDS
    key_times = {0.0, end_t}
    for time_sec, _bpm in timeline:
        if 0.0 <= time_sec <= end_t:
            key_times.add(float(time_sec))
    # 固定 0.1 秒的均匀网格补足变速段内"曲速恒定"导致的稀疏采样；网格点与
    # BPM 拐点合并排序后，线性插值不会跨过任何变速拐点。
    sample_step = 0.1
    sample_count = int(math.ceil(end_t / sample_step))
    for index in range(sample_count + 1):
        key_times.add(min(end_t, index * sample_step))

    marker_in_svg_pixels = STRIP_VIDEO_MARKER_X / SVG_SCALE
    # 音符在 SVG 中的坐标减去判定线坐标，得到这一时刻的裁切起点；
    # 此处保持 SVG 像素单位，写帧时才乘上包含超采样的光栅缩放系数。
    times = sorted(key_times)
    positions = [
        time_to_beat(time_sec, timeline) * PX_PER_BEAT
        + PAD_X
        - marker_in_svg_pixels
        for time_sec in times
    ]
    return times, positions


def _frame_positions(times, positions, fps=STRIP_VIDEO_FPS):
    """按 frame_index / fps 的秒数线性插值，返回每个编码帧对应的 SVG 裁切位置。

    时间列表应已排序且与位置列表等长。游标只向前推进，避免每帧从头搜索；
    帧数向上取整覆盖尾部时间，重复时间点则直接采用该段起点的位置。
    """
    if not times or len(times) != len(positions):
        raise ValueError("invalid strip-video timeline")
    end_t = times[-1]
    total_frames = max(1, int(math.ceil(end_t * fps)))
    result = []
    sample_index = 0
    for frame_index in range(total_frames):
        time_sec = frame_index / fps
        # 帧时间单调递增，游标只向前走：跳过所有整体早于当前帧的采样点后，
        # 当前帧必落在 times[i]..times[i+1] 区间内，可安全做线性插值。
        while (
            sample_index < len(times) - 2
            and times[sample_index + 1] < time_sec
        ):
            sample_index += 1
        # 越过末尾采样点后固定在最后位置：相当于片尾只剩静止背景等待播放结束。
        if sample_index >= len(times) - 1:
            position = positions[-1]
        else:
            t0, t1 = times[sample_index], times[sample_index + 1]
            p0, p1 = positions[sample_index], positions[sample_index + 1]
            fraction = 0.0 if t1 <= t0 else (time_sec - t0) / (t1 - t0)
            position = p0 + (p1 - p0) * fraction
        result.append(position)
    return result


# 保留第一版视频实现使用的旧函数名，兼容已有调用方。
_gen_ffmpeg_crop_expr = _frame_positions


def _background_frame(numpy_module):
    """创建 RGBA 底图；裁切超出源图的区域保持音符区深色、标签区白色。"""
    frame = numpy_module.empty(
        (STRIP_VIDEO_HEIGHT, STRIP_VIDEO_WIDTH, 4),
        dtype=numpy_module.uint8,
    )
    note_bottom = min(
        STRIP_VIDEO_HEIGHT,
        int(round(NOTE_AREA_H * STRIP_VIDEO_RASTER_SCALE)),
    )
    # 分界高度按超采样后的实际像素换算；上段音符区用与 visualize 一致的深色
    # (10,10,20) 填充、下段标签区纯白：裁切越界时露出可控底色而不是杂色。
    frame[:note_bottom, :, :] = (10, 10, 20, 255)
    frame[note_bottom:, :, :] = (255, 255, 255, 255)
    return frame


def _render_frames_to_video(
    strip_png_path,
    frame_positions,
    output_path,
    strip_width,
    strip_height,
    ffmpeg_bin="ffmpeg",
):
    """将长条 PNG 按位置序列裁成固定尺寸 RGBA 帧，经标准输入送入 FFmpeg。

    strip_width 与 frame_positions 均按原 SVG 像素计；实际图片按光栅比例放大，
    高度使用统一视频常量，strip_height 为保留参数。成功时返回实际 MP4 路径，
    编码失败时终止子进程并清理临时输出，不发布未完成的视频。
    """
    import numpy as np
    from PIL import Image

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output_path.with_name(output_path.stem + ".tmp.mp4")

    with Image.open(strip_png_path) as opened:
        strip_image = opened.convert("RGBA")
        expected_size = (
            int(round(strip_width * STRIP_VIDEO_RASTER_SCALE)),
            STRIP_VIDEO_HEIGHT,
        )
        if strip_image.size != expected_size:
            strip_image = strip_image.resize(expected_size, Image.Resampling.LANCZOS)
        strip_pixels = np.asarray(strip_image)

    image_width = strip_pixels.shape[1]
    background = _background_frame(np)
    frame = background.copy()
    # FFmpeg 命令组装：从标准输入（-i -）逐帧喂入 RGBA rawvideo，-s/-r 声明
    # 输入布局与帧率；输出固定 libx264 + yuv420p，保证浏览器可直接解码播放。
    command = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-s",
        f"{STRIP_VIDEO_WIDTH}x{STRIP_VIDEO_HEIGHT}",
        "-pix_fmt",
        "rgba",
        "-r",
        str(STRIP_VIDEO_FPS),
        "-i",
        "-",
        "-an",
        # 输出编码：软件 libx264（无需硬件探测，预渲染稳定可复现），动画专用
        # tune + crf 12 接近无损，适合线条清晰的节奏条画面。
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-tune",
        "animation",
        "-crf",
        "12",
        "-pix_fmt",
        "yuv420p",
        # 恒定 GOP：每整秒一个关键帧（-g 与 -keyint_min 都等于帧率），并关闭
        # 场景切换检测（-sc_threshold 0），保证任意秒级跳转都有独立可解码关键帧。
        "-g",
        str(STRIP_VIDEO_FPS),
        "-keyint_min",
        str(STRIP_VIDEO_FPS),
        "-sc_threshold",
        "0",
        # faststart 把 MP4 moov 索引前移，播放器无需下载完整文件即可起播。
        "-movflags",
        "+faststart",
        str(temporary_output),
    ]

    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    report_every = max(1, len(frame_positions) // 20)
    try:
        assert process.stdin is not None
        for frame_index, source_position in enumerate(frame_positions):
            frame[:, :, :] = background
            crop_x = int(round(source_position * STRIP_VIDEO_RASTER_SCALE))
            source_left = max(0, crop_x)
            source_right = min(image_width, crop_x + STRIP_VIDEO_WIDTH)
            # 同时裁住源区间和目标区间：负起点表示开场左侧留白，尾部越界
            # 则保留底图，不让 NumPy 负索引意外从源图末端取像素。
            if source_right > source_left:
                target_left = max(0, -crop_x)
                copy_width = source_right - source_left
                frame[:, target_left:target_left + copy_width, :] = (
                    strip_pixels[:, source_left:source_right, :]
                )
            process.stdin.write(frame.tobytes())
            if (
                (frame_index + 1) % report_every == 0
                or frame_index + 1 == len(frame_positions)
            ):
                percent = (frame_index + 1) / len(frame_positions) * 100
                print(
                    f"    strip 视频: {frame_index + 1}/"
                    f"{len(frame_positions)} ({percent:.0f}%)",
                    flush=True,
                )
        process.stdin.close()
        stderr_bytes = process.stderr.read() if process.stderr else b""
        return_code = process.wait()
        if return_code:
            message = stderr_bytes.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"ffmpeg 编码失败 (exit {return_code}): {message[-1000:]}"
            )
        try:
            os.replace(temporary_output, output_path)
            actual_output = output_path
        except PermissionError:
            # Windows 可能锁定浏览器正在播放的旧文件；改用唯一名称保留成品，
            # 再由元数据指向新文件，已有页面仍可继续读取旧视频。
            actual_output = output_path.with_name(
                f"strip_video.{time.time_ns()}.mp4"
            )
            os.replace(temporary_output, actual_output)
        return actual_output
    except BaseException:
        # 统一失败清理：终止仍在运行的 FFmpeg（避免残留进程占住管道），删除未
        # 发布成品的 .tmp.mp4，再把异常原样抛出，确保不留下半成品视频。
        if process.poll() is None:
            process.kill()
            process.wait()
        temporary_output.unlink(missing_ok=True)
        raise


def render_strip_video(song_dir, diff_id=5, force=False):
    """生成单个难度的无声节奏条视频并保存元数据，返回实际视频路径字符串。

    输入不满足要求或已有缓存时返回 None。数据流是谱面→节奏事件→人工扫键覆盖
    与拍号信息→完整 PNG→逐帧编码；临时 PNG 无论成功失败都会删除。
    """
    song_root = Path(song_dir)
    maidata_path = song_root / "maidata.txt"
    if not maidata_path.is_file():
        print("  无 maidata.txt, 跳过")
        return None

    # 指纹缓存：源内容与生成参数未变时直接跳过整条渲染流水线（返回 None 表示
    # 无需重做）；force=True 则绕过该检查强制重建。
    fingerprint = _source_fingerprint(song_root, diff_id)
    if not force and strip_video_is_current(song_root, diff_id, fingerprint):
        return None

    song = parse_maidata(str(maidata_path))
    if diff_id not in song.charts:
        print(f"  无难度 {DIFFICULTY_NAMES.get(diff_id, diff_id)}, 跳过")
        return None
    chart = song.charts[diff_id]
    if not chart.notes:
        return None

    ensure_sweep_maidata_for_song(song_root, song, diff_id)
    # 自动创建扫键标记后重新计算指纹，使首次产物记录的是实际使用的输入。
    fingerprint = _source_fingerprint(song_root, diff_id)
    output_path = strip_video_path(song_root, diff_id)

    # 谱面 → 渲染数据流：最长音符结束时刻换算成总拍数，用于定长 SVG/PNG 宽度、
    # 拍号映射（load_meter_map）与下方各渲染入口。
    chart_duration = max(
        (note.time_sec + note.duration_sec for note in chart.notes),
        default=0.0,
    )
    total_beats = time_to_beat(chart_duration, chart.bpm_timeline)
    meter_map = load_meter_map(song_root, diff_id, total_beats)
    rhythm_events = compute_rhythm_events(chart)
    sweep_result = apply_sweep_maidata(rhythm_events, song_root, diff_id)
    for warning in sweep_result.warnings:
        print(f"  扫键标记警告: {warning}")

    # SVG 复用策略：缺新版文件时兼容旧版 _strip.svg；force 或两者皆缺才重画，
    # 新产物一律落回标准 strip 路径，供下面 PNG 渲染读取同一份长条图。
    svg_path = strip_svg_path(song_root, diff_id)
    legacy_svg = legacy_difficulty_path(song_root, diff_id, "_strip.svg")
    if not svg_path.exists() and legacy_svg.exists():
        svg_path = legacy_svg
    if force or not svg_path.exists():
        svg_path = strip_svg_path(song_root, diff_id)
        svg_path.parent.mkdir(parents=True, exist_ok=True)
        render_strip_svg(
            rhythm_events,
            total_beats,
            song.bpm,
            chart,
            str(svg_path),
            f"{song.title} ({DIFFICULTY_NAMES.get(diff_id, diff_id)})",
            row_beats=int(math.ceil(total_beats)),
            compact=True,
            meter_map=meter_map,
        )

    # 完整长条 PNG 的尺寸：高度为各区段高度之和；宽度为单行行宽 × 所需行数
    # （≈ 总拍数向上取整）。滚动视频运行时只按帧裁取其中宽度固定的一列窗口。
    strip_height = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H
    strip_width = row_width_px(int(math.ceil(total_beats)))
    # PNG 临时文件生命周期：delete=False 先取得独占文件名并立刻关闭句柄
    # （Windows 下边写边读会被占用锁）；产物全部写入该路径，最后在 finally 中
    # 删除；视频成品则经 .tmp.mp4 → os.replace 原子发布到最终路径。
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temporary:
        png_path = Path(temporary.name)

    try:
        print(
            f"  渲染高清 strip PNG "
            f"({int(round(strip_width * STRIP_VIDEO_RASTER_SCALE))}"
            f"x{STRIP_VIDEO_HEIGHT})..."
        )
        render_compact_strip_png(
            rhythm_events,
            total_beats,
            song.bpm,
            chart,
            str(png_path),
            meter_map=meter_map,
            raster_scale=STRIP_VIDEO_RASTER_SCALE,
        )
        times, positions = _build_scroll_timeline(chart)
        frame_positions = _frame_positions(times, positions)
        print(
            f"  编码 {STRIP_VIDEO_FPS}fps / "
            f"{STRIP_VIDEO_WIDTH}x{STRIP_VIDEO_HEIGHT} / "
            f"{len(frame_positions)} 帧 → {output_path.name}..."
        )
        actual_output = _render_frames_to_video(
            png_path,
            frame_positions,
            output_path,
            strip_width,
            strip_height,
            require_binary("ffmpeg"),
        )
        metadata = {
            "version": STRIP_VIDEO_FORMAT_VERSION,
            "fingerprint": fingerprint,
            "fps": STRIP_VIDEO_FPS,
            "width": STRIP_VIDEO_WIDTH,
            "height": STRIP_VIDEO_HEIGHT,
            "logical_width": STRIP_VIDEO_LOGICAL_WIDTH,
            "logical_height": STRIP_VIDEO_LOGICAL_HEIGHT,
            "supersample": STRIP_VIDEO_SUPERSAMPLE,
            "marker_x": STRIP_VIDEO_MARKER_X,
            "duration": len(frame_positions) / STRIP_VIDEO_FPS,
            "filename": actual_output.name,
        }
        metadata_path = strip_video_metadata_path(song_root, diff_id)
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        # 清理历史动态命名产生的旧 MP4；被浏览器占用而删除失败的留到下次再试。
        for obsolete in actual_output.parent.glob("strip_video*.mp4"):
            if obsolete == actual_output:
                continue
            try:
                obsolete.unlink()
            except OSError:
                # 已打开的浏览器仍可能占用旧文件，留待后续生成时清理。
                pass
        print(f"  → {actual_output}")
        return str(actual_output)
    finally:
        png_path.unlink(missing_ok=True)


def available_chart_difficulties(song_dir):
    """从实际谱面中选出默认目标难度，缺少 maidata 时返回空列表。"""
    maidata = Path(song_dir) / "maidata.txt"
    if not maidata.is_file():
        return []
    return default_target_difficulties(parse_maidata(str(maidata)).charts)


def main():
    """批量生成选定歌曲的默认或指定难度，汇总异常并返回命令行退出码。"""
    parser = argparse.ArgumentParser(description="预渲染节奏滚动条视频")
    parser.add_argument("-i", "--input", default=None, help="歌曲根目录")
    parser.add_argument("-d", "--dir", default=None, help="只处理指定曲目名")
    parser.add_argument(
        "-diff",
        "--difficulty",
        type=int,
        default=None,
        help="难度 ID；不指定则默认只处理 MASTER/Re:MASTER",
    )
    parser.add_argument("-f", "--force", action="store_true", help="强制重新生成")
    args = parser.parse_args()

    base_dir = os.path.abspath(args.input) if args.input else str(PROJECT_ROOT)
    if not os.path.isdir(base_dir):
        print(f"错误: {base_dir} 不存在")
        return 1
    songs = find_song_dirs(base_dir, args.dir)
    if not songs:
        print(f"在 {base_dir} 下未找到含 maidata.txt 的目录")
        return 1

    difficulty_label = (
        DIFFICULTY_NAMES.get(args.difficulty, args.difficulty)
        if args.difficulty is not None
        else "默认 MASTER/Re:MASTER"
    )
    print(f"发现 {len(songs)} 首歌曲, {difficulty_label}\n")
    failures = 0
    for song_dir, song_id in songs:
        difficulties = (
            [args.difficulty]
            if args.difficulty is not None
            else available_chart_difficulties(song_dir)
        )
        if not difficulties:
            print(f"  [{song_id}] 未发现可生成的谱面难度")
            failures += 1
            continue
        for difficulty in difficulties:
            try:
                result = render_strip_video(
                    song_dir,
                    difficulty,
                    force=args.force,
                )
                if result is None:
                    print(
                        f"  [{song_id}] "
                        f"{DIFFICULTY_NAMES.get(difficulty, difficulty)} "
                        "strip 视频已是最新"
                    )
            except Exception as exc:
                import traceback

                print(
                    f"  [{song_id}] "
                    f"{DIFFICULTY_NAMES.get(difficulty, difficulty)} ✗ {exc}"
                )
                traceback.print_exc()
                failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
