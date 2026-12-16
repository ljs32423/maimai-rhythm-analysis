"""桌面个人记录按曲库隔离，不写入歌曲目录或发行包。"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import QObject, Property, QSaveFile, QIODevice, QStandardPaths, QTimer, Signal, Slot

from ..movie_settings import MovieSettings


def profile_path(root: Path) -> Path:
    base = os.environ.get("MRA_PROFILE_DIR")
    if not base:
        local = QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)
        base = Path(local) / "MRA" / "profiles"
    key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()[:20]
    return Path(base) / f"{key}.json"


def _playback(raw):
    data = raw if isinstance(raw, dict) else {}
    result = {}
    for key, low, high, default in (("rate", .25, 2, 1.), ("speed", 1, 12, 7.5),
                                    ("zoom", .5, 2, 1.), ("volume", 0, 1, .7)):
        value = data.get(key)
        if type(value) in (int, float) and low - 1e-6 <= value <= high + 1e-6 and math.isfinite(value):
            result[key] = min(high, max(low, value))
        else:
            result[key] = default
    for key, default in (("muted", False), ("keys", True)):
        result[key] = data[key] if isinstance(data.get(key), bool) else default
    return result


class Preferences(QObject):
    warning = Signal(str)
    collectionChanged = Signal(str, str)
    bookmarksChanged = Signal()
    appearanceChanged = Signal()
    movieSettingsChanged = Signal()

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.path = profile_path(root)
        self._timer = QTimer(self, singleShot=True, interval=300)
        self._timer.timeout.connect(self.flush)
        self._dirty = False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}

        def keys(field):
            values = data.get(field)
            return list(dict.fromkeys(k for k in values if isinstance(k, str))) if isinstance(values, list) else []

        self.favorites = set(keys("favorites"))
        self.played = keys("played")[:100]
        self.imports = keys("imports")
        self._playback = _playback(data.get("playback"))
        try:
            self.movie_settings = MovieSettings(**data.get("movieSettings", {}))
        except (TypeError, ValueError):
            self.movie_settings = MovieSettings()
        self._glass = data.get("glass", True) is not False
        bookmarks = data.get("bookmarks")
        self._marks = {}
        if isinstance(bookmarks, dict):
            self._marks = {key: sorted({n for n in values if type(n) is int and 0 < n < 2**31})
                           for key, values in bookmarks.items() if isinstance(values, list)}
        starts = data.get("coverStarts")
        self._cover_starts = {}
        if isinstance(starts, dict):
            self._cover_starts = {key: value for key, value in starts.items()
                                  if type(value) in (int, float) and 0 <= value <= 2**31}

    # 播放控件只在创建时读取一次，后续写回不打断滑块拖动。
    initialPlayback = Property("QVariantMap", lambda self: dict(self._playback), constant=True)
    movieSettings = Property("QVariantMap", lambda self: asdict(self.movie_settings),
                             notify=movieSettingsChanged)

    def save_movie_settings(self, settings: MovieSettings):
        previous = self.movie_settings
        if settings == previous:
            return
        self.movie_settings = settings
        self._dirty = True
        self.flush()
        if self._dirty:
            self.movie_settings = previous
            raise OSError("无法保存导出设置，请检查个人配置目录的写入权限")
        self.movieSettingsChanged.emit()

    @Property(bool, notify=appearanceChanged)
    def glass(self):
        return self._glass

    @glass.setter
    def glass(self, enabled):
        if self._glass != enabled:
            self._glass = enabled
            self._schedule()
            self.appearanceChanged.emit()

    @Slot("QVariantMap")
    def updatePlayback(self, data):
        values = _playback(data)
        if values != self._playback:
            self._playback = values
            self._schedule()

    @Slot(str)
    def toggleFavorite(self, key):
        if key:
            self.favorites.symmetric_difference_update({key})
            self._schedule()
            self.collectionChanged.emit("favorites", key)

    @Slot(str)
    def recordPlay(self, key):
        if key and self.played[:1] != [key]:
            self.played = [key] + [v for v in self.played if v != key][:99]
            self._schedule()
            self.collectionChanged.emit("played", key)

    def record_import(self, added):
        new = set(added)
        self.imports = list(added) + [v for v in self.imports if v not in new]
        self._schedule()
        self.collectionChanged.emit("imports", "")

    @Slot(str, int, result="QVariantList")
    def bookmarks(self, key, difficulty):
        return self._marks.get(f"{difficulty}:{key}", []).copy()

    def cover_start(self, key: str, difficulty: int) -> float | None:
        return self._cover_starts.get(f"{difficulty}:{key}")

    def set_cover_start(self, key: str, difficulty: int, seconds: float | None):
        """仅记手选起点的谱面时间。恢复自动后，下次导出会重新计算。"""
        index = f"{difficulty}:{key}"
        if self._cover_starts.get(index) == seconds:
            return
        if seconds is None:
            self._cover_starts.pop(index, None)
        else:
            self._cover_starts[index] = seconds
        self._schedule()

    @Slot(str, int, int)
    def toggleBookmark(self, key, difficulty, measure):
        if not key or not 1 <= difficulty <= 7 or measure < 1:
            return
        index = f"{difficulty}:{key}"
        marks = set(self._marks.get(index, []))
        marks.symmetric_difference_update({measure})
        if marks:
            self._marks[index] = sorted(marks)
        else:
            self._marks.pop(index, None)
        self._schedule()
        self.bookmarksChanged.emit()

    def _schedule(self):
        self._dirty = True
        self._timer.start()

    def flush(self):
        self._timer.stop()
        if not self._dirty:
            return
        payload = json.dumps(dict(favorites=sorted(self.favorites), played=self.played,
                                  imports=self.imports, playback=self._playback, bookmarks=self._marks,
                                  glass=self._glass, coverStarts=self._cover_starts,
                                  movieSettings=asdict(self.movie_settings)),
                             ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            file = QSaveFile(str(self.path))
            if (not file.open(QIODevice.WriteOnly) or file.write(payload) != len(payload)
                    or not file.commit()):
                raise OSError(file.errorString())
            self._dirty = False
        except OSError as exc:
            self.warning.emit(f"无法保存个人设置和记录：{exc}")
