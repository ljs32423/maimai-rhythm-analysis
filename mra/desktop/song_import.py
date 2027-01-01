"""从单曲或曲包复制歌曲。仅在一首歌的所有文件写完后才将其放到曲库顶层。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import filecmp
import lzma
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Callable
from zipfile import BadZipFile, ZipFile, ZipInfo
import zlib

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
        return "，".join(parts) or "未找到歌曲，请选择含 maidata.txt 和 track.mp3 的文件夹、ZIP 或 ADX"


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


_REQUIRED = {Path("maidata.txt"), Path("track.mp3")}
_PACKS = {".zip", ".adx"}
_EDITS = {path.as_posix().casefold(): path for difficulty in DIFFICULTY_NAMES
          for path in (meter_file_path(".", difficulty), sweep_json_path(".", difficulty),
                       sweep_maidata_path(".", difficulty))}
_PACK_ERRORS = (OSError, BadZipFile, RuntimeError, EOFError, ValueError, zlib.error, lzma.LZMAError)


def _asset(path: Path) -> bool:
    return (path.suffix.casefold() in {".png", ".jpg", ".jpeg", ".webp"}
            or path.name.casefold() in {"pv.mp4", "mv.mp4", "bg.mp4"})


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
        elif "track.mp3" in names:
            result.invalid += 1
            result.problem = result.problem or f"{path.name} 缺少 maidata.txt"
        candidates.extend(path / name for name in sorted(files, key=str.casefold)
                          if Path(name).suffix.casefold() in _PACKS and not _linked(path / name))
        # 选到曲库上层目录时，不把曲库、目录联接或输出目录再扫进来。
        dirs[:] = sorted((name for name in dirs
                          if name.casefold() != "outputs" and not name.startswith(".mra-import-")
                          and path / name != root and not _linked(path / name)), key=str.casefold)
    return candidates


def _copy_song(source: Path, staged: Path):
    files = [source / "maidata.txt", source / "track.mp3"]
    files.extend(p for p in source.iterdir() if _asset(p) and p.is_file())
    files.extend(source / path for path in _EDITS.values() if (source / path).is_file())
    for path in files:
        if _linked(path) or not path.resolve().is_relative_to(source):
            raise ValueError("歌曲文件不能指向目录外的位置")
        target = staged / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def _install(staged: Path, root: Path, name: str) -> str:
    name = safe_folder_name(name)
    destination = root / name
    index = 2
    while destination.exists() or _linked(destination):
        destination = root / f"{name} [{index}]"
        index += 1
    staged.rename(destination)
    return destination.name


def _unpack(pack: ZipFile, entry: ZipInfo, target: Path, cancelled):
    # 谱面需要整体读入内存，拒绝异常膨胀的文本和超大压缩条目。
    if target.name == "maidata.txt" and entry.file_size > 32 * 1024**2:
        raise ValueError("maidata.txt 超过 32 MB")
    if entry.file_size > 64 * 1024**2 and entry.file_size > 500 * entry.compress_size:
        raise ValueError("文件压缩比异常")
    target.parent.mkdir(parents=True, exist_ok=True)
    with pack.open(entry) as src, target.open("xb") as dst:
        while not cancelled() and (chunk := src.read(1024 * 1024)):
            dst.write(chunk)


def _archive_index(pack: ZipFile, cancelled):
    groups = defaultdict(dict)
    nested = []
    for entry in pack.infolist():
        if cancelled():
            break
        if entry.is_dir():
            continue
        name = entry.filename
        if not entry.flag_bits & 0x800 and not name.isascii():
            # 中文 Windows 创建的旧 ZIP 可能没有 UTF-8 标记。
            try:
                name = name.encode("cp437").decode("gb18030")
            except UnicodeError:
                pass
        name = name.replace("\\", "/")
        parts = tuple(part for part in name.split("/") if part and part != ".")
        if (not parts or name.startswith("/") or ".." in parts or Path(parts[0]).drive
                or any(p.casefold() == "__macosx" or p.startswith(".mra-import-") for p in parts)):
            continue
        folder, leaf = parts[:-1], parts[-1]
        if any(p.casefold() == "outputs" for p in folder):
            edit = _EDITS.get("/".join(parts[-4:]).casefold())
            if edit:
                groups[parts[:-4]][edit] = entry
            continue
        file = Path(leaf)
        if file.suffix.casefold() in _PACKS:
            nested.append((file, entry))
        elif leaf.casefold() in {"maidata.txt", "track.mp3"}:
            groups[folder][Path(leaf.casefold())] = entry
        elif _asset(file) and safe_folder_name(leaf) == leaf:
            groups[folder][file] = entry

    return groups, nested


def _archive(source: Path, root: Path, result: ImportResult, accept, progress, cancelled, depth=0):
    # AstroDX 的 ADX 曲包使用 ZIP 容器。按原目录分组，逐首暂存，不直接解压包内路径。
    try:
        with ZipFile(source) as pack:
            groups, nested = _archive_index(pack, cancelled)
            groups = {folder: files for folder, files in groups.items() if _REQUIRED.intersection(files)}
            for index, (folder, files) in enumerate(groups.items(), 1):
                if cancelled():
                    return
                title = folder[-1] if folder else source.stem
                if not _REQUIRED.issubset(files):
                    result.invalid += 1
                    result.problem = result.problem or f"{title} 缺少谱面或音频"
                    continue
                progress(f"正在导入 {source.name}（{index} / {len(groups)}）")
                try:
                    with TemporaryDirectory(dir=root, prefix=".mra-import-") as work:
                        staged = Path(work) / "song"
                        for relative in _REQUIRED:
                            _unpack(pack, files[relative], staged / relative, cancelled)
                            if cancelled():
                                return
                        # 查重通过后才解压曲绘、视频和手工标记。
                        accept(staged, title, pack, files)
                except _PACK_ERRORS as error:
                    result.failed += 1
                    result.problem = result.problem or f"{title}（{error}）"

            for file, entry in nested:
                if cancelled():
                    return
                try:
                    if depth >= 8:
                        raise ValueError("曲包嵌套过深")
                    with TemporaryDirectory(dir=root, prefix=".mra-import-") as work:
                        child = Path(work) / safe_folder_name(file.name)
                        _unpack(pack, entry, child, cancelled)
                        if not cancelled():
                            _archive(child, root, result, accept, progress, cancelled, depth + 1)
                except _PACK_ERRORS as error:
                    result.failed += 1
                    result.problem = result.problem or f"{file.name}（{error}）"
    except _PACK_ERRORS as error:
        result.failed += 1
        result.problem = result.problem or f"{source.name} 无法读取曲包（{error}）"


def import_songs(source: Path | list[Path], root: Path, progress: Callable[[str], None] = lambda _: None,
                 cancelled: Callable[[], bool] = lambda: False) -> ImportResult:
    root = root.resolve()
    result = ImportResult()
    candidates = []
    for item in source if isinstance(source, list) else [source]:
        item = item.resolve()
        if item == root or (item.parent == root and (item / "maidata.txt").is_file()):
            result.problem = result.problem or "所选目录已在当前曲库中，无需重复导入"
        elif item.is_dir():
            candidates.extend(_discover(item, root, result, cancelled))
        elif item.is_file() and item.suffix.casefold() in _PACKS:
            candidates.append(item)
        else:
            result.failed += 1
            result.problem = result.problem or "请选择歌曲文件夹、ZIP 或 ADX 曲包"
    if not candidates or cancelled():
        return result

    # 先按谱面大小筛选，仅在谱面内容完全相同时比较音频。曲名和目录名都不能唯一标识谱面。
    root.mkdir(parents=True, exist_ok=True)
    by_size = defaultdict(list)
    by_content = defaultdict(list)
    for folder in root.iterdir():
        if cancelled():
            return result
        try:
            files = song_files(folder)
            chart = files.get("maidata.txt")
            if chart and "track.mp3" in files:
                by_size[chart.stat().st_size].append(folder)
        except OSError:
            continue

    def accept(folder: Path, title: str, pack: ZipFile | None = None,
               files: dict[Path, ZipInfo] | None = None):
        try:
            chart, track = folder / "maidata.txt", folder / "track.mp3"
            if _linked(chart) or _linked(track):
                raise ValueError("请选择实际的谱面和音频文件")
            if not track.is_file() or not track.stat().st_size:
                raise ValueError("缺少 track.mp3 或文件为空")
            data = chart.read_bytes()
            # 同一批里可能有大量等长谱面。每个大小只建立一次索引，命中后仍逐字节确认。
            for old in by_size.pop(len(data), ()):
                if cancelled():
                    return
                try:
                    by_content[hash((old / "maidata.txt").read_bytes())].append(old)
                except OSError:
                    continue
            matches = by_content[hash(data)]
            if any((old / "maidata.txt").read_bytes() == data
                   and filecmp.cmp(old / "track.mp3", track, shallow=False) for old in matches):
                result.duplicates += 1
                return
            score = parse_maidata_content(data.decode("utf-8-sig"))
            if not any(chart.notes for chart in score.charts.values()):
                raise ValueError("未找到有效谱面")
            if pack is not None and files is not None:
                for relative, entry in files.items():
                    if relative not in _REQUIRED:
                        _unpack(pack, entry, folder / relative, cancelled)
                        if cancelled():
                            return
                key = _install(folder, root, title)
            else:
                with TemporaryDirectory(dir=root, prefix=".mra-import-") as work:
                    target = Path(work) / "song"
                    _copy_song(folder, target)
                    key = _install(target, root, title)
            result.added.append(key)
            matches.append(root / key)
        except OSError as error:
            result.failed += 1
            result.problem = result.problem or f"{title}（{error.strerror or error}）"
        except (ValueError, ArithmeticError, IndexError) as error:
            result.invalid += 1
            result.problem = result.problem or f"{title}（{error}）"

    for index, path in enumerate(candidates, 1):
        if cancelled():
            break
        progress(f"正在导入 {index} / {len(candidates)}")
        if path.is_dir():
            accept(path, path.name)
        else:
            _archive(path, root, result, accept, progress, cancelled)
    return result
