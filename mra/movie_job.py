"""桌面端一键导出，直接录制实时预览和节奏分析界面。"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import traceback

from .desktop_backend import emit
from .difficulty import movie_cover_paths
from .export_movie import export_covers, export_movie
from .movie_settings import MovieSettings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出节奏解析视频和 B 站投稿封面")
    parser.add_argument("--song-dir", type=Path, required=True)
    parser.add_argument("--difficulty", type=int, required=True)
    parser.add_argument("--output-dir", type=Path, help="直接保存解析视频的文件夹")
    parser.add_argument("--output-name", help=argparse.SUPPRESS)
    parser.add_argument("--screen-name", help=argparse.SUPPRESS)
    parser.add_argument("--keep-both", action="store_true", help="同名时保留旧成片并自动编号")
    parser.add_argument("--covers-only", action="store_true", help="只制作 16:9 和 4:3 封面，不录制视频")
    parser.add_argument("--cover-start-seconds", type=float,
                        help="封面节奏段起点（谱面秒数），自动对齐最近的节奏点。省略时自动选段")
    parser.add_argument("--force", action="store_true", help=argparse.SUPPRESS)  # 兼容旧命令，每次均直录
    defaults = MovieSettings()
    video = parser.add_argument_group("节奏解析视频导出设置")
    video.add_argument("--width", type=int, default=defaults.width, help="成片宽度，与高度一起指定偶数像素，默认跟随屏幕")
    video.add_argument("--height", type=int, default=defaults.height, help="成片高度，与宽度一起指定偶数像素，默认跟随屏幕")
    video.add_argument("--fps", type=int, default=defaults.fps, help="成片帧率，24 至 120，默认 60")
    video.add_argument("--quality", default=defaults.quality, help="画质，balanced、high 或 maximum，默认跟随运行设置")
    video.add_argument("--strip-zoom", type=float, default=1., help="节奏条高度比例，0.5 至 2，默认 1")
    video.add_argument("--strip-height", type=int, default=defaults.strip_height,
                       help="节奏条高度（界面逻辑像素），0 表示跟随 --strip-zoom")
    video.add_argument("--key-volume", type=int, default=defaults.key_volume,
                       help="键音音量百分比，0 至 200，默认 100，0 关闭键音")
    args = parser.parse_args(argv)
    song_dir = args.song_dir.resolve()

    def progress(value, message):
        emit("progress", value=value, step=message)

    try:
        settings = MovieSettings(width=args.width, height=args.height, fps=args.fps, quality=args.quality,
                                 strip_height=args.strip_height, key_volume=args.key_volume)
        options = {}
        if args.output_name:
            options["output_name"] = args.output_name
        if args.keep_both:
            options["keep_both"] = True
        if args.cover_start_seconds is not None:
            options["cover_start_seconds"] = args.cover_start_seconds
        if args.covers_only:
            if settings != defaults:
                raise ValueError("仅导出封面时请移除视频导出设置")
            progress(.1, "正在制作 B 站投稿封面")
            paths = export_covers(song_dir, args.difficulty, args.output_dir, **options)
            emit("completed", coverPaths={key: str(path.resolve()) for key, path in paths.items()})
            return 0
        if settings != defaults:
            options["settings"] = settings
        if args.strip_zoom != 1:
            options["strip_zoom"] = args.strip_zoom
        if args.screen_name:
            options["screen_name"] = args.screen_name
        # 播放器和交换链采集在同一 Qt 线程，播放时钟独立于显示器刷新率。
        os.environ.setdefault("QSG_RENDER_LOOP", "basic")
        os.environ.setdefault("QSG_NO_VSYNC", "1")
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
