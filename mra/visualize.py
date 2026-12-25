#!/usr/bin/env python3
"""
把 maimai 谱面分析为节奏事件，并输出共享布局的 SVG、PNG 和绘图原语。

处理流程：原始音符 → 5 毫秒同时押分组 → 逐个读取实际拍距 → 扫键标记 →
像素原语 → 不同渲染后端。原语也供原生播放器导出复用，样式集中在这里。

当前长条图的横轴按四分音符拍位映射，缩放由 PX_PER_BEAT 统一决定；
同时押合并成一个节奏点，填色表示临近音符间隔的时值，白底文字表示到
下个事件的时值。附点画菱形，连音数写在中心，外环表示 Break、扫键首键
和保护判定。长按/滑条参与时间分析，但当前图中不单独绘制持续横条。
完整 SVG 可滚动，PNG 默认每 32 拍折行，分段 SVG 供前端按可见范围加载。
布局风格受 ArcaeaRhythmAnalysis (RydIShihara) 3.py 启发。

模块间关系：simai_parser 提供音符/谱面解析与时间-拍换算，difficulty、
meter、song_library 分别提供路径/难度、拍号映射与歌曲发现服务，
sweeps 负责扫键修正的迁移与回填，build_cache 做增量产物复用。
本模块产出 SVG/PNG 与“绘图原语”两类结果；原语同样可供 make_html 等
模块按 (kind, *args) 约定复用，因此样式与几何尽量集中在本模块定义。
"""

import argparse
import html
import math
import os
import sys
import time
import warnings
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from itertools import combinations, pairwise
from pathlib import Path
from typing import Any

# 统一忽略 matplotlib 等第三方库的告警，保证批处理 CLI 输出干净。
warnings.filterwarnings('ignore')
import matplotlib  # noqa: E402
matplotlib.use('Agg')
# 以下导入必须位于 matplotlib.use('Agg') 之后（否则会用到 GUI 后端），故标记 noqa
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.font_manager import FontProperties  # noqa: E402
from matplotlib.patches import Circle, PathPatch, Rectangle, Polygon  # noqa: E402
from matplotlib.textpath import TextPath  # noqa: E402
from matplotlib.transforms import Affine2D  # noqa: E402
from .simai_parser import (parse_maidata, NoteType, Chart, SongData,  # noqa: E402
                           beat_fraction, time_to_beat)
from .difficulty import (DIFFICULTY_NAMES, default_target_difficulties,  # noqa: E402
                         difficulty_file_stem, legacy_difficulty_path,
                         meter_file_path,
                         rhythm_png_path, rhythm_svg_path, strip_segment_base_path,
                         strip_svg_path)
from .meter import MeterMap, ensure_meter_file  # noqa: E402
from .label_layout import (LABEL_CHAR_WIDTH, MIN_LABEL_SIZE, ValueLabel,  # noqa: E402
                           label_primitives)
from .song_library import PROJECT_ROOT, find_song_dirs  # noqa: E402
from .sweep_marks import ensure_sweep_maidata  # noqa: E402
from .sweeps import apply_sweep_marks  # noqa: E402
from .build_cache import BuildCache, file_fingerprint, fingerprint_digest  # noqa: E402

# ============ 全局样式 ============
# 尝试加载中文字体
try:
    plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False
except Exception:
    pass

# SVG 用浏览器字体栈保证中文在各环境下的回退；matplotlib 后端不支持字体栈，
# 只固定取 SimHei（字形与锚点语义在 _draw_prim_mpl 中映射）。
SVG_TEXT_FONT_STACK = 'SimHei,Microsoft YaHei,Noto Sans CJK SC,DejaVu Sans'
MPL_TEXT_FONT_FAMILY = 'SimHei'

# --- Arcaea 时值配色表 (note_value → 颜色) ---
# 常用时值：4 分深蓝、8 分红、12 分橙、16 分蓝、24 分绿、32 分青、48 分浅绿、64 分天蓝。
NV_COLOR = {
    1: '#1f3aaa', 2: '#1f3aaa', 3: '#006800', 4: '#1f3aaa', 5: '#5F0438',
    6: '#006800', 7: '#492788', 8: '#d61818', 9: '#396E72', 10: '#8F2874',
    11: '#5F0438', 12: '#ff7700', 13: '#492788', 14: '#7C3ED3', 15: '#396E72',
    16: '#0080ff', 18: '#009D6F', 20: '#FD4294', 21: '#8F2874', 22: '#7C3ED3',
    24: '#33ff00', 28: '#ae70ff', 32: '#00ffff', 36: '#009D6F', 40: '#FD4294',
    48: '#bbff77', 56: '#ae70ff', 64: '#7dbaff', 72: '#33ff00', 96: '#bbff77',
    192: '#bbff77',
}
# 配色表未收录的时值（非整数或极端时值）统一回退为中性灰。
NV_COLOR_DEFAULT = '#777777'


def nv_color(nv) -> str:
    """复杂分数保留灰色，避免截断分数后误用整数时值的配色。"""
    return NV_COLOR.get(nv, NV_COLOR_DEFAULT)


def tuplet_judge(nv) -> int:
    """整数时值去除所有 2 的因子，得到圆点内的连音数。"""
    if not isinstance(nv, int) or nv <= 0:
        return 1
    while nv % 2 == 0:
        nv //= 2
    return nv


# ============ 节奏事件 ============
# 扫键判定参数：最短 3 个音符；SWEEP_INTERVAL_TOLERANCE 用于把“同拍
# （间隔为 0）”与真正的紧密一步区分开，避免把双押当扫键步进。
SWEEP_MIN_NOTES = 3
SWEEP_MAX_INTERVAL_BEATS = 4 / 16  # 16分音符，或更密
SWEEP_TWO_HAND_MAX_INTERVAL_BEATS = 4 / 16
SWEEP_INTERVAL_TOLERANCE = 1e-6


@lru_cache(maxsize=1024)
def _fraction_to_nv_label(frac: Fraction):
    """把四分拍间隔换成 (时值, 标签)，例如 1/2 拍对应八分音符 8。

    先尝试 4/frac 的普通时值，再尝试 6/frac 的附点时值；仍无法得到
    整数时保留 Fraction 和分数字符串，避免强行归类复杂节奏。
    """
    if frac <= 0:
        return None, '-'
    four = Fraction(4) / frac
    six = Fraction(6) / frac
    if four.denominator == 1:
        return int(four), str(int(four))
    if six.denominator == 1 and frac < 4:
        return int(six), str(int(six)) + '.'
    return four, f"{four.numerator}/{four.denominator}"


def _event_outer_buttons(event) -> frozenset[int]:
    """返回事件内实际按下的外圈按钮集合，排除独立记录的 SLIDE 路径对象。"""
    return frozenset(
        note.button
        for note in event.get('notes', [])
        if note.note_type != NoteType.SLIDE and 1 <= note.button <= 8
    )


def _event_single_outer_button(event) -> int | None:
    """仅含一个不同外圈按钮时返回编号；多按钮或纯触摸事件返回 None。"""
    buttons = _event_outer_buttons(event)
    return next(iter(buttons)) if len(buttons) == 1 else None


def _is_dense_sweep_gap(events, left: int, right: int) -> bool:
    """判断两个事件是否有正间隔且不大于扫键密度上限，单位为四分拍。"""
    gap = events[right]['beat'] - events[left]['beat']
    return (SWEEP_INTERVAL_TOLERANCE < gap <=
            SWEEP_MAX_INTERVAL_BEATS + SWEEP_INTERVAL_TOLERANCE)


def _is_dense_two_hand_sweep_gap(events, left: int, right: int) -> bool:
    """按双手扫键的独立密度阈值检查事件间隔，避免误把同时事件当作一步。"""
    gap = events[right]['beat'] - events[left]['beat']
    return (SWEEP_INTERVAL_TOLERANCE < gap <=
            SWEEP_TWO_HAND_MAX_INTERVAL_BEATS + SWEEP_INTERVAL_TOLERANCE)


def _outer_button_direction(current: int, following: int) -> int:
    """返回环形相邻按钮的方向：编号递增为 +1，递减为 -1，不相邻为 0。"""
    delta = (following - current) % 8
    if delta == 1:
        return 1
    if delta == 7:
        return -1
    return 0


def _sweep_step(events, left: int, right: int) -> int:
    """检查两个单按钮事件能否构成紧密的一步扫键，返回方向或 0。"""
    if not _is_dense_sweep_gap(events, left, right):
        return 0
    current = _event_single_outer_button(events[left])
    following = _event_single_outer_button(events[right])
    if current is None or following is None:
        return 0
    return _outer_button_direction(current, following)


def _sweep_start_direction(events, index: int) -> int:
    """用连续三事件确认扫键方向；首事件可有一或两个按钮，后两项须单按钮。

    先由后两键确定方向，再反推首键应在的位置，允许扫键头同拍附带一键。
    """
    if index + 2 >= len(events) or not _is_dense_sweep_gap(events, index, index + 1):
        return 0

    head_buttons = _event_outer_buttons(events[index])
    if not 1 <= len(head_buttons) <= 2:
        return 0

    direction = _sweep_step(events, index + 1, index + 2)
    if direction == 0:
        return 0
    second = _event_single_outer_button(events[index + 1])
    expected_head = ((second - direction - 1) % 8) + 1
    return direction if expected_head in head_buttons else 0


def _advance_outer_button(button: int, direction: int) -> int:
    """在 1 到 8 的环形按钮编号上按方向前进一步，自动处理 8/1 交界。"""
    return ((button + direction - 1) % 8) + 1


def _ends_trill(events, end: int) -> bool:
    """末四键是密集的 A,B,A,B 时，不能借最后一对凑出一段三扫。"""
    if end < 3 or not all(_is_dense_sweep_gap(events, i, i + 1)
                          for i in range(end - 3, end)):
        return False
    a, b, c, d = map(_event_single_outer_button, events[end - 3:end + 1])
    if a is None or b is None or a != c or b != d:
        return False
    # 3,4,5,4,5,6 中第一对 4,5 属于前一个三扫，保留第二个 4 的起点。
    direction = _outer_button_direction(a, b)
    return direction != 0 and (end < 4 or _sweep_start_direction(events, end - 4) != direction)


def _two_hand_sweep_end(events, index: int) -> int | None:
    """追踪双手扫键并返回最后一个事件下标；不足最短长度时返回 None。

    状态保存两只手的当前位置和固定方向，枚举起始双押的两种手部配对。
    支持平行、相向、背向扫动，以及共用一个起点/终点；中途必须持续满足
    紧密间隔和预测键位，合流到单键时结束当前双手序列。
    """
    if index + 2 >= len(events):
        return None
    if not _is_dense_two_hand_sweep_gap(events, index, index + 1):
        return None

    head = tuple(sorted(_event_outer_buttons(events[index])))
    following = tuple(sorted(_event_outer_buttons(events[index + 1])))
    if len(following) != 2 or not 1 <= len(head) <= 3:
        return None

    states: list[tuple[tuple[int, int], tuple[int, int]]] = []
    if len(head) == 1:
        # 同一首键可向两侧分叉，但下一组必须恰好是其两个相邻按钮。
        directions = tuple(
            _outer_button_direction(head[0], next_button)
            for next_button in following
        )
        if set(directions) == {-1, 1} and not _ends_trill(events, index):
            states.append((following, directions))
    else:
        # 三押中可有两键开始移动；枚举这两键，把第三键视为同拍附加音符。
        for moving_head in combinations(head, 2):
            for assigned_following in (following, (following[1], following[0])):
                directions = tuple(
                    _outer_button_direction(current, next_button)
                    for current, next_button
                    in zip(moving_head, assigned_following)
                )
                if all(directions):
                    states.append((assigned_following, directions))
    if not states:
        return None

    end = index + 1
    while end + 1 < len(events):
        if not _is_dense_two_hand_sweep_gap(events, end, end + 1):
            break
        next_buttons = _event_outer_buttons(events[end + 1])
        if len(next_buttons) not in (1, 2):
            break
        next_states = []
        converged = False
        for positions, directions in states:
            expected = tuple(
                _advance_outer_button(button, direction)
                for button, direction in zip(positions, directions)
            )
            expected_buttons = set(expected)
            if (len(next_buttons) == 2
                    and len(expected_buttons) == 2
                    and expected_buttons == next_buttons):
                next_states.append((expected, directions))
            elif (len(next_buttons) == 1
                  and len(expected_buttons) == 1
                  and expected_buttons == next_buttons):
                converged = True
        if converged:
            end += 1
            break
        if not next_states:
            break
        states = next_states
        end += 1

    return end if end - index + 1 >= SWEEP_MIN_NOTES else None


def _is_axis_interaction(events, start: int, end: int) -> bool:
    """识别嵌在轴键交互中的三键阶梯，避免把轴键节奏误报为扫键。

    例如 6,5,6,7,6 中重复的 6 是轴；中间 5,6,7 虽连续相邻，前后关系
    仍表明它属于轴键交互。仅对恰好最短长度且前后都有密集事件的段检查。
    """
    if end - start + 1 != SWEEP_MIN_NOTES:
        return False
    if start == 0 or end + 1 >= len(events):
        return False
    if not all(
        _is_dense_sweep_gap(events, left, left + 1)
        for left in range(start - 1, end + 1)
    ):
        return False

    previous = _event_single_outer_button(events[start - 1])
    middle = _event_single_outer_button(events[start + 1])
    if previous is None or previous != middle:
        return False
    # 单键交互可以双押收尾，例如 6,5,6,7,6/8 或 3,4,3,2,4/7。
    following = _event_outer_buttons(events[end + 1])
    if len(following) == 1:
        return middle in following
    head = _event_single_outer_button(events[start])
    return len(following) == 2 and head is not None and (head in following or middle in following)


def _single_hand_path_continues(events, start: int, target: int,
                                direction: int) -> bool:
    """判断单手扫键是否持续到后面的多押，用于去掉中段误识别的扫键头。

    同拍可附带另一手按键，两步之间也容许一枚孤立附加键，但移动手必须
    在密度阈值内到达下一个相邻按钮；真正开始双手扫键的位置不会被抑制。
    """
    if target <= start:
        return False
    if _two_hand_sweep_end(events, target) is not None:
        return False

    second = _event_single_outer_button(events[start + 1])
    if second is None:
        return False
    moving_button = _advance_outer_button(second, -direction)
    if moving_button not in _event_outer_buttons(events[start]):
        return False

    last_moving_index = start
    incidental_count = 0
    for index in range(start + 1, target + 1):
        buttons = _event_outer_buttons(events[index])
        if not 1 <= len(buttons) <= 2:
            return False
        expected = _advance_outer_button(moving_button, direction)
        moving_gap = (
            events[index]['beat'] - events[last_moving_index]['beat']
        )
        if expected in buttons:
            if not (
                SWEEP_INTERVAL_TOLERANCE < moving_gap
                <= SWEEP_MAX_INTERVAL_BEATS + SWEEP_INTERVAL_TOLERANCE
            ):
                return False
            moving_button = expected
            last_moving_index = index
            incidental_count = 0
            continue

        # 两步之间允许另一手插入一次孤立单键；连续插入、到目标仍未移动，
        # 或导致移动间隔过长时，都说明原来的连续单手路径已中断。
        incidental_count += 1
        if (index == target or len(buttons) != 1 or incidental_count > 1
                or moving_gap >=
                SWEEP_MAX_INTERVAL_BEATS + SWEEP_INTERVAL_TOLERANCE):
            return False
    return True


def _suppress_mid_sweep_chord_heads(events) -> None:
    """原地移除同方向连续扫动中的重复首键标记，保留真正开始的位置。"""
    active_start = None
    active_direction = 0
    for index, event in enumerate(events):
        if not event.get('is_sweep_start'):
            continue
        direction = _sweep_start_direction(events, index)
        if direction == 0:
            continue
        if (active_start is not None
                and direction == active_direction
                and _single_hand_path_continues(
                    events, active_start, index, direction,
                )):
            event['is_sweep_start'] = False
            continue
        active_start = index
        active_direction = direction


def _mark_two_hand_sweep_starts(events) -> None:
    """原地标注双手序列首事件；已识别序列的尾键仍可作为下一段起点。"""
    index = 0
    while index + SWEEP_MIN_NOTES - 1 < len(events):
        end = _two_hand_sweep_end(events, index)
        if end is None:
            index += 1
            continue
        events[index]['is_sweep_start'] = True
        index = end


def _is_dense_triple(events, start: int) -> bool:
    """交接时每只手各走两步等拍距的相邻键，两手可以使用不同细分。"""
    if not (_is_dense_two_hand_sweep_gap(events, start, start + 1)
            and _is_dense_two_hand_sweep_gap(events, start + 1, start + 2)):
        return False
    first = events[start + 1]['beat'] - events[start]['beat']
    second = events[start + 2]['beat'] - events[start + 1]['beat']
    return abs(first - second) <= SWEEP_INTERVAL_TOLERANCE


def _mark_staggered_sweep_starts(events) -> None:
    """识别 1,2,3/7,6,2/5 这类双手交接的三扫，分别标记 1 和 3/7。

    交接双押的一键收扫、另一键起扫。两侧都须走完三键，不能只凭交互
    末尾的两个单键和双押中的一个键补标。相邻双押可能是同一手连扫。
    """
    for joint in range(2, len(events) - 2):
        if len(events[joint]['notes']) < 2:
            continue
        chord = _event_outer_buttons(events[joint])
        if len(chord) != 2 or _outer_button_direction(*chord):
            continue
        start = joint - 2
        if not (_is_dense_triple(events, start) and _is_dense_triple(events, joint)):
            continue
        left = _event_single_outer_button(events[joint - 1])
        right = _event_single_outer_button(events[joint + 1])
        if left is None or right is None or left == right or _ends_trill(events, joint - 1):
            continue
        heads = _event_outer_buttons(events[start])
        tails = _event_outer_buttons(events[joint + 2])
        if not (1 <= len(heads) <= 2 and 1 <= len(tails) <= 2):
            continue

        a, b = chord
        for finish, begin in ((a, b), (b, a)):
            incoming = _outer_button_direction(left, finish)
            outgoing = _outer_button_direction(begin, right)
            if not incoming or not outgoing:
                continue
            head = _advance_outer_button(left, -incoming)
            if head not in heads or _advance_outer_button(right, outgoing) not in tails:
                continue
            # 接在长扫末尾时只补另一只手的起点，交互末键则允许另起三扫。
            continuing = (start > 0 and _sweep_start_direction(events, start - 1) == incoming
                          and not _ends_trill(events, start))
            if not continuing:
                events[start]['is_sweep_start'] = True
            events[joint]['is_sweep_start'] = True
            break


def _mark_sweep_starts(events) -> None:
    """原地重建单手、双手同步和交接扫键起点，之后由 sweeps 叠加人工修正。"""
    for event in events:
        event['is_sweep_start'] = False

    index = 0
    while index + SWEEP_MIN_NOTES - 1 < len(events):
        direction = _sweep_start_direction(events, index)
        if direction == 0 or _ends_trill(events, index + 1):
            # 交互之后仍可能接真正的扫键，从最后一键重新确认方向和长度。
            index += 1
            continue

        end = index + SWEEP_MIN_NOTES - 1
        while end + 1 < len(events) and _sweep_step(events, end, end + 1) == direction:
            end += 1

        if (end - index + 1 >= SWEEP_MIN_NOTES
                and not _is_axis_interaction(events, index, end)):
            events[index]['is_sweep_start'] = True

        # 尾键也可能是反方向扫键的转折首键，因此继续从尾键而不是下一键扫描。
        index = end
    _suppress_mid_sweep_chord_heads(events)
    _mark_two_hand_sweep_starts(events)
    _mark_staggered_sweep_starts(events)


def compute_rhythm_events(chart: Chart):
    """
    将 Chart 的原始音符列表转换为节奏事件列表。
    每个事件 = (时间, 音符组)，5ms 内的音符视为同时押合并在同一组。
    每组标注:
      nv_label  = "到下一个事件的节拍间隔" 的文本表示 (标注用)
      nv        = "到最近事件(前/后)的节拍间隔" 的 note_value (配色用)

    返回按时间排序的字典列表：time 为秒，beat 为真实四分拍位，notes
    保留原 Note 引用。display_beat 与 beat 相同，折行谱与滚动条共用原谱拍位。
    style_label 控制附点外形，is_sweep_start 是可由人工覆盖的自动扫键标记。
    5 毫秒分组始终相对组内首音，不逐项传递。
    """
    notes = chart.notes
    if not notes:
        return []
    tl = chart.bpm_timeline
    # 按时间排序，5ms 内的 → 同一组(同时押)
    sn = sorted(notes, key=lambda n: n.time_sec)
    events = []  # [(time_sec, [Note, ...]), ...]
    cur_t, cur_g = sn[0].time_sec, [sn[0]]
    for n in sn[1:]:
        if n.time_sec - cur_t <= 0.005:
            cur_g.append(n)
        else:
            events.append((cur_t, cur_g))
            cur_t, cur_g = n.time_sec, [n]
    events.append((cur_t, cur_g))

    # 转换所有事件时间为拍数
    result = []
    beats = [time_to_beat(t, tl) for t, _ in events]
    # 每段独立换算。末尾没有后继间隔，单独一个事件也要保留外环。
    gaps = [beat_fraction(b - a) for a, b in pairwise(beats)]
    values = [_fraction_to_nv_label(gap) for gap in gaps]
    for idx, (t, grp) in enumerate(events):
        b = beats[idx]
        nv_label = values[idx][1] if idx < len(values) else '-'
        # 填色与形状取相邻的较短间隔，白底标注始终看下一击。
        if not gaps:
            nv_for_style, style_label = None, '-'
        elif idx and (idx == len(gaps) or gaps[idx - 1] <= gaps[idx]):
            nv_for_style, style_label = values[idx - 1]
        else:
            nv_for_style, style_label = values[idx]
        result.append({'time': t, 'beat': b, 'display_beat': b, 'notes': grp,
                       'nv': nv_for_style, 'nv_label': nv_label,
                       'style_label': style_label})
    _mark_sweep_starts(result)
    return result


def ensure_sweep_maidata_for_song(song_dir: str | Path,
                                  song: SongData,
                                  difficulty: int) -> tuple[Path, bool]:
    """兼容旧工具显式生成 /S 谱，常规分析与编辑只使用 sweeps。"""
    chart = song.charts.get(difficulty)
    if chart is None:
        raise ValueError(f'歌曲中没有难度 {difficulty}')
    events = compute_rhythm_events(chart)
    sweep_times = [
        float(event['time'])
        for event in events
        if event.get('is_sweep_start')
    ]
    return ensure_sweep_maidata(song_dir, difficulty, sweep_times)


# ============ 几何常量 ============
# 以下常量定义节奏长条图的布局尺寸（像素单位）。
# 采用"每拍固定像素"映射，变速不变距。
PX_PER_BEAT = 108         # 每拍像素宽度 (16分间距=27px，与节奏点外径相切)
PAD_X = 320               # 左侧额外预留空带，避免前端初始对齐时露出容器黑底
SEGMENT_BEATS = 8         # 控制 GPU 纹理宽度；在高 DPI 屏上也避免超大纹理分块卡顿
# 分段两侧内容出血宽度。边界落在小数物理像素时 Chromium 可能仍会
# 暴露单侧纹理的透明边，因此相邻两段都跨过逻辑边界绘制相同内容。
STRIP_SEGMENT_BLEED_PX = 4
# 分段 SVG 格式标记：前端据此识别旧格式分段并自动重建。
STRIP_SEGMENT_MARKER = "<!-- mra-strip-seg:v10 -->"
VISUAL_BUILD_REVISION = 9
NOTE_R = 11.5             # 节奏点填充半径；外环与填充之间保留 1px 黑色间隔
NOTE_RING_GAP = 1.0       # 节奏点填充与外环之间的黑色间隔
NOTE_RING_W = 1.0         # 节奏点外环宽度（不影响终点空心圆）
NOTE_RING_R = NOTE_R + NOTE_RING_GAP + NOTE_RING_W / 2
# 含外环描边的完整外缘直径；make_html 等按外缘尺寸做标记/裁切时会用到。
NOTE_OUTER_DIAMETER = 2 * (NOTE_RING_R + NOTE_RING_W / 2)
NOTE_RING_DASH = '3 2'    # 保护套 TAP / TOUCH 的虚线外环
BREAK_RING_COLOR = '#ff5a36'
SWEEP_RING_COLOR = '#ff2bd6'  # 扫键首键：高亮品红，与时值填色和 Break 橙红区分
NOTE_AREA_H = 46          # 黑色音符区加高，让小节线在节奏点后仍有可见长度
LABEL_AREA_H = 14         # 标注区高度 (白色底色, 显示时值文本)
ROW_GAP = 12              # 行间距
LABEL_GAP = 0             # 音符区与标注区之间的紧凑间隔
ROW_H = NOTE_AREA_H + LABEL_AREA_H + ROW_GAP  # 单行总高度
NOTE_CY = NOTE_AREA_H / 2                     # 音符区中心 Y
LABEL_CY = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H / 2  # 标注区中心 Y
ROW_BEATS_DEFAULT = 32    # 默认每行拍数 (8小节=32拍，便于折叠查看)
BEATS_PER_MEASURE = 4     # 兼容常量；实际小节长度由 MeterMap 决定
LONG_IMAGE_EXTRA_MEASURES = 12  # 长条图额外留白的小节数
# 小节/拍号与 BPM 变化标签的排版参数：字号较小且贴音符区顶部绘制。
METER_CHANGE_LABEL_Y = 7
BPM_CHANGE_LABEL_Y = 8
CHANGE_LABEL_FONT_SIZE = 5.2
CHANGE_LABEL_GAP = 4.0

# 音符合并优先级 (多押时取最重要的作为代表)
TYPE_PRIORITY = {
    NoteType.FIREWORK: 7, NoteType.BREAK: 6, NoteType.EX: 5,
    NoteType.SLIDE: 4, NoteType.HOLD: 3, NoteType.TAP: 2,
    NoteType.TOUCH_HOLD: 1, NoteType.TOUCH: 0,
}


def row_width_px(row_beats: int) -> int:
    """返回一行的逻辑像素宽度，包含左右两侧各 PAD_X 的留白。"""
    return PAD_X * 2 + row_beats * PX_PER_BEAT


def beat_to_x_in_row(beat_in_row: float) -> float:
    """将行内四分拍位映射到像素 x 坐标；负拍位可用于绘制左侧预留网格。"""
    return PAD_X + beat_in_row * PX_PER_BEAT


def _change_label_width(text: str) -> float:
    """保守估算短拍号/BPM 粗体标签宽度，用于错开同拍出现的文字。"""
    return len(text) * CHANGE_LABEL_FONT_SIZE * 0.7


def star_path(cx, cy, r):
    """生成五角星十个交替内外顶点，中心与半径均使用逻辑像素。"""
    pts = []
    for k in range(10):
        ang = -math.pi / 2 + k * math.pi / 5
        rr = r if k % 2 == 0 else r * 0.45
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    return pts


def diamond_path(cx, cy, r):
    """返回菱形四个顶点，供 SVG 和 matplotlib 使用相同几何形状。"""
    return [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]


def _note_has_protected_judgement(note):
    """判断该输入是否按 EX 或 TOUCH 保护判定样式显示虚线外环。"""
    return (
        note.is_ex
        or note.note_type in (NoteType.EX, NoteType.TOUCH, NoteType.TOUCH_HOLD)
    )


def _note_requires_press(note):
    """判断音符是否参与同时输入样式；滑条路径不额外计作一个按键输入。"""
    return note.note_type != NoteType.SLIDE


def event_ring_color(has_break: bool, is_sweep_start: bool) -> str:
    """增量编辑和完整绘图共用外环颜色优先级。"""
    if has_break:
        return BREAK_RING_COLOR
    return SWEEP_RING_COLOR if is_sweep_start else '#ffffff'


def _event_ring_style(notes, is_sweep_start=False):
    """返回 (外环颜色, 虚线样式)，颜色优先级为 Break、扫键首键、普通。

    同时押中的实际输入全部具有保护判定时才画虚线；空输入集合不适用。
    """
    pressable_notes = [note for note in notes if _note_requires_press(note)]
    # 星头按自身的绝赞标记染色，滑条路径上的绝赞标记不影响起点。
    has_break = any(note.is_break for note in pressable_notes)
    all_protected = bool(pressable_notes) and all(
        _note_has_protected_judgement(note) for note in pressable_notes
    )
    color = event_ring_color(has_break, is_sweep_start)
    dash = NOTE_RING_DASH if all_protected else ''
    return color, dash


def _meter_weak_groups(measure) -> tuple[int, ...] | None:
    """仅为分母 4 的拍号提供逐拍短线分组，其他拍号返回 None。"""
    signature = measure.signature
    if signature.denominator == 4:
        return (1,) * signature.numerator
    return None


def _meter_grid_positions(meter_map: MeterMap, start: float,
                          end: float) -> tuple[list[float], list[float], list[float]]:
    """返回区间内的小节线、拍内短线和细分参考点，坐标均为绝对四分拍。

    扫描区间向两侧扩展一小节，确保边缘也有完整锚点。相同位置优先画
    小节线；分母拍位会排除细分圆点，而 /4 的拍位另画为短线。
    """
    if end < start:
        start, end = end, start
    max_measure_beats = max(
        measure.signature.measure_beats for measure in meter_map.measures
    )
    scan_start = start - max_measure_beats - 1e-6
    scan_end = end + max_measure_beats + 1e-6
    all_boundaries = meter_map.boundaries(scan_start, scan_end)
    boundary_keys = {
        round(value, 6) for value in all_boundaries
        if start - 1e-6 <= value <= end + 1e-6
    }
    denominator_positions: set[float] = set()
    beat_positions: set[float] = set()
    subdivision_positions: set[float] = set()

    for left, right in zip(all_boundaries, all_boundaries[1:]):
        if right < start - 1e-6 or left > end + 1e-6:
            continue
        measure = meter_map.measure_at(left + 1e-6)
        signature = measure.signature
        denominator_beat = 4.0 / signature.denominator
        for step in range(1, signature.numerator):
            value = left + step * denominator_beat
            key = round(value, 6)
            if (start - 1e-6 <= value <= end + 1e-6 and
                    key not in boundary_keys):
                denominator_positions.add(key)

        groups = _meter_weak_groups(measure)
        if groups is not None:
            units = 0
            for group in groups[:-1]:
                units += group
                value = left + units * denominator_beat
                key = round(value, 6)
                if (start - 1e-6 <= value <= end + 1e-6 and
                        key not in boundary_keys):
                    beat_positions.add(key)

        # 细分点保持十六分音符的参考密度，并从每个实际小节重新起算；
        # 更细拍号沿用其分母单位，分母拍位本身优先于圆点。
        subdivision = min(0.25, denominator_beat)
        step = 1
        while left + step * subdivision < right - 1e-6:
            value = left + step * subdivision
            key = round(value, 6)
            if (start - 1e-6 <= value <= end + 1e-6 and
                    key not in boundary_keys and
                    key not in denominator_positions):
                subdivision_positions.add(key)
            step += 1

    return (
        sorted(boundary_keys),
        sorted(beat_positions),
        sorted(subdivision_positions),
    )


# ============ 原语构造 (SVG 与 matplotlib 共用) ============
# 原语统一使用 (kind, *args) 元组，坐标均为逻辑像素，原点在左上角。
# 列表顺序也是覆盖顺序：背景 → 网格/变速标签 → 节奏点与时值文字。
# SVG、matplotlib 和原生播放器导出都按同一参数约定读取这些元组。
# 白底时值沿用 text 的前九项，追加最大字宽。

def build_primitives(events, row_beats, total_beats, bpm, chart, meter_map=None, *,
                     timed=False):
    """生成 (原语列表, 行数)，每行 row_beats 个四分拍，按 total_beats 折叠。

    events 为已分析的节奏事件，chart 提供真实 BPM 时间线，meter_map
    提供小节锚点。滚动条按实际拍位定位。折行谱默认使用相同拍位，仅在调用方
    手动指定 display_beat 时使用该坐标。
    同时押合并为一个点；边界事件可在相邻两行各画一次，左右留白防止裁切。
    调用方应传入正的 row_beats，并确保总拍数覆盖所需内容及尾部留白。
    """
    n_rows = max(1, int(math.ceil(total_beats / row_beats)))
    prims = []
    meter_map = meter_map or MeterMap(default="4/4")
    W_row = row_width_px(row_beats)
    right_edge = PAD_X + row_beats * PX_PER_BEAT  # 网格右边界
    # 先按整谱估算单行字号，再根据每个折行内实际出现的键判断是否需要错排。
    positions = [ev['beat'] if timed else ev.get('display_beat', ev['beat']) for ev in events]
    label_sizes = _fit_label_font_sizes(events, positions)
    labels_by_row = [[] for _ in range(n_rows)]
    # 汇总拍号变化点：保留开头与“与上一小节拍号不同”的起始拍，供逐行标注。
    meter_change_labels = [
        (measure.start_beat, measure.signature.label)
        for index, measure in enumerate(meter_map.measures)
        if index == 0 or meter_map.measures[index - 1].signature != measure.signature
    ]
    meter_changes_by_beat = {
        round(start_beat, 6): signature
        for start_beat, signature in meter_change_labels
    }

    for row in range(n_rows):
        y0 = row * ROW_H
        b0 = row * row_beats
        # 黑/白底 (整行宽, 含留白). 标注区从 NOTE_AREA_H + LABEL_GAP 起
        prims.append(('rect', 0, y0, W_row, NOTE_AREA_H, '#0a0a14', 1.0))
        # 间隔区 (与音符区同色, 避免音符与标注挤在一起)
        prims.append(('rect', 0, y0 + NOTE_AREA_H, W_row, LABEL_GAP, '#0a0a14', 1.0))
        prims.append(('rect', 0, y0 + NOTE_AREA_H + LABEL_GAP, W_row, LABEL_AREA_H, '#ffffff', 1.0))
        # 左侧预留区也补齐网格，让前端初始状态显示完整“无键带”而不是空黑底。
        left_grid_beats = int(math.ceil(PAD_X / PX_PER_BEAT))
        grid_start = b0 - left_grid_beats
        grid_end = min(total_beats, b0 + row_beats)
        boundaries, meter_beats, subdivisions = _meter_grid_positions(
            meter_map, grid_start, grid_end,
        )
        for absolute_beat in boundaries:
            beat_in_row = absolute_beat - b0
            x = beat_to_x_in_row(beat_in_row)
            if not 0 <= x <= right_edge + 1e-6:
                continue
            prims.append(('line', x, y0 + 1, x, y0 + NOTE_AREA_H - 1,
                          '#ffffff', 2.0))

        # 拍内短线只表示实际节拍分组，不再机械标出每个分母单位。
        for absolute_beat in meter_beats:
            x = beat_to_x_in_row(absolute_beat - b0)
            if 0 <= x <= right_edge + 1e-6:
                prims.append(('line', x, y0 + 3, x, y0 + 15, '#ffffff', 0.85))
                prims.append(('line', x, y0 + NOTE_AREA_H - 15,
                              x, y0 + NOTE_AREA_H - 3, '#ffffff', 0.85))

        for absolute_beat in subdivisions:
            x = beat_to_x_in_row(absolute_beat - b0)
            if 0 <= x < right_edge:
                prims.append(('dot', x, y0 + NOTE_CY, 0.8, '#666666'))

        # 只在开头和拍号变化处标注，避免每小节重复文字。
        for start_beat, signature in meter_change_labels:
            if not grid_start - 1e-6 <= start_beat <= grid_end + 1e-6:
                continue
            x = beat_to_x_in_row(start_beat - b0)
            if 0 <= x <= right_edge:
                prims.append((
                    'text', x + 3, y0 + METER_CHANGE_LABEL_Y, signature,
                    '#8bd5ff', CHANGE_LABEL_FONT_SIZE,
                    'bold', 'normal', 'start',
                ))
        # 行分隔线
        if row < n_rows - 1:
            prims.append(('line', 0, y0 + ROW_H - ROW_GAP / 2,
                          W_row, y0 + ROW_H - ROW_GAP / 2, '#333344', 0.6))

    # BPM 变化点。重复声明当前 BPM 不构成变速，因此不在节奏条上重复标注。
    previous_bpm = chart.bpm_timeline[0][1] if chart.bpm_timeline else bpm
    for change_time, change_bpm in chart.bpm_timeline[1:]:
        if change_bpm == previous_bpm:
            continue
        previous_bpm = change_bpm
        change_beat = time_to_beat(change_time, chart.bpm_timeline)
        if change_beat < 0 or change_beat > total_beats:
            continue
        row = min(int(change_beat // row_beats), n_rows - 1)
        beat_in_row = change_beat - row * row_beats
        x = beat_to_x_in_row(beat_in_row)
        y0 = row * ROW_H
        bpm_text = f'BPM {change_bpm:g}'
        label_x = x + 2
        simultaneous_meter = meter_changes_by_beat.get(round(change_beat, 6))
        if simultaneous_meter is not None:
            label_x = (
                x + 3 + _change_label_width(simultaneous_meter)
                + CHANGE_LABEL_GAP
            )
        prims.append(('line', x, y0 + 1, x, y0 + NOTE_AREA_H - 1, '#ffd54f', 1.2))
        prims.append((
            'text', label_x, y0 + BPM_CHANGE_LABEL_Y, bpm_text,
            '#ffd54f', CHANGE_LABEL_FONT_SIZE,
            'bold', 'normal', 'start',
        ))

    # 音符 (多押合并为单个圆点, 全部统一为 tap 样式, 不区分类型, 不画横条)
    # 行末音符 (恰在行边界 beat 近似为 row_beats 整数倍) 在两处绘制:
    #   - 上一行行末 (beat_in_row = row_beats)
    #   - 当前行行首 (beat_in_row = 0)
    # 注意: beat 来自浮点累加, 需用容差判断边界, 不能用精确取模
    boundary_tol = 1e-3  # beat 单位容差 (小于 1/1000 拍)
    for event_index, ev in enumerate(events):
        b = positions[event_index]
        if b < 0:
            continue
        # 是否在行边界: b 近似为 row_beats 的整数倍 (容差内)
        k = round(b / row_beats)
        on_boundary = b > boundary_tol and abs(b - k * row_beats) < boundary_tol
        if on_boundary:
            # 画在上一行行末 (row = k-1, beat_in_row = row_beats)
            # 同时画在当前行行首 (row = k, beat_in_row = 0)
            rows_for_ev = []
            prev_row = k - 1
            if 0 <= prev_row < n_rows:
                rows_for_ev.append((prev_row, float(row_beats)))  # 行末
            if 0 <= k < n_rows and b < total_beats:
                rows_for_ev.append((k, 0.0))  # 行首
        else:
            if b >= total_beats:
                continue
            row = int(b // row_beats)
            rows_for_ev = [(row, b - row * row_beats)]
        for row, beat_in_row in rows_for_ev:
            y0 = row * ROW_H
            x = beat_to_x_in_row(beat_in_row)
            cy = y0 + NOTE_CY
            nv = ev['nv']
            col = nv_color(nv)
            is_dotted = ev.get('style_label', ev['nv_label']).endswith('.')
            tup = tuplet_judge(nv) if nv not in (None, '-') else 1
            event_notes = ev.get('notes') or []
            ring_color, ring_dash = _event_ring_style(
                event_notes, ev.get('is_sweep_start', False)
            )

            # 音符头: 统一圆点
            if is_dotted:
                prims.append(('diamond', x, cy, NOTE_R, col, 'none', 0))
                prims.append(('diamond_ring', x, cy, NOTE_RING_R, ring_color, NOTE_RING_W, ring_dash))
            else:
                prims.append(('circle', x, cy, NOTE_R, col, 'none', 0))
                prims.append(('ring', x, cy, NOTE_RING_R, ring_color, NOTE_RING_W, ring_dash))

            # 连音数 (写在圆点中心)
            if tup != 1 and nv not in (None, '-'):
                prims.append(('text', x, cy, str(tup), '#ffffff', 8.0, 'bold', 'italic', 'middle'))
            # 以实际画出的键为准。折行处重复的键可以在两侧分别参与局部排版。
            lbl = ev['nv_label']
            labels_by_row[row].append(ValueLabel(x, lbl, _label_style(lbl, nv), label_sizes[event_index]))

    for row, labels in enumerate(labels_by_row):
        top = row * ROW_H + NOTE_AREA_H + LABEL_GAP
        prims.extend(label_primitives(labels, top, LABEL_AREA_H))
    return prims, n_rows


@dataclass
class AnalysisContext:
    """集中保存单难度分析结果、人工扫键状态、耗时及可复用的布局缓存。

    对象并未冻结；使用期间应将 song/chart/events 视为稳定输入，否则已
    缓存的原语不会自动随事件变化更新。timings 持续累加实际执行的步骤耗时。
    """

    song_dir: Path
    difficulty: int
    song: SongData
    chart: Chart
    events: list[dict]
    sweep_result: Any
    timings: dict[str, float] = field(default_factory=dict)
    _primitive_cache: dict[tuple, tuple[list[tuple], int]] = field(
        default_factory=dict, repr=False,
    )

    def primitives(
        self,
        row_beats: int,
        total_beats: float,
        meter_map: MeterMap,
        *,
        timed: bool = False,
    ) -> tuple[list[tuple], int]:
        """按行宽、总拍数、BPM 和拍号变化缓存布局；返回同一份原语对象。

        拍号来源和置信度不影响几何，因此不进入缓存键。命中时不增加
        primitive_layout 耗时；调用方应避免原地修改返回的原语列表。
        """
        meter_key = tuple(
            (round(float(section["start_beat"]), 9), section["signature"])
            for section in meter_map.signature_sections()
        )
        key = (
            int(row_beats),
            round(float(total_beats), 9),
            round(float(self.song.bpm), 9),
            meter_key,
            timed,
        )
        cached = self._primitive_cache.get(key)
        if cached is not None:
            return cached
        started = time.perf_counter()
        built = build_primitives(
            self.events,
            row_beats,
            total_beats,
            self.song.bpm,
            self.chart,
            meter_map,
            timed=timed,
        )
        self.timings["primitive_layout"] = (
            self.timings.get("primitive_layout", 0.0)
            + time.perf_counter() - started
        )
        self._primitive_cache[key] = built
        return built


def prepare_analysis_context(
    song_dir: str | Path,
    difficulty: int,
    *,
    song: SongData | None = None,
) -> AnalysisContext:
    """为一次构建建立共享分析上下文，避免多个输出重复解析和识别节奏。

    可传入已经解析的 SongData。在自动判断上叠加当前难度的扫键修正，
    仅遇到可安全迁移的旧文件时写盘。难度不存在则报错。
    """
    song_root = Path(song_dir).resolve()
    timings: dict[str, float] = {}
    if song is None:
        started = time.perf_counter()
        song = parse_maidata(str(song_root / "maidata.txt"))
        timings["parse"] = time.perf_counter() - started
    if difficulty not in song.charts:
        raise ValueError(f"歌曲中没有难度 {difficulty}")
    chart = song.charts[difficulty]
    started = time.perf_counter()
    events = compute_rhythm_events(chart)
    timings["rhythm_events"] = time.perf_counter() - started
    started = time.perf_counter()
    sweep_result = apply_sweep_marks(events, song_root, difficulty)
    timings["sweep_marks"] = time.perf_counter() - started
    return AnalysisContext(
        song_dir=song_root,
        difficulty=int(difficulty),
        song=song,
        chart=chart,
        events=events,
        sweep_result=sweep_result,
        timings=timings,
    )


def _label_style(lbl, nv):
    """按附点、复杂分数、连音因子返回文字的颜色、字重和字形。"""
    # 白底标注文字配色：附点红色优先，其次复杂分数/占位用灰，
    # 再按连音因子 3/5/7/9 分色，普通拍为黑色。
    if lbl.endswith('.'):
        return ('#dd1313', 'bold', 'normal')
    if '/' in lbl:
        return ('#7f7f7f', 'bold', 'normal')
    if lbl in ('-', ''):
        return ('#7f7f7f', 'bold', 'normal')
    t = tuplet_judge(nv)
    if t == 3:
        return ('#2020ff', 'bold', 'normal')
    if t == 5:
        return ('#8F2874', 'bold', 'normal')
    if t == 7:
        return ('#7C3ED3', 'bold', 'normal')
    if t == 9:
        return ('#396E72', 'bold', 'normal')
    if t != 1:
        return ('#7f7f7f', 'bold', 'normal')
    return ('#111111', 'bold', 'normal')


def _fit_label_font_sizes(events, positions):
    """按相邻显示拍位估算标签冲突，迭代缩小两侧字号后限制在可读范围。

    以字符数估算宽度而非实际字体测量，因此能在所有渲染后端共享结果。
    三轮调整让一个标签缩小后，其两侧邻居也能获得较稳定的排布。
    """
    # 经验参数：初值 13.2px；估宽系数 0.64、间隙上限系数 1.65、
    # 三轮迭代使缩小标签带动其两侧邻居收敛。
    sizes = [13.2 for _ in events]
    for _ in range(3):
        for index in range(len(events) - 1):
            gap = (positions[index + 1] - positions[index]) * PX_PER_BEAT
            if gap <= 0:
                continue
            left_length = max(1, len(str(events[index]['nv_label'])))
            right_length = max(1, len(str(events[index + 1]['nv_label'])))
            estimated_sum = LABEL_CHAR_WIDTH * (
                left_length * sizes[index] + right_length * sizes[index + 1]
            )
            allowed_sum = max(2.0, gap * 1.65)
            if estimated_sum > allowed_sum:
                factor = allowed_sum / estimated_sum
                # 每轮都守住字号下限，否则相邻文字会占用最后补回的宽度。
                sizes[index] = max(MIN_LABEL_SIZE, sizes[index] * factor)
                sizes[index + 1] = max(MIN_LABEL_SIZE, sizes[index + 1] * factor)
    return sizes


# ============ SVG 渲染 (长条, 可滚动) ============

def render_strip_svg(events, total_beats, bpm, chart, out_path, title,
                     row_beats=None, compact=False, meter_map=None,
                     primitives=None, n_rows=None):
    """写入 UTF-8 SVG；默认全谱一行，compact 模式裁为音符和标签区域。

    可传入与布局参数一致的 primitives/n_rows 来复用已构造原语。普通
    模式额外绘制标题，紧凑模式通常用于单行播放器，不预留标题高度。
    """
    if row_beats is None:
        row_beats = int(math.ceil(total_beats))  # 不折叠, 单条超长
    if primitives is None:
        prims, computed_rows = build_primitives(
            events, row_beats, total_beats, bpm, chart, meter_map, timed=True,
        )
        n_rows = computed_rows
    else:
        prims = primitives
        if n_rows is None:
            n_rows = max(1, int(math.ceil(total_beats / row_beats)))
    W = row_width_px(row_beats)
    if compact:
        # 紧凑模式: 音符区 + 标注区 (无标题/行间距), 用于网页滚动
        H = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
                 f'viewBox="0 0 {W} {H}" font-family="{SVG_TEXT_FONT_STACK}">']
        parts.append('<rect width="100%" height="100%" fill="#0a0a14"/>')
        for p in prims:
            if p[0] in ('rect', 'line', 'dot', 'circle', 'diamond', 'diamond_ring', 'star', 'tri', 'ring', 'text'):
                parts.append(_prim_to_svg(p, 0))
        parts.append('</svg>')
    else:
        # 完整（可滚动）模式：顶部 26px 标题带，正文原语整体下移 22px。
        H = n_rows * ROW_H + 26
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
                 f'viewBox="0 0 {W} {H}" font-family="{SVG_TEXT_FONT_STACK}">']
        parts.append('<rect width="100%" height="100%" fill="#06060c"/>')
        parts.append(f'<text x="{W/2}" y="16" fill="#aaa" font-size="13" '
                     f'text-anchor="middle">{html.escape(title)}</text>')
        for p in prims:
            parts.append(_prim_to_svg(p, 22))
        parts.append('</svg>')
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(parts))


def strip_segment_paths(base_path, total_beats, segment_beats=SEGMENT_BEATS):
    """按总拍数计算完整分段文件清单，至少保留一段，供缓存验证使用。"""
    segment_count = max(1, int(math.ceil(total_beats / segment_beats)))
    return [
        f'{base_path}_seg_{index:03d}.svg'
        for index in range(segment_count)
    ]


def _move_legacy_output(legacy_path, new_path, force=False):
    """在目标缺失且不强制重建时迁移旧产物，返回是否发生了移动。"""
    legacy_path = Path(legacy_path)
    new_path = Path(new_path)
    if force or new_path.exists() or not legacy_path.exists():
        return False
    new_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.replace(new_path)
    return True


def migrate_legacy_visual_outputs(song_dir, difficulty_id, force=False):
    """将歌曲根目录旧版产物迁入当前难度目录，已存在的新产物优先保留。"""
    _move_legacy_output(
        legacy_difficulty_path(song_dir, difficulty_id, '_rhythm.svg'),
        rhythm_svg_path(song_dir, difficulty_id),
        force,
    )
    _move_legacy_output(
        legacy_difficulty_path(song_dir, difficulty_id, '_strip.svg'),
        strip_svg_path(song_dir, difficulty_id),
        force,
    )
    _move_legacy_output(
        legacy_difficulty_path(song_dir, difficulty_id, '_rhythm.png'),
        rhythm_png_path(song_dir, difficulty_id),
        force,
    )

    legacy_prefix = f'{difficulty_file_stem(difficulty_id)}_strip_seg_'
    segment_dir = strip_segment_base_path(song_dir, difficulty_id).parent
    segment_dir.mkdir(parents=True, exist_ok=True)
    for path in Path(song_dir).glob(f'{legacy_prefix}*.svg'):
        suffix = path.name[len(legacy_prefix):]
        target = segment_dir / f'strip_seg_{suffix}'
        _move_legacy_output(path, target, force)


def render_strip_svg_segments(events, total_beats, bpm, chart, base_path,
                              segment_beats=SEGMENT_BEATS, meter_map=None,
                              primitives=None, primitive_index=None):
    """写入供前端按可见范围加载的紧凑 SVG 分段，分段大小以四分拍计。

    每段 viewBox 保持整条图的全局像素坐标，内容不重新布局。可复用整条
    原语及空间索引；重建前清除同名前缀的旧段，防止曲目缩短后残留多余文件。
    两侧出血重叠覆盖用于消除浏览器小数缩放时的接缝。
    """
    row_beats = int(math.ceil(total_beats))
    if primitives is None:
        prims, _ = build_primitives(
            events, row_beats, total_beats, bpm, chart, meter_map, timed=True,
        )
    else:
        prims = primitives
    full_width = row_width_px(row_beats)
    height = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H
    content_start = PAD_X
    segment_width = segment_beats * PX_PER_BEAT
    segment_count = max(1, int(math.ceil(total_beats / segment_beats)))
    spatial_index = primitive_index or _PrimitiveSpatialIndex(prims, segment_width)

    directory = os.path.dirname(base_path) or '.'
    prefix = os.path.basename(base_path) + '_seg_'
    # 重建前先清除同前缀旧分段，避免曲目缩短或拍号变化后残留多余文件。
    for name in os.listdir(directory):
        if name.startswith(prefix) and name.endswith('.svg'):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass

    for segment_index in range(segment_count):
        # 首段从 0 开始，把左侧 PAD_X 留白区一并纳入；其余段以内容起点对齐。
        if segment_index == 0:
            nominal_x0 = 0
            nominal_x1 = min(full_width, content_start + segment_width)
        else:
            nominal_x0 = content_start + segment_index * segment_width
            nominal_x1 = min(
                full_width,
                content_start + (segment_index + 1) * segment_width,
            )
        # 两侧都出血，使真正的逻辑接缝落在两张纹理内部。仅右侧出血时，
        # 后一张图片的透明左边缘仍可能在小数缩放下露出亮线。
        x0 = max(0, nominal_x0 - (STRIP_SEGMENT_BLEED_PX if segment_index else 0))
        x1 = min(
            full_width,
            nominal_x1 + (STRIP_SEGMENT_BLEED_PX if segment_index < segment_count - 1 else 0),
        )
        width = max(1, x1 - x0)
        out_path = f'{base_path}_seg_{segment_index:03d}.svg'
        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="{x0} 0 {width} {height}" font-family="{SVG_TEXT_FONT_STACK}">',
            STRIP_SEGMENT_MARKER,
        ]
        # 不透明背景超出 viewBox 一点，避免播放器缩放到小数设备像素后，
        # 光栅边缘出现半透明细缝；逻辑可见范围仍由 viewBox 裁切。
        parts.append(
            f'<rect x="{x0 - 1:.2f}" y="-1" width="{width + 2:.2f}" '
            f'height="{NOTE_AREA_H + LABEL_GAP + 2:.2f}" fill="#0a0a14"/>'
        )
        parts.append(
            f'<rect x="{x0 - 1:.2f}" y="{NOTE_AREA_H + LABEL_GAP:.2f}" '
            f'width="{width + 2:.2f}" height="{LABEL_AREA_H + 2:.2f}" fill="#ffffff"/>'
        )
        for p in spatial_index.query(x0, x1, padding=80):
            bounds = _prim_x_bounds(p)
            if bounds is None or (bounds[1] >= x0 - 80 and bounds[0] <= x1 + 80):
                if p[0] in ('rect', 'line', 'dot', 'circle', 'diamond', 'diamond_ring', 'star', 'tri', 'ring', 'text'):
                    parts.append(_prim_to_svg(p, 0))
        parts.append('</svg>')
        with open(out_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(parts))


def _prim_x_bounds(p):
    """估算原语横向包围范围，包含描边余量；未知类型返回 None。

    文字按字符数估算宽度，调用方通常再留裁剪余量。此结果用于快速选取
    可能可见的元素，不替代渲染后端对精确边界的裁切。
    """
    k = p[0]
    if k == 'rect':
        _, x, _y, w, _h, _fill, _alpha = p
        return (x, x + w)
    if k == 'line':
        _, x1, _y1, x2, _y2, _stroke, sw = p
        return (min(x1, x2) - sw, max(x1, x2) + sw)
    if k == 'dot':
        _, x, _y, r, _fill = p
        return (x - r, x + r)
    if k == 'circle':
        _, x, _y, r, _fill, _stroke, sw = p
        return (x - r - sw, x + r + sw)
    if k in ('ring', 'diamond_ring'):
        _, x, _y, r, _stroke, sw, _dash = p
        return (x - r - sw, x + r + sw)
    if k == 'diamond':
        _, x, _y, r, _fill, _stroke, sw = p
        return (x - r - sw, x + r + sw)
    if k == 'star':
        _, x, _y, r, _fill = p
        return (x - r, x + r)
    if k == 'tri':
        _, x, _y, s, _fill = p
        return (x - s, x + s * 1.3)
    if k == 'text':
        _, x, _y, txt, _fill, size, *_ = p
        half = max(8, len(str(txt)) * size * 0.42)
        return (x - half, x + half)
    return None


class _PrimitiveSpatialIndex:
    """按横坐标分桶索引原语，减少逐分段遍历整谱的成本，同时保留绘制顺序。"""

    def __init__(self, primitives, bucket_width):
        """把有范围的原语登记到所有相交桶；无法估算范围的原语每次都返回。"""
        self.primitives = primitives
        self.bucket_width = max(1.0, float(bucket_width))
        self.buckets: dict[int, list[int]] = {}
        self.unbounded: list[int] = []
        for order, primitive in enumerate(primitives):
            bounds = _prim_x_bounds(primitive)
            if bounds is None:
                self.unbounded.append(order)
                continue
            first = math.floor(bounds[0] / self.bucket_width)
            last = math.floor(bounds[1] / self.bucket_width)
            for bucket in range(first, last + 1):
                self.buckets.setdefault(bucket, []).append(order)

    def query(self, x0, x1, *, padding=0.0):
        """返回覆盖查询窗口及像素余量的候选原语，去重后按原始覆盖顺序排列。

        桶查询允许少量假阳性，最终精确范围仍由调用方或 SVG 裁剪处理。
        """
        first = math.floor((x0 - padding) / self.bucket_width)
        last = math.floor((x1 + padding) / self.bucket_width)
        orders = set(self.unbounded)
        for bucket in range(first, last + 1):
            orders.update(self.buckets.get(bucket, ()))
        return [self.primitives[order] for order in sorted(orders)]


def _prim_to_svg(p, yoff):
    """将单个原语转换为 SVG 元素，并整体平移 yoff 像素。

    文本内容进行 HTML 转义以保留歌曲名或标签中的特殊字符；未知类型
    返回空字符串。几何、样式参数来自受控的共享原语构造器。
    """
    k = p[0]
    if k == 'rect':
        _, x, y, w, h, fill, alpha = p
        a = f' fill-opacity="{alpha}"' if alpha != 1.0 else ''
        return f'<rect x="{x:.2f}" y="{y+yoff:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{fill}"{a}/>'
    if k == 'line':
        _, x1, y1, x2, y2, stroke, sw = p
        return f'<line x1="{x1:.2f}" y1="{y1+yoff:.2f}" x2="{x2:.2f}" y2="{y2+yoff:.2f}" stroke="{stroke}" stroke-width="{sw}"/>'
    if k == 'dot':
        _, x, y, r, fill = p
        return f'<circle cx="{x:.2f}" cy="{y+yoff:.2f}" r="{r}" fill="{fill}"/>'
    if k == 'circle':
        _, x, y, r, fill, stroke, sw = p
        return f'<circle cx="{x:.2f}" cy="{y+yoff:.2f}" r="{r}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
    if k == 'ring':
        _, x, y, r, stroke, sw, dash = p
        d = f' stroke-dasharray="{dash}"' if dash else ''
        return f'<circle cx="{x:.2f}" cy="{y+yoff:.2f}" r="{r}" fill="none" stroke="{stroke}" stroke-width="{sw}"{d}/>'
    if k == 'diamond_ring':
        _, x, y, r, stroke, sw, dash = p
        d = f' stroke-dasharray="{dash}"' if dash else ''
        pts = diamond_path(x, y + yoff, r)
        pl = ' '.join(f'{px:.2f},{py:.2f}' for px, py in pts)
        return f'<polygon points="{pl}" fill="none" stroke="{stroke}" stroke-width="{sw}"{d}/>'
    if k == 'diamond':
        _, x, y, r, fill, stroke, sw = p
        pts = diamond_path(x, y + yoff, r)
        pl = ' '.join(f'{px:.2f},{py:.2f}' for px, py in pts)
        return f'<polygon points="{pl}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
    if k == 'star':
        _, x, y, r, fill = p
        pts = star_path(x, y + yoff, r)
        pl = ' '.join(f'{px:.2f},{py:.2f}' for px, py in pts)
        return f'<polygon points="{pl}" fill="{fill}"/>'
    if k == 'tri':
        _, x, y, s, fill = p
        pts = [(x, y - s + yoff), (x, y + s + yoff), (x + s * 1.3, y + yoff)]
        pl = ' '.join(f'{px:.2f},{py:.2f}' for px, py in pts)
        return f'<polygon points="{pl}" fill="{fill}"/>'
    if k == 'text':
        _, x, y, txt, fill, size, weight, style, anchor, *layout = p
        fit = ''
        baseline = 'middle'
        if layout:
            # 数字默认取黑体半角字宽，避免回退到更宽的浏览器字体后再次相撞。
            length = min(layout[0], len(txt) * size * .5)
            fit = f' textLength="{length:.3f}" lengthAdjust="spacingAndGlyphs"'
            baseline = 'central'
        return (f'<text x="{x:.2f}" y="{y+yoff:.2f}" fill="{fill}" font-size="{size}" '
                f'font-family="{SVG_TEXT_FONT_STACK}" font-weight="{weight}" font-style="{style}" '
                f'text-anchor="{anchor}" dominant-baseline="{baseline}"{fit}>'
                f'{html.escape(str(txt))}</text>')
    return ''


# ============ matplotlib 折叠 PNG 渲染 ============

def render_strip_png(events, total_beats, bpm, chart, out_path, title,
                     row_beats=ROW_BEATS_DEFAULT, dpi=150, meter_map=None,
                     primitives=None, n_rows=None):
    """用 matplotlib 的无界面后端写入含标题的折叠 PNG，绘制后关闭 figure。

    row_beats 是四分拍数；共享原语使用左上角像素坐标，因此 y 轴反转。
    图像英寸尺寸以 100 个逻辑像素/英寸确定，再由 dpi 控制实际输出分辨率。
    """
    if primitives is None:
        prims, computed_rows = build_primitives(
            events, row_beats, total_beats, bpm, chart, meter_map,
        )
        n_rows = computed_rows
    else:
        prims = primitives
        if n_rows is None:
            n_rows = max(1, int(math.ceil(total_beats / row_beats)))
    W = row_width_px(row_beats)
    # H = 全部行高 + 顶部 26px 标题带；英寸尺寸按“100 逻辑像素 = 1 英寸”换算。
    H = n_rows * ROW_H + 26
    fig_w = W / 100.0
    fig_h = H / 100.0
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W)
    ax.set_ylim(H, 0)
    ax.axis('off')
    fig.patch.set_facecolor('#06060c')

    # 标题画在顶部标题带内；正文原语下移 22px，与完整 SVG 模式排布一致。
    ax.text(W / 2, 13, title, color='#aaa', fontsize=11, ha='center', va='center')
    for p in prims:
        _draw_prim_mpl(ax, p, 22)

    fig.savefig(out_path, dpi=dpi, facecolor=fig.get_facecolor(), bbox_inches=None)
    plt.close(fig)


def _draw_prim_mpl(ax, p, yoff):
    """把共享原语绘制到 matplotlib 坐标轴，映射 SVG 锚点、虚线和字形。"""
    k = p[0]
    if k == 'rect':
        _, x, y, w, h, fill, alpha = p
        ax.add_patch(Rectangle((x, y + yoff), w, h, facecolor=fill,
                               edgecolor='none', alpha=alpha, linewidth=0))
    elif k == 'line':
        _, x1, y1, x2, y2, stroke, sw = p
        ax.plot([x1, x2], [y1 + yoff, y2 + yoff], color=stroke,
                linewidth=sw, solid_capstyle='butt')
    elif k == 'dot':
        _, x, y, r, fill = p
        ax.add_patch(Circle((x, y + yoff), r, facecolor=fill, edgecolor='none'))
    elif k == 'circle':
        _, x, y, r, fill, stroke, sw = p
        ax.add_patch(Circle((x, y + yoff), r, facecolor=fill,
                            edgecolor=stroke, linewidth=sw))
    elif k == 'ring':
        _, x, y, r, stroke, sw, dash = p
        ls = (0, (3, 2)) if dash else '-'
        ax.add_patch(Circle((x, y + yoff), r, facecolor='none',
                            edgecolor=stroke, linewidth=sw, linestyle=ls))
    elif k == 'diamond_ring':
        _, x, y, r, stroke, sw, dash = p
        pts = diamond_path(x, y + yoff, r)
        ls = (0, (3, 2)) if dash else '-'
        ax.add_patch(Polygon(pts, closed=True, facecolor='none',
                             edgecolor=stroke, linewidth=sw, linestyle=ls))
    elif k == 'diamond':
        _, x, y, r, fill, stroke, sw = p
        pts = diamond_path(x, y + yoff, r)
        ax.add_patch(Polygon(pts, closed=True, facecolor=fill,
                             edgecolor=stroke, linewidth=sw))
    elif k == 'star':
        _, x, y, r, fill = p
        pts = star_path(x, y + yoff, r)
        ax.add_patch(Polygon(pts, closed=True, facecolor=fill, edgecolor='none'))
    elif k == 'tri':
        _, x, y, s, fill = p
        pts = [(x, y - s + yoff), (x, y + s + yoff), (x + s * 1.3, y + yoff)]
        ax.add_patch(Polygon(pts, closed=True, facecolor=fill, edgecolor='none'))
    elif k == 'text':
        _, x, y, txt, fill, size, weight, style, anchor, *layout = p
        if layout and txt:
            # 用逻辑像素缩放字形，避免 matplotlib 的点数换算超出半行高度。
            path, w, h = _value_label_path(txt)
            sx, sy = min(size, layout[0] / w), min(size, size * .75 / h)
            transform = Affine2D().scale(sx, -sy).translate(x, y + yoff) + ax.transData
            # 画布范围已固定，无需 add_patch 逐个遍历曲线重新计算坐标轴范围。
            # 保留亚像素边界，避免不足一像素的短横线上下两边对齐到同一行后消失。
            ax.add_artist(PathPatch(path, facecolor=fill, edgecolor='none', transform=transform, snap=False))
            return
        ha = {'middle': 'center', 'start': 'left', 'end': 'right'}.get(anchor, 'center')
        fw = 'bold' if weight == 'bold' else 'normal'
        fs = 'italic' if style == 'italic' else 'normal'
        ax.text(x, y + yoff, str(txt), color=fill, fontsize=size * 1.1,
                ha=ha, va='center', fontweight=fw, fontstyle=fs, fontfamily=MPL_TEXT_FONT_FAMILY)


@lru_cache(maxsize=256)
def _value_label_path(text):
    """只按文字缓存居中的单位字形，让不同位置、字号和 DPI 复用同一路径。"""
    font = FontProperties(family=MPL_TEXT_FONT_FAMILY, weight='bold')
    path = TextPath((0, 0), text, size=1, prop=font)
    box = path.get_extents()
    transform = Affine2D().translate(-box.x0 - box.width / 2, -box.y0 - box.height / 2)
    return transform.transform_path(path), box.width, box.height


def render_compact_strip_png(events, total_beats, bpm, chart, out_path,
                             meter_map=None, dpi=100, raster_scale=1.0):
    """将紧凑 strip 渲染为单行 PNG。

    与 render_strip_svg(compact=True) 共享布局和样式，通过 matplotlib
    绘制。raster_scale 只放大最终像素尺寸，不改变逻辑拍位或布局；必须
    为正数。创建输出目录并返回保存路径，适合供预渲染视频读取。
    """
    row_beats = int(math.ceil(total_beats))
    prims, _n_rows = build_primitives(events, row_beats, total_beats, bpm, chart, meter_map, timed=True)
    W = row_width_px(row_beats)
    H = NOTE_AREA_H + LABEL_GAP + LABEL_AREA_H
    if raster_scale <= 0:
        raise ValueError("raster_scale must be positive")
    output_dpi = dpi * raster_scale
    target_width = int(round(W * raster_scale))
    target_height = int(round(H * raster_scale))
    # 先确定最终像素尺寸，再反推英寸大小，避免浮点误差令 matplotlib
    # 偶尔少输出 1 像素，导致视频编码前还要做一次不必要的缩放。
    fig_w = target_width / output_dpi
    fig_h = target_height / output_dpi
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=output_dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W)
    ax.set_ylim(H, 0)
    ax.axis('off')
    fig.patch.set_facecolor('#0a0a14')
    for p in prims:
        _draw_prim_mpl(ax, p, 0)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(
        str(out_path),
        dpi=output_dpi,
        facecolor=fig.get_facecolor(),
        bbox_inches=None,
    )
    plt.close(fig)
    return str(out_path)


# ============ 发现歌曲 & 处理 ============

def visual_output_needs_regeneration(output: str | Path,
                                     dependencies=(), force=False) -> bool:
    """按存在性和纳秒修改时间判断是否重建；读取状态失败时保守返回 True。

    仅检查仍存在的依赖，内容指纹缓存则由 process_song 中的 BuildCache
    负责。force 会直接跳过全部状态比较。
    """
    if force:
        return True
    output_path = Path(output)
    if not output_path.is_file():
        return True
    try:
        output_mtime = output_path.stat().st_mtime_ns
        return any(
            Path(dependency).is_file()
            and Path(dependency).stat().st_mtime_ns > output_mtime
            for dependency in dependencies
        )
    except OSError:
        return True

def process_song(
    song_dir,
    song_id,
    force=False,
    difficulties=None,
    *,
    contexts: dict[int, AnalysisContext] | None = None,
    song: SongData | None = None,
):
    """
    处理单首歌曲: 读取 maidata.txt → 解析谱面 → 输出 SVG/PNG。
    可复用 song 和按难度保存的 contexts；返回元信息、各难度统计、耗时
    及错误列表。单个渲染产物失败时继续尝试其他产物，成功后才更新缓存。
    输出四类文件:
      outputs/{难度}/rhythm/rhythm.svg — 完整节奏长条图 (含标题, 不折叠)
      outputs/{难度}/strip/strip.svg — 紧凑版长条图 (仅音符区, 用于网页嵌入)
      outputs/{难度}/strip/segments/strip_seg_*.svg — 分段 SVG (用于网页虚拟化滚动)
      outputs/{难度}/rhythm/rhythm.png — 折叠版 PNG (每32拍一行, 便于浏览)
    """
    mp = os.path.join(song_dir, 'maidata.txt')
    if not os.path.exists(mp):
        return {'song_id': song_id, 'error': 'no maidata.txt'}
    parse_started = time.perf_counter()
    try:
        song = song or parse_maidata(mp)
    except Exception as e:
        return {'song_id': song_id, 'error': f'parse: {e}'}
    parse_seconds = time.perf_counter() - parse_started

    selected_difficulties = (sorted(song.charts) if difficulties is None
                             else [did for did in difficulties if did in song.charts])
    stats = {'song_id': song_id, 'title': song.title, 'artist': song.artist,
             'bpm': song.bpm, 'difficulties': {}, 'errors': [],
             'timings': {'parse': parse_seconds}}
    for did in selected_difficulties:
        context = contexts.get(did) if contexts is not None else None
        if context is None:
            context = prepare_analysis_context(song_dir, did, song=song)
            if contexts is not None:
                contexts[did] = context
        ch = context.chart
        if not ch.notes:
            continue
        migrate_legacy_visual_outputs(song_dir, did, force=force)
        segment_base = strip_segment_base_path(song_dir, did)
        events = context.events
        sweep_result = context.sweep_result
        if sweep_result.created:
            relative = sweep_result.path.relative_to(Path(song_dir))
            print(f'  [{song_id}] 已迁移旧扫键标记到 {relative}')
        for warning in sweep_result.warnings:
            print(f'  [{song_id}] 扫键标记警告: {warning}')
        # 先读取或初始化拍号文件，让所有输出共用同一份人工小节时间轴。
        last_note_beat = time_to_beat(max(n.time_sec for n in ch.notes), ch.bpm_timeline)
        meter_path = meter_file_path(song_dir, did)
        meter_map = ensure_meter_file(song_dir, did, last_note_beat)
        # 折叠 PNG 在末拍后先补 1 小节作为底部留白；长条图再以折叠终点为基准
        # 追加 LONG_IMAGE_EXTRA_MEASURES 个小节（数值含义见常量处注释）。
        folded_total_beats = meter_map.add_measures(last_note_beat, 1)
        long_total_beats = meter_map.add_measures(
            folded_total_beats, LONG_IMAGE_EXTRA_MEASURES,
        )
        cache = BuildCache(song_dir, did)
        common_fingerprint = {
            'revision': VISUAL_BUILD_REVISION,
            'difficulty': did,
            'maidata': file_fingerprint(mp),
            'sweep': file_fingerprint(sweep_result.path),
            'meter': file_fingerprint(meter_path),
            'folded_total_beats': round(folded_total_beats, 9),
            'long_total_beats': round(long_total_beats, 9),
        }

        def artifact_fingerprint(name: str) -> str:
            """在共同输入指纹中加入产物类别，隔离不同渲染输出的缓存记录。"""
            return fingerprint_digest({**common_fingerprint, 'artifact': name})

        # BPM 摘要文本
        chart_bpms = sorted({value for _, value in ch.bpm_timeline})
        bpm_summary = (f'BPM {chart_bpms[0]:g}' if len(chart_bpms) == 1 else
                       f'BPM {chart_bpms[0]:g}-{chart_bpms[-1]:g} (VAR)')
        title = (f'{song.title} — {DIFFICULTY_NAMES.get(did, did)} (Lv.{ch.level})  '
                 f'{bpm_summary}')
        # 1) 完整长条 SVG (不折叠, 含标题+标注)
        rhythm_svg = rhythm_svg_path(song_dir, did)
        rhythm_svg.parent.mkdir(parents=True, exist_ok=True)
        rhythm_svg_fp = artifact_fingerprint('rhythm_svg')
        rebuild_rhythm_svg = force or not cache.matches(
            'rhythm_svg', rhythm_svg_fp, [rhythm_svg],
        )
        # 2) 紧凑 SVG (仅音符+标注区, 无标题/行间距, 用于 make_html.py 嵌入)
        strip_svg = strip_svg_path(song_dir, did)
        strip_svg.parent.mkdir(parents=True, exist_ok=True)
        strip_svg_fp = artifact_fingerprint('strip_svg')
        rebuild_strip_svg = force or not cache.matches(
            'strip_svg', strip_svg_fp, [strip_svg],
        )
        # 2.5) 紧凑 SVG 分段 (前端优先加载；完整 strip 作为 fallback)
        segment_base.parent.mkdir(parents=True, exist_ok=True)
        expected_segments = [Path(path) for path in strip_segment_paths(
            str(segment_base), long_total_beats,
        )]
        segments_fp = artifact_fingerprint('strip_segments')
        rebuild_segments = force or not cache.matches(
            'strip_segments', segments_fp, expected_segments,
        )

        long_primitives = None
        long_n_rows = None
        if rebuild_rhythm_svg or rebuild_strip_svg or rebuild_segments:
            row_beats = int(math.ceil(long_total_beats))
            long_primitives, long_n_rows = context.primitives(
                row_beats, long_total_beats, meter_map, timed=True,
            )

        render_timings: dict[str, float] = {}
        if rebuild_rhythm_svg:
            started = time.perf_counter()
            try:
                render_strip_svg(events, long_total_beats, song.bpm, ch,
                                 str(rhythm_svg), title, meter_map=meter_map,
                                 primitives=long_primitives, n_rows=long_n_rows)
                cache.update('rhythm_svg', rhythm_svg_fp, [rhythm_svg])
            except Exception as e:
                print(f'    SVG warn: {e}')
                stats['errors'].append(f'{did} rhythm SVG: {e}')
            render_timings['rhythm_svg'] = time.perf_counter() - started
        if rebuild_strip_svg:
            started = time.perf_counter()
            try:
                render_strip_svg(events, long_total_beats, song.bpm, ch,
                                 str(strip_svg), title, compact=True,
                                 meter_map=meter_map, primitives=long_primitives,
                                 n_rows=long_n_rows)
                cache.update('strip_svg', strip_svg_fp, [strip_svg])
            except Exception as e:
                print(f'    compact SVG warn: {e}')
                stats['errors'].append(f'{did} strip SVG: {e}')
            render_timings['strip_svg'] = time.perf_counter() - started
        if rebuild_segments:
            started = time.perf_counter()
            try:
                render_strip_svg_segments(events, long_total_beats, song.bpm, ch,
                                          str(segment_base), meter_map=meter_map,
                                          primitives=long_primitives)
                cache.update('strip_segments', segments_fp, expected_segments)
            except Exception as e:
                print(f'    compact SVG segment warn: {e}')
                stats['errors'].append(f'{did} strip SVG segments: {e}')
            render_timings['strip_segments'] = time.perf_counter() - started
        # 3) 折叠 PNG (每32拍一行, 方便直接查看)
        rhythm_png = rhythm_png_path(song_dir, did)
        rhythm_png.parent.mkdir(parents=True, exist_ok=True)
        rhythm_png_fp = artifact_fingerprint('rhythm_png')
        rebuild_png = force or not cache.matches(
            'rhythm_png', rhythm_png_fp, [rhythm_png],
        )
        if rebuild_png:
            started = time.perf_counter()
            try:
                folded_primitives, folded_n_rows = context.primitives(
                    ROW_BEATS_DEFAULT, folded_total_beats, meter_map,
                )
                render_strip_png(events, folded_total_beats, song.bpm, ch,
                                 str(rhythm_png), title, meter_map=meter_map,
                                 primitives=folded_primitives,
                                 n_rows=folded_n_rows)
                cache.update('rhythm_png', rhythm_png_fp, [rhythm_png])
            except Exception as e:
                print(f'    PNG warn: {e}')
                stats['errors'].append(f'{did} rhythm PNG: {e}')
            render_timings['rhythm_png'] = time.perf_counter() - started
        cache.save()
        difficulty_timings = {**context.timings, **render_timings}
        stats['difficulties'][did] = {
            'level': ch.level,
            'notes': len(ch.notes),
            'timings': difficulty_timings,
        }
        if difficulty_timings:
            details = ', '.join(
                f'{name}={seconds:.3f}s'
                for name, seconds in difficulty_timings.items()
            )
            print(f'  [{song_id}] 计时: {details}')
    return stats


def print_summary(results):
    """打印逐曲难度音符数与总量；缺失谱面或解析失败的条目单独显示错误。"""
    print(f"\n{'=' * 72}")
    print(f"{'ID':<10} {'Title':<30} {'BSC':<6} {'ADV':<6} {'EXP':<6} {'MST':<6}")
    print(f"{'=' * 72}")
    total = 0
    for s in results:
        if s.get('error'):
            print(f"{s['song_id']:<10} ERROR: {s['error']}")
            continue
        cnts = {d: s['difficulties'][d]['notes'] for d in s['difficulties']}
        total += sum(cnts.values())
        print(f"{s['song_id']:<10} {s['title'][:28]:<30} "
              f"{cnts.get(2, 0):<6} {cnts.get(3, 0):<6} {cnts.get(4, 0):<6} {cnts.get(5, 0):<6}")
    print(f"{'=' * 72}")
    print(f"Total: {len(results)} songs, {total} notes")


def main():
    """
    主入口: 自动发现歌曲 → 逐个处理 → 打印汇总。
    用法:
      python visualize.py               # 处理脚本所在目录所有歌曲
      python visualize.py -i ./songs    # 指定歌曲根目录
      python visualize.py -d 11391      # 只处理指定曲目
      python visualize.py -f            # 强制覆盖已有输出
    """
    ap = argparse.ArgumentParser(description='maimai 节奏可视化 (Arcaea 风格)')
    ap.add_argument('-i', '--input', default=None, help='歌曲根目录')
    ap.add_argument('-d', '--dir', default=None, help='只处理指定曲目名')
    ap.add_argument('-diff', '--difficulty', type=int, default=None,
                    help='难度 ID；不指定则默认只处理 MASTER/Re:MASTER')
    ap.add_argument('-f', '--force', action='store_true', help='强制重新生成')
    args = ap.parse_args()

    base_dir = os.path.abspath(args.input) if args.input else str(PROJECT_ROOT)
    if not os.path.isdir(base_dir):
        print(f'错误: {base_dir} 不存在')
        sys.exit(1)

    songs = find_song_dirs(base_dir, args.dir)
    if not songs:
        print(f'在 {base_dir} 下未找到含 maidata.txt 的目录')
        return

    difficulty_label = (DIFFICULTY_NAMES.get(args.difficulty, args.difficulty)
                        if args.difficulty is not None else '默认 MASTER/Re:MASTER')
    print(f'发现 {len(songs)} 首歌曲, {difficulty_label}\n')
    results = []
    failures = 0
    for sd, sid in songs:
        print(f'  [{sid}] 处理中...', end=' ')
        try:
            if args.difficulty is not None:
                target_difficulties = [args.difficulty]
            else:
                target_difficulties = default_target_difficulties(parse_maidata(os.path.join(sd, 'maidata.txt')).charts)
            r = process_song(sd, sid, args.force, target_difficulties)
            results.append(r)
            if r.get('error') or r.get('errors'):
                failures += 1
            dl = ', '.join(DIFFICULTY_NAMES.get(d, str(d)) for d in sorted(r['difficulties']))
            print(f'✓ {r["title"]} ({dl})')
        except Exception as e:
            print(f'✗ {e}')
            results.append({'song_id': sid, 'error': str(e)})
            failures += 1
    if results:
        print_summary(results)
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
