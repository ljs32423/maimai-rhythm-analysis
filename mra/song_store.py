"""本地曲库索引、歌曲路径校验和拍号、扫键文件的原子读写。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from bisect import bisect_right
from pathlib import Path
from typing import Any, Callable

from .difficulty import difficulty_name, meter_file_path, sweep_json_path
from .file_retry import retry_file_operation
from .meter import MeterMap, load_meter_map
from .simai_parser import NoteType, parse_maidata, parse_maidata_content
from .song_library import chart_type, maidata_field, song_files
from .sweep_marks import (_nearest_event_index, extract_sweep_difficulty, mark_sweeps,
                          reflow_sweep_maidata, sweep_maidata_semantically_equal)
from .sweeps import SweepEdits, apply_sweep_marks, beat_key, sweep_revision


class EditConflict(ValueError):
    """读取后的谱面或标记被更改，需重新加载。"""


def _cleanup_temp_file(path: Path | None) -> None:
    """尽力清理临时文件；清理失败绝不能掩盖操作的真正结果。

    Windows 上杀毒软件可能短暂锁定刚写入的临时文件，某些沙箱环境会拦截
    删除操作。此时请求本身已经成功，不应因为删除失败而返回错误。
    """
    if path is None:
        return
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _atomic_text(path: Path, content: str, *, backup: bool = True,
                 before_replace: Callable[[], None] | None = None) -> None:
    """将 UTF-8 文本原子替换到 path，默认先为已有文件生成同名 .bak 备份。

    临时文件创建在目标目录，以便 os.replace 在同一文件系统内完成替换；
    写入失败时旧文件仍在，finally 负责尽力移除残留临时文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.is_file():
        backup_path = path.with_suffix(path.suffix + ".bak")
        retry_file_operation(lambda: shutil.copy2(path, backup_path))
    handle, name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
    )
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(content)

        def commit():
            if before_replace:
                before_replace()
            os.replace(temporary, path)

        retry_file_operation(commit)
    finally:
        _cleanup_temp_file(temporary)


def _sha256_text(content: str) -> str:
    """对实际返回或保存的 UTF-8 文本计算摘要，供客户端辨认内容版本。"""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _valid_sweep_marker_count(content: str) -> int:
    """只统计后接分隔符、空白或文本结尾的 /S，避免把更长片段当成标记。"""
    return len(re.findall(r"/S(?=[,/\s]|$)", content))


def _validate_sweep_difficulty(content: str, difficulty: int) -> None:
    """要求文本只包含指定难度的完整谱面，且不混入其他难度的元数据。

    第一层检查解析出的谱面编号集合；第二层通过提取结果逐字比较，拒绝
    仅残留其他难度等级、谱师等字段的情况。违反约束时抛出 ValueError。
    """
    parsed = parse_maidata_content(content)
    if set(parsed.charts) != {difficulty}:
        found = "、".join(str(value) for value in sorted(parsed.charts)) or "无"
        raise ValueError(
            f"文件必须只包含难度 {difficulty} 的谱面，当前包含：{found}",
        )
    if extract_sweep_difficulty(content, difficulty) != content:
        raise ValueError("文件中包含其他难度的等级、谱师或谱面字段")


def _reflow_sweep_for_difficulty(
    song_dir: Path,
    content: str,
    difficulty: int,
) -> str:
    """读取指定难度的拍号图并重排谱面行，返回格式化文本而不写入磁盘。"""
    _validate_sweep_difficulty(content, difficulty)
    parsed = parse_maidata_content(content)
    return reflow_sweep_maidata(
        content,
        parsed.bpm,
        {difficulty: load_meter_map(song_dir, difficulty)},
    )


def _cover_entry(files: dict[str, os.DirEntry[str]]) -> os.DirEntry[str] | None:
    """按约定文件名优先级查找封面，比较时忽略大小写；无匹配时返回 None。"""
    preferred = ("bg.png", "bg.jpg", "bg.jpeg", "cover.png", "cover.jpg", "jacket.png")
    return next((files[name] for name in preferred if name in files), None)


def _cover_path(song_dir: Path) -> Path | None:
    cover = _cover_entry(song_files(song_dir))
    return Path(cover.path) if cover else None


def _cover_version(cover: Path | os.DirEntry[str] | None) -> str | None:
    """用文件修改时间与大小标记封面版本，供 Qt 图片缓存失效。"""
    if cover is None:
        return None
    try:
        source_stat = cover.stat()
        version = f"{source_stat.st_mtime_ns:x}-{source_stat.st_size:x}"
    except OSError:
        version = "0"
    return version


def _safe_song(root: Path, song_id: str) -> Path:
    """将外部歌曲编号解析为根目录的直接子目录，并要求存在 maidata.txt。

    root 应为已解析的绝对路径。先拒绝带目录结构的编号，再检查 resolve
    后的实际位置，防止路径穿越以及链接把请求带到歌曲库之外。
    """
    if not song_id or Path(song_id).name != song_id or song_id in {".", ".."}:
        raise ValueError("无效歌曲编号")
    candidate = (root / song_id).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("歌曲路径越界") from exc
    if candidate.parent != root or not (candidate / "maidata.txt").is_file():
        raise ValueError("歌曲不存在")
    return candidate


def _catalog_id(content: str, field: str) -> int | None:
    """编号按数字排序。零是有效版本号，缺失或异常的编号单独保留为空。"""
    value = maidata_field(content, field)
    try:
        return int(value) if value.isdecimal() else None
    except ValueError:  # 超出 Python 整数转换的位数限制。
        return None


def _song_catalog_summary(song_dir: Path, *, files: dict[str, os.DirEntry[str]] | None = None) -> dict[str, Any]:
    """返回歌曲卡片所需的最小元数据，不探测每个难度的生成产物。

    完整摘要会为每个难度检查多个文件和目录，在大型歌曲库中累计出大量
    文件系统调用。卡片展示、筛选与排序只需谱面头字段和封面信息，交给目录索引复用。
    """
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8-sig")
    kind = chart_type(song_dir, content)
    cover = _cover_entry(files if files is not None else song_files(song_dir))
    levels = {
        int(match.group(1)): match.group(2).strip()
        for match in re.finditer(r"^&lv_([1-7])=(.*)$", content, re.MULTILINE)
    }
    charts = {
        int(match.group(1))
        for match in re.finditer(r"^&inote_([1-7])=", content, re.MULTILINE)
    }
    bpm_text = maidata_field(content, "wholebpm", "0")
    try:
        bpm: float | str = float(bpm_text)
    except ValueError:
        bpm = bpm_text
    return {
        "id": song_dir.name,
        "title": maidata_field(content, "title", song_dir.name),
        "chart_type": kind,
        "artist": maidata_field(content, "artist"),
        "bpm": bpm,
        "genre": maidata_field(content, "genre"),
        "version": maidata_field(content, "version"),
        "version_id": _catalog_id(content, "versionid"),
        "short_id": _catalog_id(content, "shortid"),
        "cover_file": cover.name if cover else None,
        "cover_version": _cover_version(cover),
        "difficulties": [
            {
                "id": difficulty,
                "name": difficulty_name(difficulty, kind, charts),
                "level": levels.get(difficulty, ""),
            }
            for difficulty in sorted(charts)
        ],
    }


class _SongCatalogIndex:
    """为歌曲卡片接口提供内存和临时目录中的两级元数据缓存。

    根目录未变化时直接复用整库。目录变化或导入歌曲后，逐首核对谱面和封面，
    只重读有变化的卡片。显式 refresh 始终重新读取全部谱面。
    """

    VERSION = 5  # 封面缓存键独立存储。

    @staticmethod
    def cache_filename(root: str) -> str:
        """只根据已规范化的路径字符串计算文件名，不访问缓存里记录的曲库。"""
        key = hashlib.sha256(os.path.normcase(root).encode("utf-8")).hexdigest()[:20]
        return f"song-catalog-{key}.json"

    def __init__(self, root: Path):
        """用规范化根路径生成稳定缓存名，并为并发扫描共用一把构建锁。"""
        self.root = root.resolve()
        self.cache_path = (
            Path(tempfile.gettempdir())
            / "maimai-rhythm-analysis"
            / self.cache_filename(str(self.root))
        )
        self._lock = threading.Lock()
        self._songs: list[dict[str, Any]] | None = None
        self._root_mtime_ns: int | None = None
        self._stamps: dict[str, list] = {}

    def _root_signature(self) -> int:
        """读取根目录的纳秒级修改时间，用作低成本的目录结构签名。"""
        return self.root.stat().st_mtime_ns

    def _load_persistent(self) -> None:
        """加载同一曲库的缓存。根目录有变化时，仍可复用其中未变的歌曲。"""
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if (
            not isinstance(data, dict)
            or data.get("version") != self.VERSION
            or data.get("root") != str(self.root)
            or not isinstance(data.get("songs"), list)
            or not all(isinstance(row, dict) and isinstance(row.get("id"), str)
                       for row in data["songs"])
        ):
            return
        self._songs = data["songs"]
        self._root_mtime_ns = data.get("root_mtime_ns")
        # 兼容没有单曲签名的旧版 JSON，下一次扫描再补齐。
        self._stamps = data["stamps"] if isinstance(data.get("stamps"), dict) else {}
        # 旧缓存的文件签名已包含封面名，桌面卡片可以直接使用，无需重新扫描目录。
        for row in self._songs:
            stamp = self._stamps.get(row["id"])
            if isinstance(stamp, list) and len(stamp) == 5 and isinstance(stamp[2], str):
                row.setdefault("cover_file", stamp[2])

    def _save_persistent(
        self,
        songs: list[dict[str, Any]],
        root_mtime_ns: int,
    ) -> None:
        """尽力持久化扫描结果；缓存写入失败不影响本次请求的内存结果。"""
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_text(
                self.cache_path,
                json.dumps(
                    {
                        "version": self.VERSION,
                        "root": str(self.root),
                        "root_mtime_ns": root_mtime_ns,
                        "stamps": self._stamps,
                        "songs": songs,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                backup=False,
            )
        except OSError:
            # 临时目录只读或被杀毒软件短暂锁定时，仍可继续使用内存缓存。
            pass

    def _build(self, on_batch: Callable[[list], None] | None = None, *,
               refresh: bool = False) -> tuple[list[dict[str, Any]], int]:
        """扫描直接子目录，返回卡片列表和扫描结束时的根目录签名。"""
        # 若扫描中途发生歌曲复制/删除，再扫描一次，减少持久化不完整快照的机会。
        # 单首歌曲异常转成带 error 的占位记录，其他歌曲仍可正常出现在列表中。
        previous = {} if refresh else {
            row["id"]: row for row in self._songs or [] if "error" not in row
        }
        for attempt in range(2):
            songs = []
            stamps = {}
            before = self._root_signature()
            with os.scandir(self.root) as entries:
                names = sorted((entry.name for entry in entries if entry.is_dir()), key=str.casefold)
            for name in names:
                directory = self.root / name
                try:
                    files = song_files(directory)
                    chart = files.get("maidata.txt")
                    if not chart:
                        continue
                    info = chart.stat()
                    stamp = [info.st_size, info.st_mtime_ns]
                    cover = _cover_entry(files)
                    if cover:
                        info = cover.stat()
                        stamp.extend((cover.name, info.st_size, info.st_mtime_ns))
                    if name in previous and self._stamps.get(name) == stamp:
                        songs.append(previous[name])
                    else:
                        songs.append(_song_catalog_summary(directory, files=files))
                    stamps[name] = stamp
                except FileNotFoundError:
                    continue
                except Exception as exc:
                    songs.append({
                        "id": directory.name,
                        "title": directory.name,
                        "genre": "",
                        "version": "",
                        "version_id": None,
                        "short_id": None,
                        "error": str(exc),
                        "difficulties": [],
                    })
                # 桌面端首次扫描大型曲库时，允许提前显示并播放已读到的歌曲。
                if on_batch and (len(songs) == 12 or len(songs) % 160 == 0):
                    on_batch(songs.copy())
            signature = self._root_signature()
            if signature == before or attempt == 1:
                break
        self._stamps = stamps
        return songs, signature

    def get(self, *, refresh: bool = False, recheck: bool = False,
            on_batch: Callable[[list], None] | None = None) -> list[dict[str, Any]]:
        """recheck 核对每首歌的文件签名，refresh 强制重读所有歌曲。

        整个读取与构建流程持锁，避免同时到达的请求重复扫描或写入缓存。
        """
        with self._lock:
            if self._songs is None and not refresh:
                self._load_persistent()
            if (not refresh and not recheck and self._songs is not None
                    and self._root_mtime_ns == self._root_signature()):
                return self._songs
            # 仅修改子目录中的文件不会影响根目录时间。桌面先显示已有卡片，再核对
            # 文件签名，避免扫描过程中用不完整的前缀替换用户正在浏览的整库。
            if recheck and not refresh and self._songs and on_batch:
                on_batch(self._songs)
                on_batch = None
            previous_stamps = self._stamps
            songs, root_mtime_ns = self._build(on_batch, refresh=refresh)
            if (not refresh and previous_stamps == self._stamps and songs == self._songs
                    and self._root_mtime_ns == root_mtime_ns):
                return self._songs
            self._songs = songs
            self._root_mtime_ns = root_mtime_ns
            self._save_persistent(songs, root_mtime_ns)
            return songs


def _require_chart(song_dir: Path, difficulty: int) -> None:
    song = parse_maidata(str(song_dir / "maidata.txt"))
    if difficulty not in song.charts:
        raise ValueError("歌曲没有这个难度")


def read_meter(song_dir: Path, difficulty: int) -> dict[str, Any]:
    """读取该难度拍号 JSON；尚未创建时返回可编辑的 4/4 默认值而不写盘。"""
    _require_chart(song_dir, difficulty)
    path = meter_file_path(song_dir, difficulty)
    if not path.is_file():
        # 尚无拍号文件时返回“整曲 4/4”的可编辑默认值（exists=false 提示前端未保存）；
        # 结构与落盘格式一致，读取时不写盘。
        return {
            "exists": False,
            "data": {
                "version": 2,
                "default": "4/4",
                "difficulty": difficulty,
                "sections": [{
                    "start_beat": 0,
                    "signature": "4/4",
                    "confidence": 1.0,
                    "source": "manual",
                }],
            },
        }
    try:
        return {"exists": True, "data": json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(str(exc)) from exc


def write_meter(song_dir: Path, difficulty: int, data: dict[str, Any]) -> dict[str, Any]:
    """校验拍号节点为非负且严格递增，规范化后带备份写入该难度文件。"""
    _require_chart(song_dir, difficulty)
    try:
        # sections 是新格式的拍号变化点；measures 为旧版字段名，仅向后兼容读取
        sections = data.get("sections") or data.get("measures") or []
        starts = [float(section["start_beat"]) for section in sections]
        if any(start < 0 for start in starts):
            raise ValueError("start_beat 不能小于 0")
        if any(right <= left for left, right in zip(starts, starts[1:])):
            raise ValueError("拍号节点必须按 start_beat 严格递增")
        meter = MeterMap.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"拍号配置无效: {exc}") from exc
    data = meter.to_dict(difficulty)
    path = meter_file_path(song_dir, difficulty)
    _atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"saved": True, "data": data}


_sweep_lock = threading.Lock()


def save_sweep_edits(folder: Path, difficulty: int, revision: str, edits: SweepEdits) -> str:
    """在原子替换之前检查修改冲突，失败不改历史。"""
    def check_revision():
        if sweep_revision(folder, difficulty) != revision:
            raise EditConflict("谱面或标记已在其他窗口修改，请重新加载后再编辑")

    with _sweep_lock:
        try:
            check_revision()
            _atomic_text(sweep_json_path(folder, difficulty), edits.serialize(difficulty),
                         before_replace=check_revision)
        except OSError as exc:
            raise OSError(f"扫键标记暂时无法写入，请稍后重试（{exc}）") from exc
        return sweep_revision(folder, difficulty)


def _sweep_data(folder: Path, difficulty: int):
    from .visualize import compute_rhythm_events

    content = (folder / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    if difficulty not in song.charts:
        raise ValueError("歌曲没有这个难度")
    try:
        events = compute_rhythm_events(song.charts[difficulty])
        state = apply_sweep_marks(events, folder, difficulty)
        return events, state, sweep_revision(folder, difficulty, content=content, state=state)
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取扫键标记（{exc}）") from exc


def read_sweep_points(folder: Path, difficulty: int) -> dict[str, Any]:
    """只传节奏点和差集。每个点对应一次右键操作，同时押合并显示。"""
    events, state, revision = _sweep_data(folder, difficulty)
    end = events[-1]["beat"] if events else 0
    boundaries = load_meter_map(folder, difficulty, end).numbered_boundaries(end, include_end=True)
    points = []
    for event in events:
        beat = beat_key(event["beat"])
        buttons = dict.fromkeys(str(n.button or n.extra.get("sensor") or "触") for n in event["notes"])
        points.append({"beat": beat, "seconds": round(event["time"], 4), "keys": "/".join(buttons),
                       "measure": bisect_right(boundaries, beat + 1e-7)})
    return {"points": points, "automatic": sorted(state.automatic), "editable": state.editable,
            "warnings": state.warnings, "edits": state.edits.as_dict(difficulty), "revision": revision}


def write_sweep_points(folder: Path, difficulty: int, data: dict) -> dict[str, Any]:
    events, state, revision = _sweep_data(folder, difficulty)
    if data.get("revision") != revision:
        raise EditConflict("谱面或标记已在其他窗口修改，请重新加载后再编辑")
    if not state.editable:
        raise EditConflict("旧扫键谱与原谱不一致，请先检查旧文件")
    try:
        edits = SweepEdits.from_dict(data.get("edits"), difficulty)
    except (ValueError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc
    keys = {beat_key(e["beat"]) for e in events}
    # 保留谱面变化后暂时找不到的修正，但不能注入虚构拍位。
    if (edits.added - state.edits.added - keys) or (edits.removed - state.edits.removed - keys):
        raise ValueError("扫键修正必须对应现有节奏点")
    revision = save_sweep_edits(folder, difficulty, revision, edits)
    return {"saved": True, "revision": revision, "markers": len(edits.marked(state.automatic) & keys)}


def _sweep_source(song_dir: Path, difficulty: int) -> str:
    return extract_sweep_difficulty((song_dir / "maidata.txt").read_text(encoding="utf-8"), difficulty)


def read_sweep(song_dir: Path, difficulty: int) -> dict[str, Any]:
    """为旧客户端即时合成 /S 文本。磁盘上始终只写差集。"""
    events, state, revision = _sweep_data(song_dir, difficulty)
    try:
        source = _sweep_source(song_dir, difficulty)
        content = mark_sweeps(source, difficulty, parse_maidata_content(source).bpm,
                              (e["time"] for e in events if e.get("is_sweep_start")))
        content = _reflow_sweep_for_difficulty(song_dir, content, difficulty)
    except Exception as exc:
        raise ValueError(f"扫键谱面无法按拍号分行（{exc}）") from exc
    exists = state.path.is_file()
    return {"exists": exists, "difficulty": difficulty, "source": "difficulty" if exists else "maidata",
            "content": content, "markers": _valid_sweep_marker_count(content),
            "sha256": _sha256_text(content), "revision": revision}


def write_sweep(song_dir: Path, difficulty: int, content: str) -> dict[str, Any]:
    """校验旧客户端的 /S 文本，提取有效节奏点并转换为 JSON 修正。"""
    events, state, revision = _sweep_data(song_dir, difficulty)
    if not state.editable:
        raise EditConflict("旧扫键谱与原谱不一致，请先检查旧文件")
    try:
        _validate_sweep_difficulty(content, difficulty)
        if not sweep_maidata_semantically_equal(content, _sweep_source(song_dir, difficulty)):
            raise ValueError("只能增删 /S 标记，不能在此处修改音符、时间或歌曲信息")
        content = _reflow_sweep_for_difficulty(song_dir, content, difficulty)
        marked = set()
        for note in parse_maidata_content(content).charts[difficulty].notes:
            if note.note_type == NoteType.SWEEP_MARKER:
                index = _nearest_event_index(events, note.time_sec)
                if index is None:
                    raise ValueError("扫键标记必须对应现有节奏点")
                marked.add(beat_key(events[index]["beat"]))
    except ValueError as exc:
        raise ValueError(f"扫键标记文件无效（{exc}）") from exc
    edits = SweepEdits.from_marked(state.automatic, frozenset(marked))
    revision = save_sweep_edits(song_dir, difficulty, revision, edits)
    return {"saved": True, "difficulty": difficulty, "source": "difficulty", "content": content,
            "markers": len(marked), "sha256": _sha256_text(content), "revision": revision}
