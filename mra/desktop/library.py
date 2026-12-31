"""桌面曲库卡片、组合检索、排序和个人收藏。"""
from __future__ import annotations

import math
from pathlib import Path
import re
import unicodedata

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Signal, Slot, QUrl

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


def _level_key(text):
    """只有显示等级的 13+ 排在 13.x 与 14 之间，不把加号当作具体定数。"""
    text = normalized(text)
    if not re.fullmatch(r"\d{1,2}(?:\.\d+|\+)?", text):
        return None
    value = float(text.rstrip("+"))
    return int(value), text.endswith("+"), value


def _natural(text):
    return tuple(int(s) if i % 2 else s for i, s in enumerate(re.split(r"(\d{1,16})", normalized(text))))


def _bpm(row):
    try:
        value = float(row.get("bpm"))
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) and value > 0 else None


# 不同曲包的同一分类有时省略了连接符。
_GENRES = {normalized(g).replace("&", ""): g for g in (
    "POPS＆アニメ", "niconico＆ボーカロイド", "ゲーム＆バラエティ", "オンゲキ＆CHUNITHM",
)}
_NO_VERSION = "未标注版本"
_NO_GENRE = "未分类"


def _genre(row):
    name = row.get("genre") or _NO_GENRE
    return _GENRES.get(normalized(name).replace("&", ""), name)


def _version(row):
    if row.get("version"):
        return row["version"]
    number = row.get("version_id")
    return _NO_VERSION if number is None else f"版本 #{number}"


def _filter_values(value):
    """兼容单选值和多选列表。None 表示不限，搜索取交集后的空集表示无匹配。"""
    if not value:
        return None
    return set(value) if isinstance(value, (list, tuple, set)) else {value}


def _require(values, term):
    return {term} if values is None else values & {term}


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
             261: b"songBpm", 262: b"badges", 263: b"chartType", 264: b"favorite",
             265: b"songVersion", 266: b"songGenre", 267: b"songNumber", 268: b"matchedChart"}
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
        self.sort_key = ""
        self.descending = False
        self.by_key = {}
        self._matches = {}
        self._text = {}
        self._alternatives = {}
        self._version_ids = {}
        self._genres = set()

    def _version_order(self, descending):
        known = [name for name, n in self._version_ids.items() if n is not None]
        other = [name for name, n in self._version_ids.items() if n is None and name != _NO_VERSION]
        return (sorted(known, key=self._version_ids.get, reverse=descending)
                + sorted(other, key=_natural, reverse=descending)
                + ([_NO_VERSION] if _NO_VERSION in self._version_ids else []))

    @Property("QStringList", notify=catalogChanged)
    def versionOptions(self):
        return self._version_order(True)

    @Property("QStringList", notify=catalogChanged)
    def classicVersions(self):
        # FiNALE (12) 是最后一代旧框。缺少版本编号时按名称识别。
        names = {"maimai", "green", "orange", "pink", "murasaki", "milk", "finale"}
        return [v for v, number in self._version_ids.items()
                if (number <= 12 if number is not None else v.casefold().removesuffix(" plus") in names)]

    @Property("QStringList", notify=catalogChanged)
    def genreOptions(self):
        return sorted(self._genres, key=lambda g: (g == _NO_GENRE, normalized(g)))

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
                    if song.get("cover_version"):
                        url.setQuery("v=" + song["cover_version"])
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
        if role == 265:
            return _version(song)
        if role == 266:
            return _genre(song)
        if role == 267:
            return str(song["short_id"]) if song.get("short_id") is not None else ""
        if role == 268:
            return self.matchedDifficulty(key)

    def replace(self, rows):
        if self.all_rows == rows:
            return
        self.by_key = {r["id"]: r for r in rows}
        self._text = {}
        self._alternatives = {}
        self._version_ids = {}
        self._genres = set()
        for r in rows:
            version, genre = _version(r), _genre(r)
            if self._version_ids.get(version) is None:
                self._version_ids[version] = r.get("version_id")
            self._genres.add(genre)
            fields = (r["id"], r.get("artist", ""), r.get("title", ""), version, genre, genre.replace("＆", ""))
            self._text[r["id"]] = normalized(" ".join(fields))
            title = _base_title(r)
            if title:
                self._alternatives.setdefault(title, []).append(r)
        self.all_rows = rows
        self.covers.clear()
        self._filter(catalog_update=True)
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

    @Slot(str, bool)
    def setSort(self, key, descending):
        if key not in ("", "title", "artist", "version", "genre", "chart_type", "bpm", "level", "charts", "short_id"):
            return
        self.sort_key, self.descending = key, descending
        self._filter()

    def _sorted(self, rows, levels):
        field = self.sort_key
        if not field:
            return rows[::-1] if self.descending else rows
        if field == "version":
            ranks = {name: i for i, name in enumerate(self._version_order(self.descending))}
            return sorted(rows, key=lambda row: ranks[_version(row)])

        def value(row):
            if field == "level":
                return levels.get(row["id"])
            if field == "charts":
                return len(row.get("difficulties", []))
            if field == "bpm":
                return _bpm(row)
            if field == "short_id":
                return row.get(field)
            if field == "genre":
                return _genre(row) if row.get("genre") else None
            return _natural(row[field]) if row.get(field) else None

        # 同值按原曲库或最近记录的顺序，缺失的元数据在两个方向都置底。
        known, missing = [], []
        for row in rows:
            sort_value = value(row)
            if sort_value is None:
                missing.append(row)
            else:
                known.append((sort_value, row))
        known.sort(key=lambda pair: pair[0], reverse=self.descending)
        return [row for _, row in known] + missing

    def _matching_rows(self, filters, *, preview=False):
        rows = self.all_rows
        if self.collection == "favorites":
            rows = [r for r in rows if r["id"] in self.preferences.favorites]
        elif self.collection:
            rows = [self.by_key[key] for key in getattr(self.preferences, self.collection)
                    if key in self.by_key]
        targets = {}
        sort_levels = {}
        by_level = not preview and self.sort_key == "level"
        if self.query or filters or by_level:
            words = self.query.split()
            versions = _filter_values(filters.get("version"))
            genres = _filter_values(filters.get("genre"))
            kinds = _filter_values(filters.get("type"))
            numbers = _filter_values(filters.get("difficulty"))
            levels, keywords = None, []
            # 同一栏的勾选项任选其一，搜索框中的每个词都要同时满足。
            for word in words:
                if word in ("标准", "dx", "宴"):
                    kinds = _require(kinds, word.upper())
                elif word in _DIFFICULTIES:
                    numbers = _require(numbers, _DIFFICULTIES[word])
                elif re.fullmatch(r"\d{1,2}(?:\.\d+|\+)", word):
                    levels = _require(levels, _level(word))
                else:
                    keywords.append(word)
            low, high = filters.get("levelMin"), filters.get("levelMax")
            bpm_low, bpm_high = filters.get("bpmMin"), filters.get("bpmMax")
            filtered = []
            for row in rows:
                key = row["id"]
                if ((versions is not None and _version(row) not in versions)
                        or (genres is not None and _genre(row) not in genres)
                        or (kinds is not None and row.get("chart_type") not in kinds)
                        or any(w not in self._text[key] and w != f"#{row.get('short_id')}" for w in keywords)
                        or ((bpm_low or bpm_high) and not _in_range(_bpm(row), bpm_low, bpm_high))):
                    continue
                # 难度和定数必须同时命中同一张谱，打开卡片也选中该谱。
                if numbers is not None and row.get("chart_type") == "宴":
                    continue
                matches = row.get("difficulties", [])
                if numbers is not None or levels is not None or low or high:
                    matches = [c for c in matches
                               if (numbers is None or c["id"] in numbers)
                               and (levels is None or _level(c["level"]) in levels)
                               and _in_range(c["level"], low, high)]
                    if not matches:
                        continue
                    if not preview:
                        targets[key] = default_target_difficulties(c["id"] for c in matches)[0]
                if by_level:
                    # 只比较通过筛选的谱面，卡片高亮和点击均使用该谱。
                    for chart in matches:
                        level = _level_key(chart.get("level", ""))
                        if level is not None and (key not in sort_levels or level > sort_levels[key]):
                            sort_levels[key] = level
                            targets[key] = chart["id"]
                filtered.append(row)
            rows = filtered
        return rows, targets, sort_levels

    @Slot("QVariantMap", result=int)
    def previewCount(self, filters):
        """预览沿用当前集合与搜索词，不改变已应用的条件和高亮谱面。"""
        return len(self._matching_rows(filters, preview=True)[0])

    def _filter(self, *, catalog_update=False):
        rows, self._matches, sort_levels = self._matching_rows(self.filters)
        rows = self._sorted(rows, sort_levels)
        n = len(self.rows)
        if catalog_update and n < len(rows) and rows[:n] == self.rows:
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
                for r in self._alternatives.get(_base_title(selected), ())
                if r.get("chart_type") and r["chart_type"] != selected.get("chart_type")]

    @Slot(str, result=int)
    def indexOf(self, key):
        return next((i for i, r in enumerate(self.rows) if r["id"] == key), -1)

    @Slot(int, result=str)
    def keyAt(self, index):
        return self.rows[index]["id"] if 0 <= index < len(self.rows) else ""
