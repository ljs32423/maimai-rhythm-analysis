"""扫键头的单一数据源。谱面负责节奏点，sweep.json 只保存按拍位索引的修正。"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .difficulty import sweep_json_path, sweep_source_path
from .sweep_marks import _publish_new_sweep_file, apply_sweep_maidata


def beat_key(beat: float) -> float:
    """消除解析浮点误差，使用真实四分拍位，避开音频偏移、拟合拍位和事件序号。"""
    return round(float(beat), 9)


def _beats(values: list) -> frozenset[float]:
    if not isinstance(values, list) or any(
        type(value) not in (int, float) or not math.isfinite(value) or value < 0
        for value in values
    ):
        raise ValueError("扫键拍位必须是有限非负数字的列表")
    beats = frozenset(map(beat_key, values))
    if len(beats) != len(values):
        raise ValueError("扫键拍位重复")
    return beats


@dataclass(frozen=True)
class SweepEdits:
    """不可变的编辑快照。empty 用于清空后从零标记，不会复活自动识别结果。"""

    base: str = "auto"
    added: frozenset[float] = frozenset()
    removed: frozenset[float] = frozenset()

    @classmethod
    def from_dict(cls, data: dict, difficulty: int) -> SweepEdits:
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 1):
            raise ValueError("不支持的 sweep.json 版本")
        if type(data.get("difficulty")) is not int or data["difficulty"] != difficulty:
            raise ValueError("sweep.json 的难度与当前谱面不符")
        if data.get("base") not in ("auto", "empty"):
            raise ValueError("无效的扫键识别模式")
        added, removed = _beats(data.get("added")), _beats(data.get("removed"))
        if added & removed or (data["base"] == "empty" and removed):
            raise ValueError("扫键修正互相冲突")
        return cls(data["base"], added, removed)

    @classmethod
    def from_marked(cls, automatic: frozenset[float], marked: frozenset[float]) -> SweepEdits:
        """将旧版完整标记转换为差集。即使人工删光了预填标记也能精确还原。"""
        if automatic and not marked:
            return cls("empty")
        return cls("auto", marked - automatic, automatic - marked)

    def as_dict(self, difficulty: int) -> dict:
        return {"version": 1, "difficulty": difficulty, "base": self.base,
                "added": sorted(self.added), "removed": sorted(self.removed)}

    def serialize(self, difficulty: int) -> str:
        return json.dumps(self.as_dict(difficulty), allow_nan=False, indent=2) + "\n"

    def marked(self, automatic: frozenset[float]) -> frozenset[float]:
        if self.base == "empty":
            return self.added
        return (automatic - self.removed) | self.added

    def toggled(self, beat: float, automatic: frozenset[float]) -> SweepEdits:
        key = beat_key(beat)
        enable = key not in self.marked(automatic)
        default = self.base == "auto" and key in automatic
        added, removed = self.added - {key}, self.removed - {key}
        if enable != default:
            if enable:
                added |= {key}
            else:
                removed |= {key}
        return SweepEdits(self.base, added, removed)


@dataclass
class SweepState:
    path: Path
    automatic: frozenset[float]
    edits: SweepEdits = SweepEdits()
    marker_hash: str = ""
    created: bool = False
    editable: bool = True
    warnings: list[str] = field(default_factory=list)


def marker_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def sweep_revision(folder: Path, difficulty: int, *, content: str | None = None,
                   state: SweepState | None = None) -> str:
    """编辑基准取自实际解析的输入，避免耗时的场景构建期间误接收其他窗口的新版本。

    提交前不传快照，从磁盘重算并比较。拍号不改变真实拍位，可以独立保存。
    """
    if content is None:
        content = (folder / "maidata.txt").read_text(encoding="utf-8-sig")
    if state is None:
        path = sweep_source_path(folder, difficulty)
        token = marker_hash(path.read_text(encoding="utf-8-sig")) if path.is_file() else ""
    else:
        path, token = state.path, state.marker_hash
    return marker_hash(f"{difficulty}/{path.name}/{token}/{content}")


def _marked(events: list[dict]) -> frozenset[float]:
    return frozenset(beat_key(e["beat"]) for e in events if e.get("is_sweep_start"))


def apply_sweep_marks(events: list[dict], song_dir: str | Path, difficulty: int) -> SweepState:
    """在刚计算的自动结果上应用修正。纯自动谱不建文件，旧谱仅在无损时迁移一次。"""
    folder = Path(song_dir)
    path = sweep_json_path(folder, difficulty)
    state = SweepState(sweep_source_path(folder, difficulty), _marked(events))
    if state.path != path:
        state.marker_hash = marker_hash(state.path.read_text(encoding="utf-8-sig"))
        legacy = apply_sweep_maidata(events, folder, difficulty)
        state.edits = SweepEdits.from_marked(state.automatic, _marked(events))
        if legacy.warnings:
            # 含有无法对应的标记或旧谱有歧义，不能把一次有损匹配当成永久结果。
            state.warnings.extend(legacy.warnings)
            state.editable = False
            return state
        if state.marker_hash != marker_hash(state.path.read_text(encoding="utf-8-sig")):
            raise ValueError("迁移期间旧扫键文件已变化，请重新加载")
        content = state.edits.serialize(difficulty)
        try:
            state.created = _publish_new_sweep_file(path, content.encode("utf-8"))
        except OSError as exc:
            state.warnings.append(f"旧扫键标记已读取，暂时无法迁移到 sweep.json（{exc}）")
            return state
        state.path = path
        if state.created:
            state.marker_hash = marker_hash(content)
            return state
        # 并发编辑或迁移已先发布，下面读取先发布的版本。
    if path.is_file():
        try:
            content = path.read_text(encoding="utf-8-sig")
            state.edits = SweepEdits.from_dict(json.loads(content), difficulty)
            state.marker_hash = marker_hash(content)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"sweep.json 无法读取，请检查文件或其 .bak 备份（{exc}）") from exc
    marked = state.edits.marked(state.automatic)
    keys = set()
    for event in events:
        key = beat_key(event["beat"])
        keys.add(key)
        event["is_sweep_start"] = key in marked
    missing = (state.edits.added | state.edits.removed) - keys
    if missing:
        state.warnings.append(f"有 {len(missing)} 处扫键修正找不到对应音符，已原样保留")
    return state
