"""可选的本机键音。按跨过的音符时间触发，暂停或拖动时清除上一次定位。"""
from __future__ import annotations

from bisect import bisect_right
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Slot
from PySide6.QtMultimedia import QSoundEffect

from ..simai_parser import NoteType


def key_events(notes):
    events = set()
    for n in notes:
        if n.note_type == NoteType.SLIDE:
            segments = n.extra.get("segments", [])
            wait = next((s["wait"] for s in segments if s["dur"]), 0.)
            events.add((n.time_sec + wait, "slide"))
            if n.is_break:
                events.add((n.time_sec + n.duration_sec, "break_tap"))
            continue
        sound = ("touch" if not n.button else "break_tap" if n.is_break
                 else "tap_ex" if n.is_ex else "tap_perfect")
        events.add((n.time_sec, sound))
        if n.duration_sec:
            events.add((n.time_sec + n.duration_sec, "answer"))
        if n.is_firework:
            events.add((n.time_sec + n.duration_sec, "touch_hanabi"))
    return sorted(events)


class KeySounds(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.effects = {}
        self.events = []
        self.cursor = None

    def set_chart(self, preview):
        self.reset()
        self.events = key_events(preview.notes) if preview else []

    @Slot(result=bool)
    def prepare(self):
        """用户打开键音后才初始化音频设备。缺少配套工具不影响谱面预览。"""
        if not self.effects:
            from ..render_preview import default_majdata_home
            self.load(default_majdata_home() / "SFX")
        return bool(self.effects)

    def load(self, root: Path):
        for name in ("tap_perfect", "tap_ex", "break_tap", "touch", "slide", "answer", "touch_hanabi"):
            path = root / (name + ".wav")
            if path.is_file():
                effect = QSoundEffect(self)
                effect.setSource(QUrl.fromLocalFile(str(path)))
                self.effects[name] = effect

    @Slot()
    def reset(self):
        self.cursor = None
        for effect in self.effects.values():
            if effect.isPlaying():
                effect.stop()

    @Slot(float, float)
    def advance(self, position_ms: float, volume: float):
        t = position_ms / 1000
        before = self.cursor
        self.cursor = t
        if before is None or not 0 <= t - before < .2:
            return
        start = bisect_right(self.events, before, key=lambda event: event[0])
        for index in range(start, len(self.events)):
            at, name = self.events[index]
            if at > t:
                break
            effect = self.effects.get(name)
            if volume > 0 and effect and effect.isLoaded():
                effect.setVolume(volume * .48)
                effect.play()
