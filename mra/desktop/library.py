"""桌面曲库卡片、组合检索和个人收藏。"""
from __future__ import annotations

import math
from pathlib import Path
import re
import unicodedata

from PySide6.QtCore import QAbstractListModel, QModelIndex, Signal, Slot, QUrl

from ..difficulty import DIFFICULTY_NAMES, default_target_difficulties
from .preferences import Preferences


def file_url(path: Path | None) -> str:
    return QUrl.fromLocalFile(str(path)).toString(QUrl.FullyEncoded) if path else ""


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def _base_title(song):
    return re.sub(r"\s*\[(?:dx|标准)\]$", "", normalized(song.get("title", "")))


def _level(text):
    text = normalized(text)
    if re.fullmatch(r"\d{1,2}\.\d+", text):
        return text.rstrip("0").rstrip(".")
    return text


def _in_range(value, minimum, maximum):
    if not minimum and not maximum:
        return True
    try:
        number = float(value)
        return (math.isfinite(number) and (not minimum or number >= float(minimum))
                and (not maximum or number <= float(maximum)))
    except (ValueError, TypeError):
        return False


_DIFFICULTIES = {normalized(name): n for n, name in DIFFICULTY_NAMES.items()}
_DIFFICULTIES["remaster"] = 6


class Library(QAbstractListModel):
    """只为 GridView 已实例化的卡片获取封面路径。"""
    roles = {257: b"songKey", 258: b"songName", 259: b"artistName", 260: b"artwork",
             261: b"songBpm", 262: b"badges", 263: b"chartType", 264: b"favorite"}
    catalogChanged = Signal()

    def __init__(self, root, parent=None, *, preferences=None):
        super().__init__(parent)
        self.root = root
        self.preferences = preferences or Preferences(root, self)
        self.preferences.collectionChanged.connect(self._collection_changed)
        self.rows, self.all_rows, self.covers = [], [], {}
        self.query = ""
        self.collection = ""
        self.filters = {}
        self.by_key = {}
        self._matches = {}
        self._text = {}
        self._versions = {}

    def roleNames(self):
        return self.roles

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        song = self.rows[index.row()]
        key = song["id"]
        if role == 257:
            return key
        if role == 258:
            return song.get("title") or key
        if role == 259:
            return song.get("artist", "")
        if role == 260:
            if key not in self.covers:
                # 扫描时已记录封面文件和版本。滚动时不再在 GUI 线程枚举歌曲目录。
                filename = song.get("cover_file")
                if filename and Path(filename).name == filename:
                    url = QUrl.fromLocalFile(str(self.root / key / filename))
                    url.setQuery((song.get("cover_url") or "").partition("?")[2])
                    self.covers[key] = url.toString(QUrl.FullyEncoded)
                else:
                    self.covers[key] = ""
            return self.covers[key]
        if role == 261:
            value = song.get("bpm") or "—"
            return f"{value:g}" if isinstance(value, (int, float)) else str(value)
        if role == 262:
            return song.get("difficulties", [])
        if role == 263:
            return song.get("chart_type", "")
        if role == 264:
            return key in self.preferences.favorites

    def replace(self, rows):
        if self.all_rows == rows:
            return
        self.by_key = {r["id"]: r for r in rows}
        self._text = {key: normalized(" ".join((key, r.get("artist", ""), r.get("title", ""))))
                      for key, r in self.by_key.items()}
        self._versions = {}
        for r in rows:
            title = _base_title(r)
            if title:
                self._versions.setdefault(title, []).append(r)
        self.all_rows = rows
        self.covers.clear()
        self._filter()
        self.catalogChanged.emit()

    @Slot(str, str)
    def _collection_changed(self, collection, key):
        if collection == self.collection:
            self._filter()
        elif collection == "favorites":
            index = self.index(self.indexOf(key))
            if index.isValid():
                self.dataChanged.emit(index, index, [264])

    @Slot(str)
    def showCollection(self, name):
        if name in ("", "favorites", "imports", "played"):
            self.collection = name
            self._filter()

    @Slot("QVariantMap")
    def setFilters(self, filters):
        self.filters = filters
        self._filter()

    @Slot(str)
    def search(self, text):
        self.query = normalized(text)
        self._filter()

    def _filter(self):
        rows = self.all_rows
        if self.collection == "favorites":
            rows = [r for r in rows if r["id"] in self.preferences.favorites]
        elif self.collection:
            rows = [self.by_key[key] for key in getattr(self.preferences, self.collection)
                    if key in self.by_key]
        self._matches = {}
        if self.query or self.filters:
            words = self.query.split()
            kinds = {self.filters.get("type", "")} - {""}
            numbers = {self.filters.get("difficulty", 0)} - {0}
            levels, keywords = set(), []
            for word in words:
                if word in ("标准", "dx"):
                    kinds.add(word.upper())
                elif word in _DIFFICULTIES:
                    numbers.add(_DIFFICULTIES[word])
                elif re.fullmatch(r"\d{1,2}(?:\.\d+|\+)", word):
                    levels.add(_level(word))
                else:
                    keywords.append(word)
            low, high = self.filters.get("levelMin"), self.filters.get("levelMax")
            bpm_low, bpm_high = self.filters.get("bpmMin"), self.filters.get("bpmMax")
            filtered = []
            for row in rows:
                key = row["id"]
                if (kinds - {row.get("chart_type")} or any(w not in self._text[key] for w in keywords)
                        or not _in_range(row.get("bpm"), bpm_low, bpm_high)):
                    continue
                # 难度和定数必须同时命中同一张谱，打开卡片也选中该谱。
                if numbers or levels or low or high:
                    matches = [c["id"] for c in row.get("difficulties", [])
                               if not numbers - {c["id"]} and (not levels or not levels - {_level(c["level"])})
                               and _in_range(c["level"], low, high)]
                    if not matches:
                        continue
                    self._matches[key] = default_target_difficulties(matches)[0]
                filtered.append(row)
            rows = filtered
        n = len(self.rows)
        if n < len(rows) and rows[:n] == self.rows:
            self.beginInsertRows(QModelIndex(), n, len(rows) - 1)
            self.rows = rows
            self.endInsertRows()
        else:
            self.beginResetModel()
            self.rows = rows
            self.endResetModel()

    @Slot(str, result=int)
    def matchedDifficulty(self, key):
        return self._matches.get(key, 0)

    @Slot(str, result="QVariantList")
    def alternatives(self, key):
        selected = self.by_key.get(key)
        if not selected:
            return []
        return [{"key": r["id"], "type": r["chart_type"]}
                for r in self._versions.get(_base_title(selected), ())
                if r.get("chart_type") and r["chart_type"] != selected.get("chart_type")]

    @Slot(str, result=int)
    def indexOf(self, key):
        return next((i for i, r in enumerate(self.rows) if r["id"] == key), -1)

    @Slot(int, result=str)
    def keyAt(self, index):
        return self.rows[index]["id"] if 0 <= index < len(self.rows) else ""
