"""桌面个人记录按曲库隔离，不写入歌曲目录或发行包。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path

from PySide6.QtCore import QObject, Property, QSaveFile, QIODevice, QStandardPaths, QTimer, Signal, Slot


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


def _preset(values):
    """只持久化可在筛选窗口编辑的字段。"""
    if not isinstance(values, dict):
        return {}
    result = {}
    for key in ("version", "genre", "type", "difficulty"):
        items = values.get(key)
        if not isinstance(items, list):
            continue
        if key == "difficulty":
            items = [n for n in items if type(n) is int and 1 <= n <= 7]
        else:
            items = [v for v in items if isinstance(v, str) and v]
        if items:
            result[key] = list(dict.fromkeys(items))
    for key in ("levelMin", "levelMax", "bpmMin", "bpmMax"):
        value = values.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,2})?", value):
            result[key] = value
    return result


UI_SCALES = (75, 80, 90, 100, 110, 125, 150, 175, 200)
FONT_SCALES = tuple(range(80, 141, 10))


def _scale(value, choices):
    return value if type(value) is int and value in choices else 100


class Preferences(QObject):
    warning = Signal(str)
    collectionChanged = Signal(str, str)
    bookmarksChanged = Signal()
    appearanceChanged = Signal()
    scaleAboutToChange = Signal()
    uiScaleChanged = Signal()
    fontScaleChanged = Signal()
    presetsChanged = Signal()

    def __init__(self, root: Path, parent=None, *, fixed_display=False):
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

        # 写回时保留不识别的个人配置项。
        self._previous = data

        def keys(field):
            values = data.get(field)
            return list(dict.fromkeys(k for k in values if isinstance(k, str))) if isinstance(values, list) else []

        self.favorites = set(keys("favorites"))
        self.played = keys("played")[:100]
        self.imports = keys("imports")
        self._playback = _playback(data.get("playback"))
        self._fixed_display = fixed_display
        self._ui_scale = _scale(data.get("uiScale"), UI_SCALES)
        self._font_scale = _scale(data.get("fontScale"), FONT_SCALES)
        self._glass = data.get("glass", True) is not False
        size = data.get("cardSize")
        self._card_size = size if type(size) is int and size in range(3) else 1
        self._focus = data.get("focusMode") is True
        self._presets = {}
        presets = data.get("filterPresets")
        if isinstance(presets, dict):
            for name, raw in presets.items():
                if name.strip() and (values := _preset(raw)):
                    self._presets[name] = values
        bookmarks = data.get("bookmarks")
        self._marks = {}
        if isinstance(bookmarks, dict):
            self._marks = {key: sorted({n for n in values if type(n) is int and 0 < n < 2**31})
                           for key, values in bookmarks.items() if isinstance(values, list)}

    # 播放控件只在创建时读取一次，后续写回不打断滑块拖动。
    initialPlayback = Property("QVariantMap", lambda self: dict(self._playback), constant=True)
    uiScales = Property("QVariantList", lambda self: list(UI_SCALES), constant=True)
    fontScales = Property("QVariantList", lambda self: list(FONT_SCALES), constant=True)

    @Property(int, notify=uiScaleChanged)
    def uiScale(self):
        return 100 if self._fixed_display else self._ui_scale

    @uiScale.setter
    def uiScale(self, value):
        if not self._fixed_display and value in UI_SCALES and self._ui_scale != value:
            self.scaleAboutToChange.emit()
            self._ui_scale = value
            self._schedule()
            self.uiScaleChanged.emit()

    @Property(int, notify=fontScaleChanged)
    def fontScale(self):
        return 100 if self._fixed_display else self._font_scale

    @fontScale.setter
    def fontScale(self, value):
        if not self._fixed_display and value in FONT_SCALES and self._font_scale != value:
            self.scaleAboutToChange.emit()
            self._font_scale = value
            self._schedule()
            self.fontScaleChanged.emit()

    uiFactor = Property(float, lambda self: self.uiScale / 100, notify=uiScaleChanged)
    fontFactor = Property(float, lambda self: self.fontScale / 100, notify=fontScaleChanged)

    def step_ui_scale(self, steps):
        index = UI_SCALES.index(self.uiScale) + steps
        self.uiScale = UI_SCALES[max(0, min(index, len(UI_SCALES) - 1))]

    @Property(bool, notify=appearanceChanged)
    def glass(self):
        return self._glass

    @glass.setter
    def glass(self, enabled):
        if self._glass != enabled:
            self._glass = enabled
            self._schedule()
            self.appearanceChanged.emit()

    @Property(int, notify=appearanceChanged)
    def cardSize(self):
        return self._card_size

    @cardSize.setter
    def cardSize(self, size):
        if size in range(3) and size != self._card_size:
            self._card_size = size
            self._schedule()
            self.appearanceChanged.emit()

    @Property(bool, notify=appearanceChanged)
    def focusMode(self):
        return self._focus

    @focusMode.setter
    def focusMode(self, enabled):
        if enabled != self._focus:
            self._focus = enabled
            self._schedule()
            self.appearanceChanged.emit()

    presetNames = Property("QStringList", lambda self: list(self._presets), notify=presetsChanged)

    @Slot(str, result="QVariantMap")
    def preset(self, name):
        return _preset(self._presets.get(name))

    @Slot(str, "QVariantMap")
    def savePreset(self, name, values):
        name, values = name.strip(), _preset(values)
        if name and values:
            self._presets[name] = values
            self._schedule()
            self.presetsChanged.emit()

    @Slot(str)
    def removePreset(self, name):
        if self._presets.pop(name, None) is not None:
            self._schedule()
            self.presetsChanged.emit()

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
        payload = json.dumps(dict(self._previous, favorites=sorted(self.favorites), played=self.played,
                                  uiScale=self._ui_scale, fontScale=self._font_scale,
                                  cardSize=self._card_size, focusMode=self._focus, filterPresets=self._presets,
                                  imports=self.imports, playback=self._playback, bookmarks=self._marks,
                                  glass=self._glass),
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
