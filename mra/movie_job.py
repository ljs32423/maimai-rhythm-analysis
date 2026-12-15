"""桌面端一键导出，直接录制实时预览和节奏分析界面。"""
from __future__ import annotations

import argparse
from pathlib import Path
import traceback

from .desktop_backend import emit
from .difficulty import movie_cover_paths
from .export_movie import export_covers, export_movie


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出节奏解析视频和 B 站投稿封面")
    parser.add_argument("--song-dir", type=Path, required=True)
    parser.add_argument("--difficulty", type=int, required=True)
    parser.add_argument("--output-dir", type=Path, help="直接保存解析视频的文件夹")
    parser.add_argument("--strip-zoom", type=float, default=1., help="轨道高度比例，0.5 至 2，默认 1")
    parser.add_argument("--output-name", help=argparse.SUPPRESS)
    parser.add_argument("--keep-both", action="store_true", help="同名时保留旧成片并自动编号")
    parser.add_argument("--covers-only", action="store_true", help="只制作 16:9 和 4:3 封面，不录制视频")
    parser.add_argument("--force", action="store_true", help=argparse.SUPPRESS)  # 兼容旧命令，每次均直录
    args = parser.parse_args(argv)
    song_dir = args.song_dir.resolve()

    def progress(value, message):
        emit("progress", value=value, step=message)

    try:
        options = {}
        if args.output_name:
            options["output_name"] = args.output_name
        if args.keep_both:
            options["keep_both"] = True
        if args.covers_only:
            progress(.1, "正在制作 B 站投稿封面")
            paths = export_covers(song_dir, args.difficulty, args.output_dir, **options)
            emit("completed", coverPaths={key: str(path.resolve()) for key, path in paths.items()})
            return 0
        if args.strip_zoom != 1:
            options["strip_zoom"] = args.strip_zoom
        warnings = []
        result = export_movie(song_dir, args.difficulty, progress, output_dir=args.output_dir,
                              on_cover_warning=warnings.append, **options).resolve()
        if warnings:
            emit("completed", moviePath=str(result), coverWarning="；".join(warnings))
        else:
            emit("completed", moviePath=str(result),
                 coverPaths={key: str(path) for key, path in movie_cover_paths(result).items()})
        return 0
    except Exception as exc:
        emit("error", message=str(exc), error_type=type(exc).__name__, traceback=traceback.format_exc())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
