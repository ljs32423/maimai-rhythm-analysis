#!/usr/bin/env python3
"""供原生桌面应用调用的 JSON Lines 后端。

标准输出逐行发送结构化事件，成功步骤捕获的普通日志转到标准错误，便于解析进度。
此入口直接处理指定歌曲目录，并在同一进程中复用解析数据和绘图上下文。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Callable

from .align_audio import align_song
from .difficulty import find_preview_video
from .export_player import export_player
from .init_meter import process_song as init_meter
from .make_html import generate_html
from .render_preview import record_preview, require_majdata_view
from .simai_parser import parse_maidata
from .visualize import (AnalysisContext, prepare_analysis_context,
                        process_song as visualize_song)


def emit(event: str, **payload) -> None:
    """立即输出一条独立 JSON 事件，flush 让桌面端无需等待进程结束。"""
    print(json.dumps({"event": event, **payload}, ensure_ascii=False), flush=True)


def _captured(action: Callable[[], object]) -> tuple[object, str]:
    """执行旧模块并捕获两种输出流，返回 (结果, 日志)，避免污染事件协议。"""
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        result = action()
    return result, stream.getvalue().strip()


def _run_step(index: int, total: int, name: str,
              action: Callable[[], object],
              timings: dict[str, float] | None = None) -> object:
    """包装步骤的开始、完成和失败事件；index 从 1 开始，耗时单位为秒。

    成功后发送 0～1 的整体进度，异常记录耗时后继续抛给入口统一处理。
    """
    emit("step", name=name, status="started", index=index, total=total)
    started = time.perf_counter()
    try:
        result, details = _captured(action)
    except Exception:
        duration = time.perf_counter() - started
        if timings is not None:
            timings[name] = duration
        emit("step", name=name, status="failed", index=index, total=total,
             duration_sec=round(duration, 6))
        raise
    duration = time.perf_counter() - started
    if timings is not None:
        timings[name] = duration
    if details:
        print(details, file=sys.stderr)
    emit("progress", value=index / total, step=name,
         duration_sec=round(duration, 6))
    emit("step", name=name, status="completed", index=index, total=total,
         duration_sec=round(duration, 6))
    return result


def export_only(song_dir: Path, difficulty: int, force: bool) -> Path:
    """仅导出播放器数据，返回 manifest 路径，不触发完整分析链。"""
    return export_player(song_dir, difficulty, force)


def analyze(song_dir: Path, difficulty: int, force: bool,
            timeout: int, *, song=None, charts_only: bool = False) -> Path:
    """执行完整分析或仅导出节奏图和场景数据，返回播放器 manifest 路径。

    song 可传入已解析的谱面；force 控制可重建产物和对齐缓存，已有预览视频
    仍被复用。timeout 是等待录制的超时秒数，任一步骤异常会终止本次处理。
    """
    total = 3 if charts_only else 6
    timings: dict[str, float] = {}
    contexts: dict[int, AnalysisContext] = {}
    song = song or parse_maidata(str(song_dir / "maidata.txt"))
    _run_step(1, total, "meter", lambda: init_meter(song_dir, [difficulty]), timings)

    def render_rhythm():
        # 节奏图、对齐、HTML 和播放器导出共享该上下文，避免重复解析与布局。
        context = prepare_analysis_context(song_dir, difficulty, song=song)
        contexts[difficulty] = context
        return visualize_song(
            song_dir, song_dir.name, force, [difficulty],
            contexts=contexts, song=song,
        )

    stats = _run_step(
        2, total, "rhythm",
        render_rhythm,
        timings,
    )
    # visualize_song 不抛异常，而是把错误摘要放进返回字典；这里转成步骤失败，
    # 使异常路径与 _run_step 的统一事件协议一致。
    if isinstance(stats, dict) and (stats.get("error") or stats.get("errors")):
        raise RuntimeError(stats.get("error") or "; ".join(stats["errors"]))

    if charts_only:
        return _run_step(3, total, "player_export",
                         lambda: export_player(song_dir, difficulty, force,
                                               analysis=contexts[difficulty]), timings)

    def ensure_preview():
        # 仅录制缺失视频，强制重建分析数据并不意味着覆盖用户已有预览。
        if find_preview_video(str(song_dir), difficulty):
            return "existing"
        return record_preview(require_majdata_view(), song_dir, difficulty,
                              force=False, timeout=timeout)

    _run_step(3, total, "preview", ensure_preview, timings)

    def refresh_alignment():
        # 对齐失败必须在写入 HTML/manifest 前中止，防止固化过期偏移量。
        result = align_song(
            str(song_dir), song_dir.name, difficulty, force=force,
            analysis=contexts[difficulty],
        )
        if result is None:
            raise RuntimeError("audio alignment failed")
        return result

    _run_step(4, total, "alignment", refresh_alignment, timings)
    _run_step(5, total, "html",
              lambda: generate_html(
                  str(song_dir), song_dir.name, difficulty, 0.0,
                  analysis=contexts[difficulty], force=force,
              ), timings)
    return _run_step(6, total, "player_export",
                     lambda: export_player(
                         song_dir, difficulty, force,
                         analysis=contexts[difficulty],
                     ), timings)


def build_parser() -> argparse.ArgumentParser:
    """为完整分析与仅导出两个子命令提供一致的歌曲、难度及构建选项。"""
    parser = argparse.ArgumentParser(description="Maimai Rhythm Player backend")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("analyze", "export"):
        command = subparsers.add_parser(name)
        command.add_argument("--song-dir", required=True, type=Path)
        command.add_argument("--difficulty", required=True, type=int)
        command.add_argument("--force", action="store_true")
        command.add_argument("--json-progress", action="store_true")
        if name == "analyze":
            command.add_argument("--charts-only", action="store_true",
                                 help="仅生成节奏图和播放器数据，跳过视频录制与对齐")
        command.add_argument("--timeout", type=int, default=900)
    return parser


def main(argv: list[str] | None = None) -> int:
    """校验指定歌曲和难度，发送终态事件；成功返回 0，处理异常返回 1。"""
    args = build_parser().parse_args(argv)
    song_dir = args.song_dir.expanduser().resolve()
    emit("started", command=args.command, song_dir=str(song_dir),
         difficulty=args.difficulty)
    try:
        maidata = song_dir / "maidata.txt"
        if not maidata.is_file():
            raise FileNotFoundError(f"Missing maidata.txt: {maidata}")
        song = parse_maidata(str(maidata))
        if args.difficulty not in song.charts:
            raise ValueError(f"Difficulty {args.difficulty} is not present")
        if args.command == "export":
            manifest = export_only(song_dir, args.difficulty, args.force)
        else:
            manifest = analyze(
                song_dir, args.difficulty, args.force, args.timeout, song=song,
                charts_only=args.charts_only,
            )
        emit("completed", manifest=str(manifest), song=song.title,
             difficulty=args.difficulty)
        return 0
    except Exception as exc:
        emit("error", message=str(exc), error_type=type(exc).__name__,
             traceback=traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
