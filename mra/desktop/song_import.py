"""从单曲或曲包复制歌曲。仅在一首歌的所有文件写完后才将其放到曲库顶层。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import filecmp
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Callable

from ..difficulty import DIFFICULTY_NAMES, meter_file_path, sweep_json_path, sweep_maidata_path
from ..simai_parser import parse_maidata_content
from ..song_library import safe_folder_name, song_files


@dataclass
class ImportResult:
    added: list[str] = field(default_factory=list)
    duplicates: int = 0
    invalid: int = 0
    failed: int = 0
    problem: str = ""

    @property
    def message(self) -> str:
        parts = []
        if self.added:
            parts.append(f"已导入 {len(self.added)} 首")
        if self.duplicates:
            parts.append(f"已跳过 {self.duplicates} 首重复歌曲")
        if self.invalid:
            parts.append(f"{self.invalid} 首文件不完整或谱面无效")
        if self.failed:
            parts.append(f"{self.failed} 项导入失败")
        if self.problem:
            parts.append(self.problem)
        return "，".join(parts) or "未找到歌曲，请选择含 maidata.txt 和 track.mp3 的单曲或曲包目录"


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _discover(source: Path, root: Path, result: ImportResult, cancelled) -> list[Path]:
    def inaccessible(error: OSError):
        result.failed += 1
        result.problem = result.problem or str(error)

    candidates = []
    for folder, dirs, files in os.walk(source, onerror=inaccessible):
        if cancelled():
            break
        path = Path(folder)
        names = {name.casefold() for name in files}
        if "maidata.txt" in names:
            candidates.append(path)
            dirs.clear()
            continue
        if "track.mp3" in names:
            result.invalid += 1
            result.problem = result.problem or f"{path.name} 缺少 maidata.txt"
        # 选到曲库上层目录时，不把曲库、目录联接或旧导出成片再扫进来。
        dirs[:] = sorted((name for name in dirs
                          if name.casefold() != "outputs" and not name.startswith(".mra-import-")
                          and path / name != root and not _linked(path / name)), key=str.casefold)
    return candidates


def _copy_song(source: Path, root: Path) -> str:
    # 只带走曲包素材和用户手工编辑的文件，避免复制输出视频及分析缓存。
    files = [source / "maidata.txt", source / "track.mp3"]
    files.extend(p for p in source.iterdir() if p.is_file() and (
        p.suffix.casefold() in {".png", ".jpg", ".jpeg", ".webp"}
        or p.name.casefold() in {"pv.mp4", "mv.mp4", "bg.mp4"}))
    for difficulty in DIFFICULTY_NAMES:
        for path in (meter_file_path(source, difficulty), sweep_json_path(source, difficulty),
                     sweep_maidata_path(source, difficulty)):
            if path.is_file():
                files.append(path)

    with TemporaryDirectory(dir=root, prefix=".mra-import-") as work:
        staged = Path(work) / "song"
        for path in files:
            if _linked(path) or not path.resolve().is_relative_to(source):
                raise ValueError("歌曲文件不能指向目录外的位置")
            target = staged / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)

        name = safe_folder_name(source.name)
        destination = root / name
        index = 2
        while destination.exists() or _linked(destination):
            destination = root / f"{name} [{index}]"
            index += 1
        staged.rename(destination)
        return destination.name


def import_songs(source: Path, root: Path, progress: Callable[[str], None] = lambda _: None,
                 cancelled: Callable[[], bool] = lambda: False) -> ImportResult:
    source, root = source.resolve(), root.resolve()
    if not source.is_dir():
        return ImportResult(problem="所选目录不可用，请重新选择")
    if source == root or (source.parent == root and (source / "maidata.txt").is_file()):
        return ImportResult(problem="所选目录已在当前曲库中，无需重复导入")
    result = ImportResult()
    candidates = _discover(source, root, result, cancelled)
    if not candidates:
        return result

    # 先按谱面大小筛选，仅在谱面内容完全相同时比较音频。曲名和目录名都不能唯一标识谱面。
    root.mkdir(parents=True, exist_ok=True)
    existing = defaultdict(list)
    for folder in root.iterdir():
        if cancelled():
            return result
        try:
            files = song_files(folder)
            chart = files.get("maidata.txt")
            if chart and "track.mp3" in files:
                existing[chart.stat().st_size].append(folder)
        except OSError:
            continue

    for index, folder in enumerate(candidates, 1):
        if cancelled():
            break
        progress(f"正在导入 {index} / {len(candidates)}")
        try:
            chart, track = folder / "maidata.txt", folder / "track.mp3"
            if _linked(chart) or _linked(track):
                raise ValueError("请选择实际的谱面和音频文件")
            if not track.is_file() or not track.stat().st_size:
                raise ValueError("缺少 track.mp3 或文件为空")
            data = chart.read_bytes()
            matches = existing[len(data)]
            if any((old / "maidata.txt").read_bytes() == data
                   and filecmp.cmp(old / "track.mp3", track, shallow=False) for old in matches):
                result.duplicates += 1
                continue
            score = parse_maidata_content(data.decode("utf-8-sig"))
            if not any(chart.notes for chart in score.charts.values()):
                raise ValueError("未找到有效谱面")
            key = _copy_song(folder, root)
            result.added.append(key)
            matches.append(root / key)
        except OSError as error:
            result.failed += 1
            result.problem = result.problem or f"{folder.name}（{error.strerror or error}）"
        except (ValueError, ArithmeticError, IndexError) as error:
            result.invalid += 1
            result.problem = result.problem or f"{folder.name}（{error}）"
    return result
