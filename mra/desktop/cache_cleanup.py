"""桌面运行期间定期回收可重新生成的缓存。只检查应用专用目录中的已知文件。"""
from __future__ import annotations

from contextlib import suppress
import json
import os
from pathlib import Path
import re
from threading import Event, Thread
import time

from ..song_store import _SongCatalogIndex
from .preview_temp import _regular, _unused, clear_stale_previews


_INTERVAL = 30 * 60
_DAY = 24 * 60 * 60
_QML = re.compile(r"[0-9a-f]{40}\.qmlc")
_CATALOG = re.compile(r"song-catalog-[0-9a-f]{20}\.json")


def _is_qml(path: Path) -> bool:
    with path.open("rb") as stream:
        return stream.read(8) == b"qv4cdata"


def _is_catalog(path: Path) -> bool:
    data = json.loads(path.read_text(encoding="utf-8"))
    return (isinstance(data, dict)
            and set(data) == {"version", "root", "root_mtime_ns", "stamps", "songs"}
            and data["version"] == _SongCatalogIndex.VERSION
            and isinstance(data["root"], str)
            and path.name == _SongCatalogIndex.cache_filename(data["root"])
            and isinstance(data["root_mtime_ns"], int)
            and isinstance(data["stamps"], dict) and isinstance(data["songs"], list)
            and all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in data["songs"]))


def _expire(folder: Path, pattern, check, cutoff: float, *, keep: Path | None = None):
    with suppress(OSError):
        if not _regular(folder, directory=True):
            return
        for path in folder.iterdir():
            if path == keep or not pattern.fullmatch(path.name):
                continue
            with suppress(OSError, ValueError, RecursionError):
                before = path.lstat()
                if before.st_mtime >= cutoff or not _regular(path) or not check(path):
                    continue
                # 读取期间另一进程可能已经替换或打开了文件。
                after = path.lstat()
                if (os.path.samestat(before, after) and before.st_mtime_ns == after.st_mtime_ns
                        and _regular(path) and _unused(path)):
                    path.unlink()


def _run(stop: Event, catalog: Path, qml: Path | None):
    # 同一线程在上一轮结束后再计时，避免慢磁盘上重叠扫描。退出时立即唤醒。
    while not stop.is_set():
        clear_stale_previews()
        now = time.time()
        if qml:
            _expire(qml, _QML, _is_qml, now - 7 * _DAY)
        _expire(catalog.parent, _CATALOG, _is_catalog, now - 30 * _DAY, keep=catalog)
        if stop.wait(_INTERVAL):
            break


def start_cache_cleanup(catalog: Path, qml: Path | None) -> Event:
    stop = Event()
    if os.name == "nt":
        Thread(target=_run, args=(stop, catalog, qml), name="mra-cache-cleanup", daemon=True).start()
    return stop
