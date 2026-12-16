"""根据指定时间或节奏复杂度选择封面展示的连续五拍。"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from itertools import pairwise
from math import isfinite, log2

from .meter import EPSILON, TimeSignature


WINDOW_BEATS = 5.0


def nearest_event_index(events: Sequence[tuple[float, float, bool]], seconds: float) -> int:
    """按谱面秒数吸附到最近的落键。等距时选前一个，空谱返回 -1。"""
    if not isfinite(seconds):
        raise ValueError("无效的谱面时间")
    if not events:
        return -1
    right = bisect_left(events, seconds, key=lambda event: event[0])
    if right == 0:
        return 0
    if right == len(events) or seconds <= (events[right - 1][0] + events[right][0]) / 2:
        return right - 1
    return right


@dataclass(frozen=True)
class RhythmWindow:
    """首尾均为窗口内实际落键的谱面时间。分数只用于同一张谱内排序。"""

    start_seconds: float
    end_seconds: float
    start_beat: float
    end_beat: float
    hits: int
    score: float


@lru_cache(maxsize=512)
def _duration(gap: float) -> tuple[float, int]:
    # 部分谱面用不等长的小格近似连音，比如 0.396 和 0.406 拍都可表示 2/5 拍。
    # 只在误差小于 1/128 拍时优先采用简单分数。分母去掉 2 的因子后为连音数。
    value = Fraction(gap).limit_denominator(10)
    if abs(float(value) - gap) > 1 / 128:
        value = Fraction(gap).limit_denominator(48)
    grid = value.denominator
    while grid % 2 == 0:
        grid //= 2
    return float(value), grid


def _pulse(label: str) -> float:
    signature = TimeSignature.parse(label)
    # 6/8、9/8、12/8 等复拍子以附点四分音符为一大拍。
    compound = signature.denominator == 8 and signature.numerator >= 6 and signature.numerator % 3 == 0
    return (3 if compound else 1) * 4 / signature.denominator


def _syncopations(beats, meters):
    """弱位起音并跨过下一拍才再次落键。恰好落在拍上、长休止均不算切分。"""
    sections = [(start, _pulse(label)) for start, label in meters] or [(0., 1.)]
    section = 0
    for left, right in pairwise(beats):
        while section + 1 < len(sections) and sections[section + 1][0] <= left + EPSILON:
            section += 1
        start, pulse = sections[section]
        phase = (left - start) % pulse
        distance = pulse - phase
        if section + 1 < len(sections):
            distance = min(distance, sections[section + 1][0] - left)
        tolerance = 1 / 192
        offbeat = tolerance < phase < pulse - tolerance
        yield offbeat and distance + tolerance < right - left <= 1.5 * pulse + EPSILON


def _score(gaps, durations, syncopations) -> float:
    if not gaps:
        return 0.
    # 超过一拍半的休止不提供新时值，也不把相隔很远的两段串成一次节奏变化。
    counts = Counter(value for value, _ in durations if value <= 1.5)
    n = counts.total()
    if not n:
        return 0.
    entropy = sum(count / n * log2(n / count) for count in counts.values())
    pairs = Counter()
    preceding = Counter()
    grid_switches = 0
    for (a, grid_a), (b, grid_b) in pairwise(durations):
        if a <= 1.5 and b <= 1.5:
            pairs[a, b] += 1
            preceding[a] += 1
            grid_switches += grid_a != grid_b
    # 条件熵衡量已知当前时值后，下一步有多难预测。机械循环 ABAB 的条件熵为零。
    uncertainty = sum(count * log2(preceding[a] / count)
                      for (a, _), count in pairs.items()) / max(1, pairs.total())
    changes = sum(a != b for a, b in pairs)

    # 时值分布、变化组合和可预测性合计 60 分。密度单独封顶，避免高速连打靠数量胜出。
    score = (25 * min(1., entropy / 2.5)
             + 20 * min(1., changes / 8)
             + 15 * min(1., uncertainty / 1.5)
             + 14 * min(1., grid_switches / 4)
             + 14 * min(1., sum(syncopations) / 4)
             + 12 * min(1., n / 14))
    # 短促的一团密集音、两头留白的残段不应压过持续数拍的变化。
    coverage = sum(min(1., gap) for gap in gaps if gap <= 1.5 + EPSILON) / WINDOW_BEATS
    legibility = sum(min(1., gap * 6) for gap in gaps) / len(gaps)
    # 比三十二分音符更近的两个点在缩略图中几乎重合，尤其容易把错位双押误判成变奏。
    return score * min(1., n / 8) * coverage * legibility ** 2 * min(1., min(gaps) * 8)


def most_complex_window(events: Sequence[tuple[float, float, bool]],
                        meters: Sequence[tuple[float, str]] = ()) -> RhythmWindow | None:
    """遍历已合并同时押的有序落键点。以真实拍距计分，秒数和扫键标记不影响排名。"""
    beats = [beat for _, beat, _ in events]
    gaps = [b - a for a, b in pairwise(beats)]
    durations = [_duration(round(gap, 6)) for gap in gaps]
    syncopations = list(_syncopations(beats, meters))
    best = None
    best_key = None
    for i, beat in enumerate(beats):
        last = bisect_right(beats, beat + WINDOW_BEATS + EPSILON, lo=i) - 1
        score = _score(gaps[i:last], durations[i:last], syncopations[i:last])
        # 同分时优先保留更多节奏点和整拍起点，最后保留最早出现的一段。
        key = (round(score, 6), last - i, abs(beat - round(beat)) < EPSILON)
        if best_key is None or key > best_key:
            best_key = key
            best = RhythmWindow(events[i][0], events[last][0], beat, beats[last], last - i + 1, score)
    return best


def main(argv=None) -> int:
    """单独查看选中片段，不需要创建播放器或输出封面。"""
    import argparse
    from pathlib import Path

    from .meter import load_meter_map
    from .simai_parser import parse_maidata_content
    from .visualize import compute_rhythm_events

    parser = argparse.ArgumentParser(description="寻找当前难度中节奏最复杂的五拍")
    parser.add_argument("--song-dir", type=Path, required=True)
    parser.add_argument("--difficulty", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        song = parse_maidata_content((args.song_dir / "maidata.txt").read_text(encoding="utf-8-sig"))
        chart = song.charts.get(args.difficulty)
        if not chart or not chart.notes:
            parser.error("所选难度不存在或没有音符")
        events = [(e["time"], e["beat"], False) for e in compute_rhythm_events(chart)]
        meter = load_meter_map(args.song_dir, args.difficulty, events[-1][1])
        window = most_complex_window(events, [(s["start_beat"], s["signature"])
                                              for s in meter.signature_sections()])
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{song.title}  谱面 {window.start_seconds:.3f}–{window.end_seconds:.3f} 秒  "
          f"拍位 {window.start_beat:.3f}–{window.end_beat:.3f}  "
          f"{window.hits} 个节奏点  复杂度 {window.score:.2f}")
    if song.first_offset:
        print(f"成片 {window.start_seconds + song.first_offset:.3f}–"
              f"{window.end_seconds + song.first_offset:.3f} 秒")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
