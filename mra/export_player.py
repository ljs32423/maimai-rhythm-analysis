#!/usr/bin/env python3
"""把共享节奏绘图原语导出为原生桌面播放器可读取的 JSON 文件。

scene.json 保存像素坐标和绘制样式，manifest 保存歌曲、媒体、拍号及变速
信息。导出复用 visualize 的分析与布局结果，确保桌面和网页显示同一套节奏。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from .difficulty import (
    DIFFICULTY_NAMES,
    MOVIE_COVER_SIZES,
    default_target_difficulties,
    find_preview_video,
    legacy_difficulty_path,
    meter_file_path,
    offset_file_path,
    player_manifest_path,
    player_scene_path,
    sweep_source_path,
)
from .meter import ensure_meter_file, load_meter_map
from .simai_parser import parse_maidata, time_to_beat
from .song_library import PROJECT_ROOT, find_song_dirs
from .visualize import (
    AnalysisContext,
    LABEL_AREA_H,
    LABEL_GAP,
    LONG_IMAGE_EXTRA_MEASURES,
    NOTE_AREA_H,
    PAD_X,
    PX_PER_BEAT,
    VISUAL_BUILD_REVISION,
    _prim_x_bounds,
    build_primitives,
    compute_rhythm_events,
    row_width_px,
)
from .sweeps import apply_sweep_marks

# schema 用于播放器格式兼容；revision 用于格式未变时使旧导出缓存失效。
SCHEMA_VERSION = 1
EXPORTER_REVISION = 6


def _sha256(path: Path) -> str | None:
    """分块计算文件内容摘要；缺失文件返回 None，避免一次读入大文件。"""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(path: Path | None, base: Path) -> str | None:
    """生成以 manifest 目录为基准的相对路径，并统一使用正斜杠。"""
    if path is None:
        return None
    return Path(os.path.relpath(path, base)).as_posix()


def _find_cover(song_dir: Path) -> Path | None:
    """先按约定文件名选封面，再从歌曲目录直属图片中选择候选。"""
    preferred = ("bg.png", "bg.jpg", "bg.jpeg", "cover.png", "cover.jpg", "jacket.png", "jacket.jpg")
    files = {path.name.casefold(): path for path in song_dir.iterdir() if path.is_file()}
    for name in preferred:
        if name in files:
            return files[name]
    # 导出到歌曲本身的目录时，不能把上一次的投稿封面当成原曲绘。
    generated = tuple(f"_封面_{ratio}.jpg" for ratio in MOVIE_COVER_SIZES)
    for name, path in files.items():
        if not name.endswith(generated) and path.suffix.casefold() in {".png", ".jpg", ".jpeg", ".webp"}:
            return path
    return None


def _read_offset(song_dir: Path, difficulty: int) -> tuple[float, Path | None]:
    """读取视频偏移秒数和来源路径，优先难度目录下的新格式文件。

    缺失、无法读取或内容不是数字时偏移回退为 0；仍保留已有文件路径，
    使其修复后的内容能参与下一次导出的缓存失效判断。
    """
    modern = offset_file_path(song_dir, difficulty)
    legacy = legacy_difficulty_path(song_dir, difficulty, "_offset.txt")
    path = modern if modern.is_file() else legacy if legacy.is_file() else None
    if path is None:
        return 0.0, None
    try:
        return float(path.read_text(encoding="utf-8").strip()), path
    except (OSError, ValueError):
        return 0.0, path


def _serialize_primitive(primitive: tuple, order: int) -> dict[str, Any]:
    """将按类型约定参数顺序的绘图元组转成具名字段，坐标单位为像素。

    order 保存原始绘制顺序，横向范围供播放器筛选可见图元；折线的 x1
    同时是线段端点字段。遇到未知类型直接报错，避免悄悄漏画元素。
    """
    kind = primitive[0]
    bounds = _prim_x_bounds(primitive) or (0.0, 0.0)
    result: dict[str, Any] = {
        "type": kind,
        "order": order,
        "x0": round(float(bounds[0]), 4),
        "x1": round(float(bounds[1]), 4),
    }
    if kind == "rect":
        _, x, y, width, height, fill, alpha = primitive
        result.update(x=x, y=y, width=width, height=height, fill=fill, alpha=alpha)
    elif kind == "line":
        _, x1, y1, x2, y2, stroke, stroke_width = primitive
        result.update(x1=x1, y1=y1, x2=x2, y2=y2, stroke=stroke,
                      stroke_width=stroke_width)
    elif kind == "dot":
        _, x, y, radius, fill = primitive
        result.update(x=x, y=y, radius=radius, fill=fill)
    elif kind in {"circle", "diamond"}:
        _, x, y, radius, fill, stroke, stroke_width = primitive
        result.update(x=x, y=y, radius=radius, fill=fill, stroke=stroke,
                      stroke_width=stroke_width)
    elif kind in {"ring", "diamond_ring"}:
        _, x, y, radius, stroke, stroke_width, dash = primitive
        result.update(x=x, y=y, radius=radius, stroke=stroke,
                      stroke_width=stroke_width, dash=dash)
    elif kind == "star":
        _, x, y, radius, fill = primitive
        result.update(x=x, y=y, radius=radius, fill=fill)
    elif kind == "tri":
        _, x, y, size, fill = primitive
        result.update(x=x, y=y, size=size, fill=fill)
    elif kind == "text":
        _, x, y, text, fill, font_size, weight, style, anchor = primitive
        result.update(x=x, y=y, text=str(text), fill=fill, font_size=font_size,
                      weight=weight, style=style, anchor=anchor,
                      font_family="SimHei,Microsoft YaHei,Noto Sans CJK SC,DejaVu Sans")
    else:
        raise ValueError(f"Unsupported primitive type: {kind}")
    return result


def _file_fingerprints(song_dir: Path, difficulty: int,
                       preview: Path | None, offset: Path | None) -> dict[str, Any]:
    """生成本次导出的输入指纹，用于判断已有 manifest 是否可复用。

    谱面、扫键、拍号和偏移按内容哈希；体积较大的视频用大小及纳秒修改
    时间识别变更。导出器版本也纳入比较，布局更新后可强制刷新旧缓存。
    """
    maidata = song_dir / "maidata.txt"
    meter = meter_file_path(song_dir, difficulty)
    sweep = sweep_source_path(song_dir, difficulty)
    result: dict[str, Any] = {
        "exporter_revision": EXPORTER_REVISION,
        "visual_revision": VISUAL_BUILD_REVISION,
        "maidata_sha256": _sha256(maidata),
        "sweep_sha256": _sha256(sweep),
        "meter_sha256": _sha256(meter),
        "offset_sha256": _sha256(offset) if offset else None,
    }
    if preview and preview.is_file():
        stat = preview.stat()
        result["video"] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    else:
        result["video"] = None
    return result


def player_scene(song_root: Path, song, difficulty: int, *,
                 analysis: AnalysisContext | None = None,
                 live: bool = False) -> tuple[dict, dict]:
    """生成内存中的节奏条。缺少人工文件时使用默认拍号和自动扫键，实时模式保留编辑快照。"""
    chart = song.charts[difficulty]
    if not chart.notes:
        raise ValueError("此难度没有音符")
    # 媒体有效时长覆盖长按/滑条尾端；留白先补到下一小节，再添加完整小节。
    last_note_time = max(note.time_sec + note.duration_sec for note in chart.notes)
    last_note_beat = time_to_beat(last_note_time, chart.bpm_timeline)
    last_note_start_beat = max(
        time_to_beat(note.time_sec, chart.bpm_timeline) for note in chart.notes
    )
    meter_map = load_meter_map(song_root, difficulty, last_note_beat)
    folded_total_beats = meter_map.add_measures(last_note_beat, 1)
    total_beats = meter_map.add_measures(folded_total_beats, LONG_IMAGE_EXTRA_MEASURES)
    row_beats = max(1, int(math.ceil(total_beats)))

    if analysis is None:
        events = compute_rhythm_events(chart)
        sweep = apply_sweep_marks(events, song_root, difficulty)
        primitives, _ = build_primitives(
            events, row_beats, total_beats, song.bpm, chart, meter_map, timed=True,
        )
    else:
        sweep = analysis.sweep_result
        events = analysis.events
        primitives, _ = analysis.primitives(
            row_beats, total_beats, meter_map, timed=True,
        )
    serialized = [_serialize_primitive(primitive, order)
                  for order, primitive in enumerate(primitives)]
    # 按横向起点排序方便可见区检索；order 让消费者仍可恢复正确覆盖顺序。
    serialized.sort(key=lambda item: (item["x0"], item["order"]))
    scene = {
        "schema_version": SCHEMA_VERSION,
        "coordinate_system": "rhythm_strip_px",
        "width": row_width_px(row_beats),
        "height": NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H,
        "px_per_beat": PX_PER_BEAT,
        "pad_x": PAD_X,
        "total_beats": round(total_beats, 9),
        "primitive_count": len(serialized),
        "primitives": serialized,
    }

    # 每个变速点同时保存秒和拍位，播放器可在相邻节点间做线性换算。
    timings = [
        {
            "time_sec": round(float(time_sec), 9),
            "beat": round(float(time_to_beat(time_sec, chart.bpm_timeline)), 9),
            "bpm": float(bpm),
        }
        for time_sec, bpm in chart.bpm_timeline
    ]
    if not timings:
        timings = [{"time_sec": 0.0, "beat": 0.0, "bpm": float(song.bpm)}]
    return {
        **({"sweep_state": sweep} if live else {}),
        "schema_version": SCHEMA_VERSION,
        "timing": {
            "bpm_timeline": timings,
            # 定位和点击均使用原始秒数及拍位，同时押仍只有一个可选点。
            "rhythm_events": [(ev["time"], ev["beat"], bool(ev.get("is_sweep_start")))
                              for ev in events],
            # 最后一个音符若恰在终点小节线上，该小节仍有实际内容，需要编号。
            "measure_boundaries": [round(value, 9)
                                   for value in meter_map.numbered_boundaries(
                                       last_note_beat,
                                       include_end=math.isclose(
                                           last_note_start_beat, last_note_beat,
                                           rel_tol=0.0, abs_tol=1e-6,
                                       ),
                                   )],
            "meter_sections": meter_map.signature_sections(),
        },
        "scene": {
            "path": "scene.json",
            "width": scene["width"],
            "height": scene["height"],
            "px_per_beat": PX_PER_BEAT,
            "pad_x": PAD_X,
        },
    }, scene


def export_player(song_dir: str | Path, difficulty: int,
                  force: bool = False, *,
                  analysis: AnalysisContext | None = None) -> Path:
    """导出给定歌曲目录和难度，并返回生成或复用的 manifest 绝对路径。

    force 跳过输入指纹检查。analysis 可复用同一歌曲、同一难度在本次
    任务中的分析结果；调用方应保证该上下文对应当前输入，且未在缓存
    布局后修改事件。缺失谱面、难度或音符时直接报错。
    """
    song_root = Path(song_dir).resolve()
    maidata = song_root / "maidata.txt"
    if not maidata.is_file():
        raise FileNotFoundError(f"Missing maidata.txt: {song_root}")
    song = analysis.song if analysis is not None else parse_maidata(str(maidata))
    if difficulty not in song.charts:
        raise ValueError(f"{song.title} has no difficulty {difficulty}")
    chart = song.charts[difficulty]
    if not chart.notes:
        raise ValueError(f"{song.title} difficulty {difficulty} contains no notes")

    last_note_time = max(note.time_sec + note.duration_sec for note in chart.notes)
    if not meter_file_path(song_root, difficulty).is_file():
        ensure_meter_file(song_root, difficulty)
    preview_name = find_preview_video(str(song_root), difficulty)
    preview = song_root / preview_name if preview_name else None
    video_offset, offset_path = _read_offset(song_root, difficulty)
    fingerprints = _file_fingerprints(song_root, difficulty, preview, offset_path)
    manifest_path = player_manifest_path(song_root, difficulty)
    scene_path = player_scene_path(song_root, difficulty)
    # 两个产物都存在且格式与全部输入指纹一致时，避免重复分析与写文件。
    if not force and manifest_path.is_file() and scene_path.is_file():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (existing.get("schema_version") == SCHEMA_VERSION and
                    existing.get("input_fingerprints") == fingerprints):
                return manifest_path
        except (OSError, ValueError, TypeError):
            pass

    player, scene = player_scene(song_root, song, difficulty, analysis=analysis)
    # 首次遇到旧版扫键谱时，生成场景可能已将其迁移为 JSON。
    fingerprints = _file_fingerprints(song_root, difficulty, preview, offset_path)
    base = manifest_path.parent
    cover = _find_cover(song_root)
    manifest = {
        "song": {
            "title": song.title,
            "artist": song.artist,
            "genre": song.genre,
            "version": song.version,
            "folder": str(song_root),
        },
        "chart": {
            "difficulty_id": difficulty,
            "difficulty": DIFFICULTY_NAMES.get(difficulty, str(difficulty)),
            "level": str(chart.level),
            "designer": chart.designer,
        },
        "media": {
            "preview_video": _relative(preview, base),
            "cover": _relative(cover, base),
            "track": _relative(song_root / "track.mp3", base)
                     if (song_root / "track.mp3").is_file() else None,
            "duration_sec": round(last_note_time, 6),
            "video_offset_sec": round(video_offset, 6),
        },
        **player,
        "input_fingerprints": fingerprints,
    }

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    # scene 面向播放器流式读取且图元可能很多，用最紧凑的分隔符压缩体积；
    # manifest 保留缩进，便于人工检查歌曲、拍号与偏移等元信息。
    scene_path.write_text(json.dumps(scene, ensure_ascii=False, separators=(",", ":")) + "\n",
                          encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    return manifest_path


def main() -> int:
    """发现歌曲并导出所选难度；逐难度记录失败，最终用退出码报告结果。"""
    parser = argparse.ArgumentParser(description="导出原生桌面播放器数据")
    parser.add_argument("-i", "--input", default=None, help="歌曲根目录")
    parser.add_argument("-d", "--dir", default=None, help="只处理指定曲目名")
    parser.add_argument("-diff", "--difficulty", type=int, default=None, help="难度 ID")
    parser.add_argument("-f", "--force", action="store_true", help="强制重新导出")
    args = parser.parse_args()
    base_dir = os.path.abspath(args.input) if args.input else str(PROJECT_ROOT)
    songs = find_song_dirs(base_dir, args.dir)
    if not songs:
        print(f"在 {base_dir} 下未找到含 maidata.txt 的目录")
        return 1
    failures = 0
    for song_dir, song_id in songs:
        song = parse_maidata(str(Path(song_dir) / "maidata.txt"))
        difficulties = ([args.difficulty] if args.difficulty is not None else
                        default_target_difficulties(song.charts))
        for difficulty in difficulties:
            try:
                output = export_player(song_dir, difficulty, args.force)
                print(f"  [{song_id}] {DIFFICULTY_NAMES.get(difficulty, difficulty)} -> {output}")
            except Exception as exc:
                failures += 1
                print(f"  [{song_id}] {difficulty}: {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
