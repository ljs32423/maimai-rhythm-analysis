"""维护以四分音符为单位的拍号时间轴，并读写人工拍号配置。

磁盘上的 sections 只保存拍号变化点；渲染需要时再展开为逐小节节点。
所有 start_beat/end_beat 都是谱面绝对拍位，既不是秒，也不是小节编号。
变化点本身是新小节起点，允许在前一拍号尚未走满一小节时重新对齐。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .difficulty import meter_file_path


# 用于拍位相等判断；避免浮点累计误差生成相邻的重复小节线。
EPSILON = 1e-6


@dataclass(frozen=True)
class TimeSignature:
    """不可变拍号；例如 6/8 表示一小节有六个八分音符，即 3 个四分拍。

    numerator/denominator 分别对应拍号上下数字；denominator 必须是 2 的幂
    （乐理上分母只取 2 的幂），全部换算与加法都在四分拍空间完成。
    """

    numerator: int     # 分子：一小节包含多少个分母分音符
    denominator: int   # 分母：几分音符为一拍的单位（2 的幂）

    def __post_init__(self) -> None:
        """构造时检查正数约束，并用位运算拒绝非 2 的幂的分母。"""
        if self.numerator <= 0 or self.denominator <= 0:
            raise ValueError("拍号的分子、分母必须为正整数")
        if self.denominator & (self.denominator - 1):
            raise ValueError("拍号分母必须是 2 的幂")

    @property
    def measure_beats(self) -> float:
        """一个小节占多少个四分音符拍。"""
        return self.numerator * 4.0 / self.denominator

    @property
    def label(self) -> str:
        """返回用于界面和 JSON 文件的标准 ``分子/分母`` 文本。"""
        return f"{self.numerator}/{self.denominator}"

    @classmethod
    def parse(cls, value: str | Sequence[int] | "TimeSignature") -> "TimeSignature":
        """统一接受拍号实例、``6/8`` 文本或两个整数；无效格式直接报错。"""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            left, separator, right = value.strip().partition("/")
            if not separator:
                raise ValueError(f"无效拍号: {value!r}")
            return cls(int(left), int(right))
        if len(value) != 2:
            raise ValueError(f"无效拍号: {value!r}")
        return cls(int(value[0]), int(value[1]))


@dataclass(frozen=True)
class MeterMeasure:
    """一个小节或变化区段的锚点，附带人工/模板来源和置信度元数据。

    end_beat 按自身拍号计算理论末拍，不会自动截断到后续变化点。
    """

    start_beat: float
    signature: TimeSignature
    confidence: float = 1.0
    source: str = "manual"

    @property
    def end_beat(self) -> float:
        """返回当前锚点往后一个完整小节的绝对拍位。"""
        return self.start_beat + self.signature.measure_beats


class MeterMap:
    """按拍位排序的拍号节点集合，负责查询、小节线和尾部留白计算。

    可接收逐小节节点，也可接收简洁变化点。需要区段内部所有小节线时，
    应在 from_dict 中传入 total_beats 进行展开；boundaries 本身只外推首尾。
    """

    def __init__(self, measures: Iterable[MeterMeasure] | None = None,
                 default: TimeSignature | str = "4/4") -> None:
        """排序并合并重合节点；空输入生成从第 0 拍开始的默认拍号。"""
        self.default = TimeSignature.parse(default)
        ordered = sorted(measures or [], key=lambda measure: measure.start_beat)
        self.measures = self._deduplicate(ordered)
        if not self.measures:
            # 空输入兜底：从第 0 拍起用默认拍号的"节点"。confidence=0.0 与
            # source="fallback" 标记它并非来自人工/模板，渲染端据此不把它
            # 当作用户配置，只作为外推小节线的起点。
            self.measures = [MeterMeasure(0.0, self.default, 0.0, "fallback")]

    @staticmethod
    def _deduplicate(measures: list[MeterMeasure]) -> list[MeterMeasure]:
        """合并已排序列表中的近同拍位节点，保留靠后的定义。"""
        result: list[MeterMeasure] = []
        for measure in measures:
            if result and abs(result[-1].start_beat - measure.start_beat) < EPSILON:
                result[-1] = measure
            else:
                result.append(measure)
        return result

    def measure_at(self, beat: float) -> MeterMeasure:
        """查询该拍位已生效的最近节点；首节点之前沿用首节点拍号。

        measures 已按 start_beat 升序，因此线性扫描即可：不断把 result
        更新为「起点不晚于查询拍位」的节点，遇到第一个更晚的节点即停止。
        EPSILON 用于容忍浮点误差导致的"刚好在边界"判定。
        """
        result = self.measures[0]
        for measure in self.measures:
            if measure.start_beat > beat + EPSILON:
                break
            result = measure
        return result

    def boundaries(self, start: float, end: float) -> list[float]:
        """返回闭区间内排序去重的小节线，单位为四分拍。

        允许反向传入起止拍位。已有节点之间不补线，首节点之前和末节点
        之后按相应拍号外推；九位小数去重用于稳定后续绘制与编号。
        """
        if end < start:
            start, end = end, start
        # 集合先收录窗口内的显式节点；round(…, 9) 把浮点尾差抹平后去重，
        # 使相邻节点不会因 1e-12 级误差生成两条几乎重合的小节线。
        values = {round(measure.start_beat, 9) for measure in self.measures
                  if start - EPSILON <= measure.start_beat <= end + EPSILON}
        # 首节点之前与末节点之后分别按各自拍号外推补线：这两段是"节点覆盖
        # 不到"的区域，必须靠自增/自减小节长度生成；中间没有节点的区段之间
        # 不补线（它们由调用方用逐小节节点表达）。
        first = self.measures[0]
        cursor = first.start_beat
        while cursor > start + EPSILON:
            cursor -= first.signature.measure_beats
            if cursor >= start - EPSILON:
                values.add(round(cursor, 9))
        last = self.measures[-1]
        cursor = last.start_beat
        while cursor < end - EPSILON:
            cursor += last.signature.measure_beats
            if cursor <= end + EPSILON:
                values.add(round(cursor, 9))
        return sorted(values)

    def is_boundary(self, beat: float, tolerance: float = 1e-4) -> bool:
        """判断拍位是否在小节线上；tolerance 也以四分拍计。"""
        return any(abs(boundary - beat) <= tolerance
                   for boundary in self.boundaries(beat - tolerance, beat + tolerance))

    def numbered_boundaries(self, end_beat: float, *,
                            include_end: bool = False) -> list[float]:
        """返回谱面实际占用的小节起点；默认不把结束线算作下一小节。"""
        normalized_end = max(0.0, end_beat)
        boundaries = self.boundaries(0.0, normalized_end)
        if (not include_end and normalized_end > EPSILON and boundaries
                and abs(boundaries[-1] - normalized_end) <= EPSILON):
            boundaries.pop()
        if boundaries and abs(boundaries[0]) <= EPSILON:
            boundaries[0] = 0.0
        elif not boundaries or boundaries[0] > EPSILON:
            boundaries.insert(0, 0.0)
        return boundaries

    def ceil_to_boundary(self, beat: float) -> float:
        """返回不早于 beat 的首个小节线，已在线上的位置保持不变。

        实现取巧：在 (0, beat+span] 上枚举全部小节线再线性找第一个 >= beat 的
        值。span 保证枚举范围一定越过后一个小节线——至少两倍末节点拍号
        长度并兜底 12 拍（3 个默认 4/4 小节），避免查询点恰在曲尾附近时
        枚举窗口不够用。
        """
        span = max(12.0, self.measures[-1].signature.measure_beats * 2)
        for boundary in self.boundaries(0.0, beat + span):
            if boundary >= beat - EPSILON:
                return boundary
        return beat

    def add_measures(self, beat: float, count: int) -> float:
        """先向上对齐小节线，再逐小节前进；负 count 按 0 处理。

        每一步重新查询拍号，因此跨越拍号变化时会采用新小节长度。
        """
        cursor = self.ceil_to_boundary(beat)
        for _ in range(max(0, count)):
            # 每步都重新查询拍号而非缓存：跨拍号变化点时自动换用新小节长。
            # cursor+EPSILON 保证游标正落在小节线上时选中"以该线为起点"的
            # 节点（measure_at 对恰在节点起点处的拍位可能因误差取到前一个）。
            cursor += self.measure_at(cursor + EPSILON).signature.measure_beats
        return cursor

    def signature_sections(self) -> list[dict]:
        """导出首拍号及拍号变化节点，并附带格式化后的来源与置信度。

        相邻同拍号节点会被省略（只保留"变化点"），因此此结果不是完整的
        小节边界列表；读回时由 from_dict(total_beats=…) 按段展开补全。
        数值先四舍六入到 JSON 可读精度，保证写盘文件稳定可 diff。
        """
        sections: list[dict] = []
        for measure in self.measures:
            if sections and sections[-1]["signature"] == measure.signature.label:
                continue
            sections.append({
                "start_beat": round(measure.start_beat, 6),
                "signature": measure.signature.label,
                "confidence": round(measure.confidence, 3),
                "source": measure.source,
            })
        return sections

    def to_dict(self, difficulty: int | None = None,
                warnings: Sequence[str] = ()) -> dict:
        """持久化时仅写变化节点；逐小节数据只存在于内存。"""
        result = {
            "version": 2,
            "default": self.default.label,
            "sections": self.signature_sections(),
        }
        if difficulty is not None:
            result["difficulty"] = difficulty
        if warnings:
            result["warnings"] = list(warnings)
        return result

    @classmethod
    def from_dict(cls, data: dict, total_beats: float | None = None) -> "MeterMap":
        """读取新旧 JSON 格式；给定总拍数时展开变化点供渲染使用。

        缺失字段采用默认拍号，非法拍号或数值仍抛出异常，便于定位人工
        配置错误。total_beats 只决定展开长度，不会丢弃更晚的显式节点。
        """
        default = TimeSignature.parse(data.get("default", "4/4"))
        # 新格式优先读 sections；旧版只有 measures 时仍可兼容。
        raw = data.get("sections") or data.get("measures") or []
        points = [
            MeterMeasure(
                float(item["start_beat"]),
                TimeSignature.parse(item.get(
                    "signature", item.get("time_signature", default.label),
                )),
                float(item.get("confidence", 1.0)),
                str(item.get("source", "manual")),
            )
            for item in raw
        ]
        if not points:
            points = [MeterMeasure(0.0, default, 1.0, "manual")]
        if total_beats is not None:
            points = _expand_sections(points, total_beats)
        return cls(points, default)


def _expand_sections(sections: Sequence[MeterMeasure],
                     total_beats: float) -> list[MeterMeasure]:
    """把简洁变化点展开供渲染；变化点本身始终作为新小节锚点。

    输入可能是多段变化点或逐小节节点混排（_deduplicate 后已升序去重）；
    对每个区段，先保留区段起始锚点，再自其后一个小节长开始按同拍号逐拍
    追加，直到下一个区段起点或 total_beats。EPSILON 保证不会在区段边界
    处多生成一个浮点误差小节。
    """
    result: list[MeterMeasure] = []
    ordered = sorted(sections, key=lambda section: section.start_beat)
    for index, section in enumerate(ordered):
        end = ordered[index + 1].start_beat if index + 1 < len(ordered) else total_beats
        # 人工变化点即使位于最后一个音符之后也必须保留，尾部留白需要
        # 继续显示该拍号。后续逐小节节点再按当前拍号展开。
        result.append(section)
        cursor = section.start_beat + section.signature.measure_beats
        while cursor < end - EPSILON:
            result.append(MeterMeasure(
                cursor, section.signature, section.confidence, section.source,
            ))
            cursor += section.signature.measure_beats
    return result or list(ordered)


def ensure_meter_file(song_dir: str | Path, difficulty: int,
                      total_beats: float | None = None) -> MeterMap:
    """读取指定难度的拍号文件；缺失时创建可供人工编辑的 4/4 模板。

    已有文件只读取，不覆盖。total_beats 用于展开已有配置；新模板本身
    只有第 0 拍的节点，之后的小节线由 MeterMap 按默认拍号外推。
    """
    song_root = Path(song_dir)
    output = meter_file_path(song_root, difficulty)
    if output.is_file():
        return MeterMap.from_dict(json.loads(output.read_text(encoding="utf-8")), total_beats)

    meter_map = MeterMap([
        MeterMeasure(0.0, TimeSignature(4, 4), 1.0, "template"),
    ], default="4/4")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(meter_map.to_dict(difficulty), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return meter_map


def load_meter_map(song_dir: str | Path, difficulty: int,
                   total_beats: float | None = None) -> MeterMap:
    """渲染端读取变化点并在内存展开；没有结果时保持 4/4。"""
    song_root = Path(song_dir)
    output = meter_file_path(song_root, difficulty)
    if output.is_file():
        return MeterMap.from_dict(json.loads(output.read_text(encoding="utf-8")), total_beats)
    return MeterMap(default="4/4")
