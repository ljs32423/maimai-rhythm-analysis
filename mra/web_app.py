"""本地 FastAPI 服务：提供歌曲库、谱面编辑、分析任务和生成产物的访问入口。

网页静态资源来自包内 web 目录；歌曲和分析产物均限制在配置的歌曲根目录。
耗时分析交给 JobManager 的后台队列执行，本模块负责请求校验、文件读写、
歌曲元数据缓存以及将任务快照推送给浏览器。

主要流程：路由先把“歌曲编号/难度编号”解析到歌曲根目录内的实际文件路径（全部经
_safe_song/_safe_library_file 约束，防止路径穿越与链接逃逸）；分析任务提交到
mra.web_jobs.JobManager 的后台队列，前端经 /api/jobs/{id}/events 的 SSE 长连接
轮询任务快照，状态沿 queued→running→completed/failed/cancelled 推进。

关键约定：
- 难度编号 1..7 对应 EASY/BASIC/ADVANCED/EXPERT/MASTER/Re:MASTER/UTOPIA，
  映射与 outputs/<难度名>/... 产物目录布局见 mra.difficulty。
- maidata 以“&字段名=值”的行首头字段组织，本模块用到的有 &lv_N=等级、&des_N=
  谱师、&inote_N=谱面正文起点、&wholebpm=默认 BPM、&title/&artist/&genre/
  &version 等，其中 N∈1..7；列表接口只做正则轻量摘要，避免逐个解析音符。
- 拍号 JSON 当前结构为 {"version": 2, "sections": [...]}，只保存拍号变化点，
  见 mra.meter.MeterMap（读取时兼容旧字段名 measures）。
"""
from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from bisect import bisect_right
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, TypeVar

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import (ConfigError, load_config, resolve_songs_root, save_config,
                     validate_config)
from .difficulty import (analysis_html_path, difficulty_name,
                         difficulty_output_dir, meter_file_path,
                         preview_video_path, rhythm_svg_path,
                         sweep_json_path, sweep_source_path)
from .ffmpeg_capabilities import detect_capabilities, find_binary
from .meter import MeterMap, load_meter_map
from .simai_parser import NoteType, parse_maidata, parse_maidata_content
from .song_library import PROJECT_ROOT, chart_type, maidata_field, song_files
from .sweep_marks import (_nearest_event_index, extract_sweep_difficulty, mark_sweeps,
                          reflow_sweep_maidata, sweep_maidata_semantically_equal)
from .sweeps import SweepEdits, apply_sweep_marks, beat_key, sweep_revision
from .web_jobs import JobManager


# 静态资源与运行实例记录分开放置：后者供重复启动时查找已经运行的服务。
# WEB_ROOT：包内置的 Web 前端目录（index.html 及脚本/样式），以 /static 挂载；
# INSTANCE_FILE：记录本进程 {pid, url} 的 JSON，供重复启动探测与退出时自我清理；
# GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS：Uvicorn 优雅停机宽限，让 SSE 长连接先收尾。
WEB_ROOT = Path(__file__).resolve().parent / "web"
INSTANCE_FILE = PROJECT_ROOT / ".mra-web-instance.json"
GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 2.0
_T = TypeVar("_T")


class JobRequest(BaseModel):
    """分析入队参数；编号范围先由 Pydantic 校验，歌曲是否含该难度再由路由校验。"""
    song_id: str  # 歌曲编号：歌曲根目录下的直接子目录名，路由层再做存在性与路径安全校验
    difficulty: int = Field(ge=1, le=7)  # 难度编号 1..7（EASY→UTOPIA），编号含义见 difficulty.DIFFICULTY_NAMES
    force: bool = False  # 产物已存在时是否仍强制重新分析


class TextPayload(BaseModel):
    """兼容旧客户端的 /S 文本输入。"""
    content: str


class JsonPayload(BaseModel):
    """拍号和运行设置接口共用的 JSON 对象包装，具体字段由各自配置模型校验。"""
    data: dict[str, Any]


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


def _is_retryable_file_error(exc: OSError) -> bool:
    """Windows 杀毒/索引器短暂占用文件时允许重试，其余错误立即上抛。"""
    # Windows 原生错误码：5=拒绝访问、32=共享冲突（另一进程正占用）、33=锁定冲突；
    # 它们与 POSIX 的 EACCES/EBUSY/EPERM 都被视为“可能瞬时”的占用错误。
    return (
        getattr(exc, "winerror", None) in {5, 32, 33}
        or exc.errno in {errno.EACCES, errno.EBUSY, errno.EPERM}
    )


def _retry_file_operation(operation: Callable[[], _T]) -> _T:
    """执行无参文件操作并返回原结果；仅对短暂占用错误按递增间隔重试。

    最多首次执行加 5 次重试。其他 OSError 或重试耗尽时保留原异常，交给
    调用方决定 HTTP 错误码，避免把永久错误伪装成成功。
    """
    # 重试间隔（秒）按 50ms→800ms 递增：Windows 上短暂占用通常在 1 秒内解除，
    # 起步即快速重试，随后递增间隔，避免反复打断仍在写文件的进程。
    delays = (0.05, 0.1, 0.2, 0.4, 0.8)
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except OSError as exc:
            if attempt == len(delays) or not _is_retryable_file_error(exc):
                raise
            time.sleep(delays[attempt])


def _atomic_text(path: Path, content: str, *, backup: bool = True,
                 before_replace: Callable[[], None] | None = None) -> None:
    """将 UTF-8 文本原子替换到 path，默认先为已有文件生成同名 .bak 备份。

    临时文件创建在目标目录，以便 os.replace 在同一文件系统内完成替换；
    写入失败时旧文件仍在，finally 负责尽力移除残留临时文件。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.is_file():
        backup_path = path.with_suffix(path.suffix + ".bak")
        _retry_file_operation(lambda: shutil.copy2(path, backup_path))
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

        _retry_file_operation(commit)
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


def _cover_url(song_dir: Path, cover: Path | os.DirEntry[str] | None) -> str | None:
    """生成带文件修改时间和大小版本号的封面 URL，无封面则不生成链接。

    浏览器可长期缓存每个版本；图片更换后 URL 随之变化，无需关闭图片缓存。
    """
    if cover is None:
        return None
    try:
        source_stat = cover.stat()
        version = f"{source_stat.st_mtime_ns:x}-{source_stat.st_size:x}"
    except OSError:
        version = "0"
    song_id = urllib.parse.quote(song_dir.name, safe="")
    return f"/api/songs/{song_id}/cover?v={version}"


def _safe_song(root: Path, song_id: str) -> Path:
    """将外部歌曲编号解析为根目录的直接子目录，并要求存在 maidata.txt。

    root 应为已解析的绝对路径。先拒绝带目录结构的编号，再检查 resolve
    后的实际位置，防止路径穿越以及链接把请求带到歌曲库之外。
    """
    decoded = urllib.parse.unquote(song_id)
    if not decoded or Path(decoded).name != decoded or decoded in {".", ".."}:
        raise HTTPException(status_code=400, detail="无效歌曲编号")
    candidate = (root / decoded).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="歌曲路径越界") from exc
    if candidate.parent != root or not (candidate / "maidata.txt").is_file():
        raise HTTPException(status_code=404, detail="歌曲不存在")
    return candidate


def _safe_library_file(root: Path, relative: str) -> Path:
    """解析库内相对资源路径，允许多层产物目录，但拒绝越界或不存在的文件。"""
    candidate = (root / urllib.parse.unquote(relative)).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="资源路径越界") from exc
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="资源不存在")
    return candidate


def _song_info(song_dir: Path) -> dict[str, Any]:
    """解析单首歌曲并探测每个难度的产物，供工作区展示编辑状态与分析入口。"""
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    kind = chart_type(song_dir, content)
    cover = _cover_path(song_dir)
    difficulties = []
    any_difficulty_sweep = False
    for difficulty, chart in sorted(song.charts.items()):
        output = difficulty_output_dir(song_dir, difficulty)
        difficulty_sweep = sweep_source_path(song_dir, difficulty).is_file()
        any_difficulty_sweep = any_difficulty_sweep or difficulty_sweep
        difficulties.append({
            "id": difficulty,
            "name": difficulty_name(difficulty, kind, song.charts),
            "level": chart.level,
            "designer": chart.designer,
            "outputs": {
                "meter": meter_file_path(song_dir, difficulty).is_file(),
                "preview": preview_video_path(song_dir, difficulty).is_file(),
                "rhythm": rhythm_svg_path(song_dir, difficulty).is_file(),
                "analysis": analysis_html_path(song_dir, difficulty).is_file(),
                "sweep": difficulty_sweep,
                "directory": output.is_dir(),
            },
        })
    return {
        "id": song_dir.name,
        "title": song.title or song_dir.name,
        "chart_type": kind,
        "artist": song.artist,
        "bpm": song.bpm,
        "genre": song.genre,
        "version": song.version,
        "cover_url": _cover_url(song_dir, cover),
        "sweep_exists": any_difficulty_sweep,
        "difficulties": difficulties,
    }


def _song_summary(song_dir: Path) -> dict[str, Any]:
    """仅扫描 maidata 头字段，并附带产物存在标记，避免逐个解析音符。

    此摘要用于非 catalog 的歌曲列表接口；工作区详情仍使用完整解析。
    无法转换为数字的 BPM 原样保留，避免异常头字段阻断整首歌曲的展示。
    """
    content = (song_dir / "maidata.txt").read_text(encoding="utf-8-sig")
    kind = chart_type(song_dir, content)
    cover = _cover_path(song_dir)
    # maidata 行首头字段约定：&lv_N=难度等级、&des_N=谱师、&inote_N=谱面正文起点，
    # N∈1..7 与难度编号一致（见 difficulty.DIFFICULTY_NAMES）。此处仅用正则提取头部，
    # 不做整曲音符解析，使列表接口在大型歌曲库下保持轻量。
    levels = {
        int(match.group(1)): match.group(2).strip()
        for match in re.finditer(r"^&lv_([1-7])=(.*)$", content, re.MULTILINE)
    }
    designers = {
        int(match.group(1)): match.group(2).strip()
        for match in re.finditer(r"^&des_([1-7])=(.*)$", content, re.MULTILINE)
    }
    charts = {
        int(match.group(1))
        for match in re.finditer(r"^&inote_([1-7])=", content, re.MULTILINE)
    }
    difficulties = []
    any_difficulty_sweep = False
    for difficulty in sorted(charts):
        difficulty_sweep = sweep_source_path(song_dir, difficulty).is_file()
        any_difficulty_sweep = any_difficulty_sweep or difficulty_sweep
        difficulties.append({
            "id": difficulty,
            "name": difficulty_name(difficulty, kind, charts),
            "level": levels.get(difficulty, ""),
            "designer": designers.get(difficulty, ""),
            "outputs": {
                "meter": meter_file_path(song_dir, difficulty).is_file(),
                "preview": preview_video_path(song_dir, difficulty).is_file(),
                "rhythm": rhythm_svg_path(song_dir, difficulty).is_file(),
                "analysis": analysis_html_path(song_dir, difficulty).is_file(),
                "sweep": difficulty_sweep,
                "directory": difficulty_output_dir(song_dir, difficulty).is_dir(),
            },
        })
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
        "cover_url": _cover_url(song_dir, cover),
        "sweep_exists": any_difficulty_sweep,
        "difficulties": difficulties,
    }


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
        "cover_url": _cover_url(song_dir, cover),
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

    VERSION = 4  # 增加版本、分类和排序用编号，旧摘要需重建。

    def __init__(self, root: Path):
        """用规范化根路径生成稳定缓存名，并为并发 HTTP 请求共用一把构建锁。"""
        self.root = root.resolve()
        # 缓存文件由歌曲根路径的哈希命名：normcase 抹平 Windows 盘符/大小写差异，
        # 取前 20 个十六进制字符既足够区分不同曲库，也避免目录名直接进文件名。
        cache_key = hashlib.sha256(
            os.path.normcase(str(self.root)).encode("utf-8"),
        ).hexdigest()[:20]
        self.cache_path = (
            Path(tempfile.gettempdir())
            / "maimai-rhythm-analysis"
            / f"song-catalog-{cache_key}.json"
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


def _cover_thumbnail(song_dir: Path, cover: Path) -> Path:
    """返回最长边不超过 640 像素的 WebP 缓存路径，源封面变化时生成新缓存。

    键包含歌曲路径、封面名、修改时间和大小，避免不同歌曲或旧版本混用；
    先修正 EXIF 方向再缩放，写入临时文件后原子发布，防止读取到半张图片。
    """
    source_stat = cover.stat()
    cache_key = hashlib.sha256(
        (
            f"{song_dir.resolve()}\0{cover.name.casefold()}\0"
            f"{source_stat.st_mtime_ns}\0{source_stat.st_size}"
        ).encode("utf-8"),
    ).hexdigest()[:24]
    cache_dir = Path(tempfile.gettempdir()) / "maimai-rhythm-analysis" / "covers"
    target = cache_dir / f"{cache_key}.webp"
    try:
        if target.stat().st_size > 0:
            return target
    except OSError:
        pass

    from PIL import Image, ImageOps

    cache_dir.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{cache_key}.", suffix=".tmp", dir=cache_dir,
    )
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        with Image.open(cover) as source:
            image = ImageOps.exif_transpose(source)  # 按 EXIF 方向旋转，避免手机竖拍横显
            # 640px 是卡片封面图最长边上限；LANCZOS 为高质量重采样，兼顾清晰与体积
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            if image.mode != "RGB":
                image = image.convert("RGB")  # 调色板/灰度/带透明通道的图统一转 RGB，WebP 落盘最稳妥
            # quality=78 + method=4：画质与体积的经验折中；method 越大压缩越慢但文件越小
            image.save(temporary, format="WEBP", quality=78, method=4)
        _retry_file_operation(lambda: os.replace(temporary, target))
    finally:
        _cleanup_temp_file(temporary)
    return target


async def _job_event_stream(
    jobs: JobManager,
    job_id: str,
    *,
    shutdown_requested: threading.Event | None = None,
    poll_interval: float = 0.5,
):
    """异步轮询指定任务，仅在快照变化时按 SSE 格式逐条输出。

    poll_interval 以秒计。任务终止、被移出管理器或服务器请求关闭时结束流；
    asyncio.sleep 不占用同步工作线程，使长连接能够响应服务退出。
    """
    previous = ""
    while shutdown_requested is None or not shutdown_requested.is_set():
        current = jobs.get(job_id)
        if current is None:
            return
        # 以序列化后的完整快照做“指纹”：仅当状态有变化才推送一条 SSE 事件；
        # 无进展的轮询保持静默，避免浏览器端无谓重绘与历史堆积。
        payload = json.dumps(current.to_dict(), ensure_ascii=False)
        if payload != previous:
            yield f"data: {payload}\n\n"
            previous = payload
        if current.status in {"completed", "failed", "cancelled"}:
            return
        await asyncio.sleep(poll_interval)


def _require_chart(song_dir: Path, difficulty: int) -> None:
    song = parse_maidata(str(song_dir / "maidata.txt"))
    if difficulty not in song.charts:
        raise HTTPException(status_code=404, detail="歌曲没有这个难度")


def read_meter(song_dir: Path, difficulty: int) -> dict[str, Any]:
    """读取该难度拍号 JSON；尚未创建时返回可编辑的 4/4 默认值而不写盘。"""
    _require_chart(song_dir, difficulty)
    path = meter_file_path(song_dir, difficulty)
    if not path.is_file():
        # 尚无拍号文件时返回“整曲 4/4”的可编辑默认值（exists=false 提示前端未保存）；
        # 结构与落盘格式一致，但此 GET 请求不写盘，保存由下方 PUT 路由完成。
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
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
        raise HTTPException(status_code=422, detail=f"拍号配置无效: {exc}") from exc
    data = meter.to_dict(difficulty)
    path = meter_file_path(song_dir, difficulty)
    _atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {"saved": True, "data": data}


_sweep_lock = threading.Lock()


def save_sweep_edits(folder: Path, difficulty: int, revision: str, edits: SweepEdits) -> str:
    """本地编辑与 Web 共用保存入口。在原子替换之前检查修改冲突，失败不改历史。"""
    def check_revision():
        if sweep_revision(folder, difficulty) != revision:
            raise HTTPException(409, "谱面或标记已在其他窗口修改，请重新加载后再编辑")

    with _sweep_lock:
        try:
            check_revision()
            _atomic_text(sweep_json_path(folder, difficulty), edits.serialize(difficulty),
                         before_replace=check_revision)
        except OSError as exc:
            raise HTTPException(503, f"扫键标记暂时无法写入，请稍后重试（{exc}）") from exc
        return sweep_revision(folder, difficulty)


def _sweep_data(folder: Path, difficulty: int):
    from .visualize import compute_rhythm_events

    content = (folder / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    if difficulty not in song.charts:
        raise HTTPException(404, "歌曲没有这个难度")
    try:
        events = compute_rhythm_events(song.charts[difficulty])
        state = apply_sweep_marks(events, folder, difficulty)
        return events, state, sweep_revision(folder, difficulty, content=content, state=state)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, f"无法读取扫键标记（{exc}）") from exc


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
        raise HTTPException(409, "谱面或标记已在其他窗口修改，请重新加载后再编辑")
    if not state.editable:
        raise HTTPException(409, "旧扫键谱与原谱不一致，请先检查旧文件")
    try:
        edits = SweepEdits.from_dict(data.get("edits"), difficulty)
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc
    keys = {beat_key(e["beat"]) for e in events}
    # 保留谱面变化后暂时找不到的修正，但不能注入虚构拍位。
    if (edits.added - state.edits.added - keys) or (edits.removed - state.edits.removed - keys):
        raise HTTPException(422, "扫键修正必须对应现有节奏点")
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
        raise HTTPException(422, f"扫键谱面无法按拍号分行（{exc}）") from exc
    exists = state.path.is_file()
    return {"exists": exists, "difficulty": difficulty, "source": "difficulty" if exists else "maidata",
            "content": content, "markers": _valid_sweep_marker_count(content),
            "sha256": _sha256_text(content), "revision": revision}


def write_sweep(song_dir: Path, difficulty: int, content: str) -> dict[str, Any]:
    """校验旧客户端的 /S 文本，提取有效节奏点并转换为 JSON 修正。"""
    events, state, revision = _sweep_data(song_dir, difficulty)
    if not state.editable:
        raise HTTPException(409, "旧扫键谱与原谱不一致，请先检查旧文件")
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
        raise HTTPException(422, f"扫键标记文件无效（{exc}）") from exc
    edits = SweepEdits.from_marked(state.automatic, frozenset(marked))
    revision = save_sweep_edits(song_dir, difficulty, revision, edits)
    return {"saved": True, "difficulty": difficulty, "source": "difficulty", "content": content,
            "markers": len(marked), "sha256": _sha256_text(content), "revision": revision}


def create_app(
    *,
    config_file: str | Path | None = None,
    songs_root: str | Path | None = None,
) -> FastAPI:
    """构建独立应用实例；可覆盖配置文件或歌曲根目录，便于本地启动与测试。

    路由闭包绑定启动时解析的 root，而可查询设置放在 app.state 中；因此保存
    设置后仍提示重启，以便重新创建根目录、任务管理器等运行时资源。
    """
    config, warnings = load_config(config_file)
    root = Path(songs_root).resolve() if songs_root else resolve_songs_root(config)
    root.mkdir(parents=True, exist_ok=True)
    job_manager = JobManager(PROJECT_ROOT)
    song_catalog = _SongCatalogIndex(root)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """把队列清理绑定到应用生命周期，服务退出时停止尚未完成的分析。"""
        try:
            yield
        finally:
            job_manager.shutdown()

    app = FastAPI(
        title="Maimai Rhythm Analysis",
        version="1.0",
        lifespan=lifespan,
    )
    app.state.config_file = Path(config_file).resolve() if config_file else None
    app.state.config = config
    app.state.config_warnings = warnings
    app.state.songs_root = root
    app.state.jobs = job_manager
    app.state.song_catalog = song_catalog
    app.state.shutdown_requested = threading.Event()
    app.mount("/static", StaticFiles(directory=str(WEB_ROOT)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index():
        """返回前端入口 HTML；其脚本和样式通过 /static 挂载点加载。"""
        return FileResponse(WEB_ROOT / "index.html")

    @app.get("/api/health")
    def health():
        """供重复启动检测使用的轻量存活探针，不触发歌曲或编码器扫描。"""
        return {"status": "ok"}

    @app.get("/api/system")
    def system(refresh: bool = Query(default=False)):
        """返回 FFmpeg/编码器与 MajdataView 环境状态；refresh 强制重探编码能力。"""
        # render_preview 会导入 NumPy/SciPy，仅在查询环境卡片时承担这部分成本，
        # 避免拖慢 Web 服务启动以及无需检测环境的其他接口。
        from .render_preview import default_majdata_home

        ffmpeg = find_binary("ffmpeg")
        ffprobe = find_binary("ffprobe")
        capabilities = None
        capability_error = None
        if ffmpeg:
            try:
                capabilities = detect_capabilities(
                    ffmpeg=ffmpeg,
                    ffprobe=ffprobe,
                    preference=app.state.config["encoder"],
                    refresh=refresh,
                ).to_dict()
            except Exception as exc:
                capability_error = str(exc)
        majdata = default_majdata_home()
        return {
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "capabilities": capabilities,
            "capability_error": capability_error,
            "majdata_home": str(majdata),
            "majdata_available": (majdata / "MajdataView.exe").is_file(),
            "config_warnings": app.state.config_warnings,
        }

    @app.get("/api/songs")
    def songs(
        catalog: bool = Query(default=False),
        refresh: bool = Query(default=False),
    ):
        """列出歌曲；catalog=true 走卡片缓存，默认返回含产物标记的即时摘要。"""
        if catalog:
            return {"songs": song_catalog.get(refresh=refresh)}
        result = []
        for directory in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
            if not directory.is_dir() or not (directory / "maidata.txt").is_file():
                continue
            try:
                result.append(_song_summary(directory))
            except Exception as exc:
                result.append({
                    "id": directory.name,
                    "title": directory.name,
                    "error": str(exc),
                    "difficulties": [],
                })
        return {"songs": result}

    @app.get("/api/songs/{song_id}")
    def song(song_id: str):
        """返回已校验歌曲目录的完整工作区信息和各难度产物状态。"""
        return _song_info(_safe_song(root, song_id))

    @app.get("/api/songs/{song_id}/cover")
    def song_cover(song_id: str):
        """优先响应缩略封面；版本化 URL 允许浏览器把同一图片长期视为不可变。"""
        song_dir = _safe_song(root, song_id)
        cover = _cover_path(song_dir)
        if cover is None:
            raise HTTPException(status_code=404, detail="歌曲没有封面")
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        try:
            thumbnail = _cover_thumbnail(song_dir, cover)
        except (OSError, ValueError):
            # 图片格式异常或被占用时退回原图，避免缩略失败影响整张歌曲卡片；
            # 原图同样使用带版本号的 URL，因此可以沿用长期缓存策略。
            return FileResponse(cover, headers=headers)
        return FileResponse(thumbnail, media_type="image/webp", headers=headers)

    @app.get("/api/songs/{song_id}/meter/{difficulty}")
    def get_meter(song_id: str, difficulty: int):
        return read_meter(_safe_song(root, song_id), difficulty)

    @app.put("/api/songs/{song_id}/meter/{difficulty}")
    def put_meter(song_id: str, difficulty: int, payload: JsonPayload):
        return write_meter(_safe_song(root, song_id), difficulty, payload.data)

    @app.get("/api/songs/{song_id}/sweep-points/{difficulty}")
    def get_sweep_points(song_id: str, difficulty: int):
        return read_sweep_points(_safe_song(root, song_id), difficulty)

    @app.put("/api/songs/{song_id}/sweep-points/{difficulty}")
    def put_sweep_points(song_id: str, difficulty: int, payload: JsonPayload):
        return write_sweep_points(_safe_song(root, song_id), difficulty, payload.data)

    @app.get("/api/songs/{song_id}/sweep/{difficulty}")
    def get_sweep(song_id: str, difficulty: int):
        return read_sweep(_safe_song(root, song_id), difficulty)

    @app.put("/api/songs/{song_id}/sweep/{difficulty}")
    def put_sweep(song_id: str, difficulty: int, payload: TextPayload):
        return write_sweep(_safe_song(root, song_id), difficulty, payload.content)

    @app.get("/api/songs/{song_id}/sweep")
    @app.put("/api/songs/{song_id}/sweep")
    def sweep_requires_difficulty(song_id: str):
        """拒绝未指定难度的旧式入口，避免把人工标记误写入其他难度。"""
        _safe_song(root, song_id)
        raise HTTPException(status_code=400, detail="请在扫键文件接口中指定难度")

    @app.get("/api/settings")
    def get_settings():
        """返回应用持有的当前配置对象，供设置表单初始化。"""
        return app.state.config

    @app.put("/api/settings")
    def put_settings(payload: JsonPayload):
        """完整校验并保存设置，刷新内存副本，同时提示重启运行时资源。"""
        try:
            validated = validate_config(payload.data)
            saved = save_config(validated, app.state.config_file)
        except ConfigError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        app.state.config = saved
        return {"saved": True, "restart_required": True, "data": saved}

    @app.post("/api/jobs")
    def create_job(payload: JobRequest):
        """验证歌曲和难度后立即入队，返回任务 ID 及初始快照。"""
        song_dir = _safe_song(root, payload.song_id)
        song = parse_maidata(str(song_dir / "maidata.txt"))
        if payload.difficulty not in song.charts:
            raise HTTPException(status_code=422, detail="歌曲没有这个难度")
        return app.state.jobs.submit(
            song_dir, payload.difficulty, payload.force,
        ).to_dict()

    @app.get("/api/jobs")
    def jobs():
        """按时间倒序返回管理器尚保留的任务，便于恢复或查看运行历史。"""
        return {"jobs": [job.to_dict() for job in app.state.jobs.list()]}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        """返回单个任务快照；前端在 SSE 连接异常时也通过此接口补查状态。"""
        result = app.state.jobs.get(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return result.to_dict()

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str):
        """建立任务 SSE 长连接，禁用缓存和代理缓冲以及时呈现进度。"""
        if app.state.jobs.get(job_id) is None:
            raise HTTPException(status_code=404, detail="任务不存在")

        return StreamingResponse(
            _job_event_stream(
                app.state.jobs,
                job_id,
                shutdown_requested=app.state.shutdown_requested,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str):
        """发出取消请求并返回当前快照；运行中任务稍后由工作线程确认终态。"""
        result = app.state.jobs.cancel(job_id)
        if result is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return result.to_dict()

    @app.get("/library/{relative:path}")
    def library(relative: str):
        """提供歌曲库范围内的文件，让分析 HTML 能按相对路径加载视频和节奏图。"""
        path = _safe_library_file(root, relative)
        # analysis.html 内联了本次 offset，SVG 则内联了拍号网格。
        # 禁止复用这两类旧产物，否则重新处理后文件已落盘，
        # 新打开的前端仍可能显示旧延迟或旧节奏条。
        headers = ({"Cache-Control": "no-store"}
                   if path.suffix.casefold() in {".html", ".svg"} else None)
        return FileResponse(path, headers=headers)

    @app.exception_handler(ConfigError)
    async def config_error_handler(_request, exc: ConfigError):
        """将未在路由中转换的配置错误统一包装为客户端可展示的 422 响应。"""
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    return app


def _free_port(host: str) -> int:
    """临时绑定 host 的端口 0，让系统分配端口并返回其编号。"""
    with socket.socket() as server:
        server.bind((host, 0))
        return int(server.getsockname()[1])


def _running_instance_url() -> str | None:
    """读取实例记录并用健康检查确认地址仍可用，失效记录视为没有运行实例。"""
    try:
        state = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
        url = str(state["url"])
        # 健康检查限时 0.6 秒：实例记录可能滞后或端口已被释放，快速失败视为无运行实例
        with urllib.request.urlopen(f"{url}api/health", timeout=0.6) as response:
            if response.status == 200:
                return url
    except Exception:
        return None
    return None


def _cleanup_stale_videos(songs_root: Path, max_age_days: int = 5, dry_run: bool = False):
    """按修改时间清理超过 max_age_days 天的预览视频和节奏条视频。

    仅扫描约定的 outputs 难度子目录；删除节奏条视频时，若其名称正是元数据
    记录的当前文件，也一并移除该元数据。dry_run 只统计匹配数量，不删除文件，
    此模式不累积文件字节数。
    """
    now = time.time()
    cutoff = now - max_age_days * 86400  # 86400 = 一天的秒数，换算过期时间点
    deleted_bytes = 0
    deleted_count = 0
    # 只清理约定目录下的两类大体积视频：各难度预览视频 outputs/*/video/preview.mp4，
    # 与分析页长条视频 outputs/*/strip/strip_video*.mp4（文件名可能带随机后缀）。
    patterns = ["outputs/*/video/preview.mp4", "outputs/*/strip/strip_video*.mp4"]

    if not songs_root.is_dir():
        return

    for song_dir in sorted(songs_root.iterdir()):
        if not song_dir.is_dir():
            continue
        for pattern in patterns:
            for candidate in song_dir.glob(pattern):
                try:
                    mtime = candidate.stat().st_mtime
                except OSError:
                    continue
                if mtime < cutoff:
                    size = candidate.stat().st_size if not dry_run else 0
                    if not dry_run:
                        try:
                            candidate.unlink()
                            if candidate.name.startswith("strip_video"):
                                # 长条视频旁的 strip_video.json 登记“当前使用的分段视频文件名”；
                                # 若被删的正是登记文件，则同步移除元数据，避免前端引用已消失的视频。
                                metadata_path = candidate.with_name(
                                    "strip_video.json"
                                )
                                try:
                                    metadata = json.loads(
                                        metadata_path.read_text(encoding="utf-8")
                                    )
                                except (OSError, ValueError, TypeError):
                                    metadata = {}
                                if metadata.get("filename") == candidate.name:
                                    metadata_path.unlink(missing_ok=True)
                        except OSError as exc:
                            print(f"  无法删除 {candidate}: {exc}")
                            continue
                    deleted_bytes += size
                    deleted_count += 1

    if deleted_count > 0:
        mb = deleted_bytes / (1024 * 1024)
        print(f"视频清理: 已删除 {deleted_count} 个超过 {max_age_days} 天的视频文件"
              f" ({mb:.1f} MB)" + (" [试运行]" if dry_run else ""))


def _run_web_server(uvicorn_module, app: FastAPI, *, host: str, port: int) -> None:
    """启动 Uvicorn，并在 Ctrl+C 时先通知 SSE 长连接自行结束。

    uvicorn_module 作为参数传入，主入口可延迟导入依赖；服务从未成功启动时
    以退出码 3 结束，区分正常关闭与启动失败。
    """
    shutdown_requested = app.state.shutdown_requested

    class InterruptibleServer(uvicorn_module.Server):
        """在 Uvicorn 原有退出处理之前发布共享的关闭事件。"""
        def handle_exit(self, sig, frame) -> None:
            shutdown_requested.set()
            super().handle_exit(sig, frame)

    config = uvicorn_module.Config(
        app,
        host=host,
        port=port,
        log_level="info",
        # 优雅停机宽限：让存量 SSE 长连接在超时前自行结束（_job_event_stream 检查
        # shutdown_requested），避免 Ctrl+C 后仍挂在 asyncio.sleep 上拖住进程退出。
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
    )
    server = InterruptibleServer(config=config)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    # started 仅在监听真正建立后为 True；绑定失败/端口被占等启动错误以退出码 3
    # 结束，与正常退出(0)、缺少依赖(2)区分。
    if not server.started:
        raise SystemExit(3)


def main(argv: list[str] | None = None) -> int:
    """解析命令行并启动本地服务，复用已有实例；返回供命令行使用的退出码。

    命令行 host/port 优先于配置，端口为 0 时申请空闲端口。实例记录保存当前
    PID 和 URL，退出时仅清理仍属于本进程的记录，避免误删其他实例写入的状态。
    退出码约定：0=正常退出或复用已有实例，2=缺少 Uvicorn 依赖，3=服务未能启动。
    """
    parser = argparse.ArgumentParser(description="启动 Maimai Rhythm Analysis 本地 Web 应用")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    config, warnings = load_config()
    for warning in warnings:
        print(f"警告: {warning}")

    # 启动时清理超过 5 天的视频文件
    songs_root = resolve_songs_root(config)
    _cleanup_stale_videos(songs_root)

    existing = _running_instance_url()
    if existing:
        print(f"Web 应用已经在运行: {existing}")
        if not args.no_browser:
            webbrowser.open(existing)
        return 0
    host = args.host or config["web"]["host"]
    configured_port = config["web"]["port"] if args.port is None else args.port
    port = configured_port or _free_port(host)
    try:
        import uvicorn
    except ModuleNotFoundError as exc:
        if exc.name != "uvicorn":
            raise
        print(
            "缺少 Web 服务依赖 Uvicorn。请先在当前 Python 环境运行：\n"
            f'  "{sys.executable}" -m pip install -r "{PROJECT_ROOT / "requirements.txt"}"',
            file=sys.stderr,
        )
        return 2
    should_open = config["web"]["open_browser"] and not args.no_browser
    if should_open:
        # 延迟约 0.8 秒再开浏览器：等 Uvicorn 完成端口绑定，避免页面先于服务到达；
        # 放后台守护线程，不阻塞下方实例记录写入与 server.run() 的执行顺序。
        threading.Thread(
            target=lambda: (time.sleep(0.8), webbrowser.open(f"http://{host}:{port}/")),
            daemon=True,
        ).start()
    print(f"Maimai Rhythm Analysis: http://{host}:{port}/", flush=True)
    url = f"http://{host}:{port}/"
    # 实例记录同时保存 PID 与 URL：URL 供后续启动的实例做健康探测后复用，
    # PID 供本进程退出时确认“记录仍归我所有”再清理（见下方 finally 块）。
    _atomic_text(
        INSTANCE_FILE,
        json.dumps({"pid": os.getpid(), "url": url}, ensure_ascii=False),
        backup=False,
    )
    try:
        _run_web_server(uvicorn, create_app(), host=host, port=port)
    finally:
        try:
            state = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
            # 仅当记录仍属于本进程才清除：若其他实例已覆写该文件，pid 不匹配，
            # 则保留其记录，避免误删别的运行实例写入的状态。
            if state.get("pid") == os.getpid():
                INSTANCE_FILE.unlink()
        except (OSError, ValueError, TypeError):
            pass
    return 0


if __name__ == "__main__":
    # 以脚本方式（python -m mra.web_app）运行时，用 main() 的退出码结束进程
    # （0/2/3 语义见 main 的 docstring）
    raise SystemExit(main())
