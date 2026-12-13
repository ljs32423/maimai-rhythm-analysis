"""初始化、校验和应用每个难度独立保存的人工扫键头标记。

人工谱使用与 maidata 相同的时间语法，在音符组中追加 /S 表示扫键首键。
机器判断只用于第一次生成文件；后续按人工文件覆盖事件标记。本模块还
支持按拍号重排谱面行，并通过词法和实际解析结果检查重排前后的语义。
"""
from __future__ import annotations

import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from .difficulty import sweep_maidata_path
from .meter import MeterMap, MeterMeasure
from .simai_parser import (Note, NoteType, parse_inote, parse_maidata,
                           parse_maidata_content, time_to_beat)


# 与节奏事件合并的 5 毫秒窗口一致，额外余量只用于浮点边界比较。
EVENT_MATCH_TOLERANCE_SEC = 0.005 + 1e-9
# 字段必须从行首开始，以免误把谱面体中的文本当作 maidata 元数据。
_INOTE_FIELD_RE = re.compile(
    r'(^&inote_([1-7])=)(.*?)(?=^&|\Z)',
    re.MULTILINE | re.DOTALL,
)
# 合法扫键标记: "/S" 之后必须紧跟 , / 空白或字段/行尾，排除 Sx、Sb 之类
# 把非法后缀误当标记的情况（真正语义是"当前组在此处扫键起手"）。
_VALID_MARKER_RE = re.compile(r'/S(?=[,/\s]|$)')
# 疑似标记扫描: 前面不是字母数字、以 S 开头的 token；用于识别 /S1 这类
# 带了非法后缀的写法，仅收集警告供人工修正，不中断整个构建。
_MARKER_LIKE_RE = re.compile(r'(?<![A-Za-z0-9])S[^,\s/]*')
# 网格指令通用捕获: 任意 {...}（含 {N} 普通等分与 {#秒} 自由秒步长），
# 用于判断某逗号组内是否带步长声明以及识别空计时组。
_GRID_DIRECTIVE_RE = re.compile(r'\{([^{}]*)\}')
# 合法网格指令（词法比较时被忽略）：{N} 的 N 为带符号整数，或 # 后跟
# 支持科学计数法的秒数；形如 {abc} 的非法指令不在忽略之列，会被当作
# 有意义内容参与比较，避免重排悄悄吞掉手写的脏指令。
_VALID_GRID_DIRECTIVE_RE = re.compile(
    r'\{\s*(?:[+-]?\d+|#\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)'
    r'(?:[eE][+-]?\d+)?)\s*\}',
)
# 行首难度字段捕获: (^&(lv|des|inote)_([1-7])=)(正文→下一个行首字段)。
# 组1=完整字段头、组2=字段名(lv/des/inote)、组3=难度 1-7、组4=多行值。
_DIFFICULTY_FIELD_RE = re.compile(
    r'(^&(lv|des|inote)_([1-7])=)(.*?)(?=^&|\Z)',
    re.MULTILINE | re.DOTALL,
)
# 宽松行首扫描: 容忍行首 BOM 与空白，只探测"是否存在某难度字段"。
# 用于在投影后复核残留难度与源文件中的可疑字段，拒绝产生残缺文件。
_DIFFICULTY_FIELD_SCAN_RE = re.compile(
    r'^\ufeff?[ \t]*&(lv|des|inote)_([1-7])=',
    re.MULTILINE,
)
# 组尾的 /S 及其后空白块：重排需要向组内插入步长指令时，把指令插在
# /S 之前，避免生成 "/S{N}" 这类使标记不再贴合法分隔符的写法。
_TRAILING_MARKERS_RE = re.compile(r'((?:/S(?=[/\s]|$)[ \t]*)+)$')
# 重排判定"某拍位是否已在/应在小节线上"的容差（单位：四分拍）。
_REFLOW_EPSILON_BEATS = 1e-7
# 语义等价比较中秒字段（音符时间/时长、BPM 节点时刻）的绝对容差。
_STRUCTURE_TOLERANCE_SEC = 1e-7


@dataclass
class SweepApplyResult:
    """应用结果：文件路径、是否首次创建、是否偏离源谱及非致命警告。

    stale 只报告人工谱与源谱不等价，不会阻止按现有人工时间应用标记。
    """

    path: Path
    created: bool = False
    stale: bool = False
    warnings: list[str] = field(default_factory=list)


class SweepDifficultyMissingError(ValueError):
    """源 maidata 未包含所需难度；与字段存在但无法安全提取的错误区分。"""


def extract_sweep_difficulty(content: str, difficulty: int) -> str:
    """保留全局歌曲字段和目标难度字段，返回只含该难度的完整 maidata。

    目标 inote 必须恰好出现一次；额外扫描带 BOM/缩进的可疑字段，拒绝
    会漏删其他难度或漏读目标难度的输入，避免生成表面成功的不完整文件。
    """
    inote_fields = 0

    def select_field(match: re.Match) -> str:
        """保留目标难度的原字段，并累计其 inote 数量以检测缺失或重复。"""
        nonlocal inote_fields
        field_difficulty = int(match.group(3))
        if field_difficulty != difficulty:
            return ''
        if match.group(2) == 'inote':
            inote_fields += 1
        return match.group(0)

    result = _DIFFICULTY_FIELD_RE.sub(select_field, content)
    if inote_fields == 0:
        unprojectable_target = any(
            match.group(1) == 'inote'
            and int(match.group(2)) == difficulty
            for match in _DIFFICULTY_FIELD_SCAN_RE.finditer(content)
        )
        if unprojectable_target:
            raise ValueError(
                f'难度 {difficulty} 的 inote 字段存在，但无法安全投影',
            )
        raise SweepDifficultyMissingError(
            f'扫键谱面中没有难度 {difficulty} 的 inote 字段',
        )
    if inote_fields != 1:
        raise ValueError(
            f'扫键谱面应且仅应包含一个难度 {difficulty} 的 inote 字段，'
            f'实际为 {inote_fields} 个',
        )
    residual_difficulties = {
        int(match.group(2))
        for match in _DIFFICULTY_FIELD_SCAN_RE.finditer(result)
        if int(match.group(2)) != difficulty
    }
    if residual_difficulties:
        found = '、'.join(str(value) for value in sorted(residual_difficulties))
        raise ValueError(f'无法安全移除其他难度字段：{found}')
    return result


def _publish_new_sweep_file(path: Path, content: bytes) -> bool:
    """完整写入临时文件后原子发布；成功创建返回 True，目标已存在返回 False。

    临时文件与目标位于同一目录，硬链接创建不会覆盖并发生成的人工文件。
    无论成功或失败均清理临时入口，其他 I/O 异常交由调用方处理。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(
        prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent,
    )
    temporary = Path(name)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # 硬链接创建是原子的；目标已被其他进程创建时立即失败并保留对方文件。
            os.link(temporary, path)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _inote_groups_with_positions(
    inote: str,
    bpm: float,
) -> tuple[list[str], list[float], list[float], bool]:
    """返回有效逗号组、对应起始秒数、四分拍位，以及是否遇到终止 E。

    借正式解析器处理 BPM 和自由秒步长，避免另写时间推进逻辑。返回列表
    按解析顺序一一对应，E 之后未被解析的后缀不包含在有效组内。
    """
    flattened = inote.replace('\r', '').replace('\n', '')
    groups = flattened.split(',')
    # 每组前置临时标记，空组和包含终止 E 的组也能定位。移除已有 /S 后，
    # 每个已消费的组恰好贡献一个标记；末尾再补哨兵以区分“读完”和“被 E 截断”。
    probe = ','.join([
        *(f'S/{_VALID_MARKER_RE.sub("", group)}' for group in groups),
        'S',
    ])
    notes, timeline, _ = parse_inote(probe, bpm)
    markers = [note for note in notes if note.note_type == NoteType.SWEEP_MARKER]
    reached_sentinel = len(markers) == len(groups) + 1
    if len(markers) > len(groups) + 1:
        raise ValueError('无法建立扫键谱面的逗号时间轴')
    if not reached_sentinel and not markers:
        raise ValueError('无法定位扫键谱面的结束标记 E')
    consumed_count = len(groups) if reached_sentinel else len(markers)
    consumed = groups[:consumed_count]
    markers = markers[:consumed_count]
    times = [float(note.time_sec) for note in markers]
    beats = [time_to_beat(value, timeline) for value in times]
    return consumed, times, beats, not reached_sentinel


def _grid_states(groups: list[str]) -> tuple[list[tuple[int, float | None]],
                                              list[bool]]:
    """跟踪每组之后生效的 (等分数, 可选固定秒数)，并记录该组是否修改步长。

    {#秒数} 覆盖普通等分步长，后续 {N} 会清除覆盖；无法转换的指令忽略。
    两个返回列表与输入 groups 等长，用于重排插入临时步长后恢复原状态。
    """
    division = 4
    override: float | None = None
    states: list[tuple[int, float | None]] = []
    changes: list[bool] = []
    for group in groups:
        changed = False
        for match in _GRID_DIRECTIVE_RE.finditer(group):
            value = match.group(1).strip()
            if value.startswith('#'):
                try:
                    override = float(value[1:])
                    changed = True
                except ValueError:
                    pass
            else:
                try:
                    division = int(value)
                    override = None
                    changed = True
                except ValueError:
                    pass
        states.append((division, override))
        changes.append(changed)
    return states, changes


def _seconds_directive(seconds: float) -> str:
    """把秒数格式化为自由步长指令，保留足够精度以通过语义等价校验。"""
    return f'{{#{format(seconds, ".15g")}}}'


def _grid_state_directive(state: tuple[int, float | None]) -> str:
    """恢复原逗号网格：有秒数覆盖时优先写 {#秒数}，否则写 {N}。"""
    division, override = state
    if override is not None:
        return _seconds_directive(override)
    return f'{{{division}}}'


def _append_grid_directive(group: str, directive: str) -> str:
    """追加步长指令，并将尾部 /S 留在合法分隔位置，避免产生 /S{...}。"""
    trailing_markers = _TRAILING_MARKERS_RE.search(group)
    if trailing_markers is None:
        return group + directive
    return (
        group[:trailing_markers.start()]
        + directive
        + trailing_markers.group(1)
    )


def _is_empty_timing_group(group: str) -> bool:
    """判断组内是否只有步长指令和空白；BPM 指令、音符或 /S 均算有效内容。"""
    return not _GRID_DIRECTIVE_RE.sub('', group).strip()


def _is_boundary(value: float, boundaries: list[float]) -> bool:
    """在重排专用的拍位容差内判断某位置是否已有小节线。"""
    return any(abs(value - boundary) <= _REFLOW_EPSILON_BEATS
               for boundary in boundaries)


def _expand_meter_map(meter_map: MeterMap, total_beats: float) -> MeterMap:
    """按各区段拍号补出小节节点，并始终保留显式指定的重新对齐锚点。"""
    expanded: list[MeterMeasure] = []
    sections = meter_map.measures
    for index, section in enumerate(sections):
        end_beat = (
            sections[index + 1].start_beat
            if index + 1 < len(sections)
            else total_beats
        )
        expanded.append(section)
        cursor = section.end_beat
        while cursor < end_beat - _REFLOW_EPSILON_BEATS:
            expanded.append(MeterMeasure(
                cursor,
                section.signature,
                section.confidence,
                section.source,
            ))
            cursor += section.signature.measure_beats
    return MeterMap(expanded, meter_map.default)


def _reflow_inote(inote: str, bpm: float, meter_map: MeterMap,
                  newline: str) -> str:
    """根据真实拍号把一个 inote 按小节换行，保留结尾换行及 E 后缀。

    小节线落在较粗的逗号步长内部时，把该间隔拆成等价的 {#秒数} 空组，
    下一组再恢复原网格；原音符、BPM 变化和总时长不变。newline 由外层
    根据源文档选定，保证重排继续使用原有的主要换行风格。
    """
    trailing_match = re.search(r'((?:[ \t]*(?:\r\n|\r|\n))+)$', inote)
    trailing = trailing_match.group(1) if trailing_match else ''
    core = inote[:-len(trailing)] if trailing else inote
    flattened = core.replace('\r', '').replace('\n', '')
    all_groups = flattened.split(',')
    groups, times, beats, has_terminal_e = _inote_groups_with_positions(core, bpm)
    if not groups or not times:
        return inote
    ignored_suffix = all_groups[len(groups):]

    total_beats = beats[-1]
    expanded_meter = _expand_meter_map(meter_map, total_beats)
    boundaries = expanded_meter.boundaries(0.0, total_beats)
    states, grid_changes = _grid_states(groups)
    meaningful_indexes = [
        index for index, group in enumerate(groups[:-1])
        if not _is_empty_timing_group(group)
    ]
    last_meaningful_index = meaningful_indexes[-1] if meaningful_indexes else -1
    has_trailing_empty_padding = (
        has_terminal_e
        and last_meaningful_index >= 0
        and last_meaningful_index < len(groups) - 2
    )
    prefixes = [''] * len(groups)
    lines: list[str] = []
    current = ''

    # 主循环按"相邻逗号组构成的时间片"逐个处理：若该片内部夹着小节线
    # (internal 非空)，就把这一个时间片按时间比例拆成若干 {#秒} 自由步长
    # 段，使小节线恰落在段边界；否则原样保留该组并换行输出。
    for index in range(len(groups) - 1):
        group = prefixes[index] + groups[index]
        start_beat, end_beat = beats[index], beats[index + 1]
        start_time, end_time = times[index], times[index + 1]
        internal = [
            boundary for boundary in boundaries
            if (boundary > start_beat + _REFLOW_EPSILON_BEATS
                and boundary < end_beat - _REFLOW_EPSILON_BEATS)
        ]

        # 尾部没有待定位的音符或扫键标记时保留原网格，不为静音中的小节线
        # 添加自由秒数指令，例如曲尾的 {1}1b/2,,E 仍便于人工编辑。
        if has_trailing_empty_padding and index >= last_meaningful_index:
            internal = []

        if internal:
            beat_span = end_beat - start_beat
            time_span = end_time - start_time
            if beat_span <= _REFLOW_EPSILON_BEATS or time_span <= 0:
                raise ValueError(
                    f'小节边界无法切分：beat {internal[0]:g} 位于 '
                    f'{start_beat:g}..{end_beat:g}',
                )
            # 单个逗号间隔内没有新的 BPM 指令，拍位比例等于时间比例。
            points = [start_beat, *internal, end_beat]
            durations = [
                time_span * (right - left) / beat_span
                for left, right in zip(points, points[1:])
            ]
            current += _append_grid_directive(
                group, _seconds_directive(durations[0]),
            ) + ','
            lines.append(current)
            current = ''
            for duration in durations[1:-1]:
                lines.append(_seconds_directive(duration) + ',')
            current = _seconds_directive(durations[-1]) + ','

            next_group_is_end = has_terminal_e and index + 1 == len(groups) - 1
            # 下一组自己声明步长时让该声明生效；否则恢复拆分前的原始网格。
            if not next_group_is_end and not grid_changes[index + 1]:
                prefixes[index + 1] = _grid_state_directive(states[index])
        else:
            current += group + ','

        if _is_boundary(end_beat, boundaries):
            lines.append(current)
            current = ''

    last_group = prefixes[-1] + groups[-1]
    if ignored_suffix:
        last_group += ',' + ','.join(ignored_suffix)
    if has_terminal_e:
        if current:
            lines.append(current)
        lines.append(last_group)
    else:
        current += last_group
        if current:
            lines.append(current)
    return newline.join(lines) + trailing


def reflow_sweep_maidata(
    content: str,
    bpm: float,
    meter_maps: Mapping[int, MeterMap],
) -> str:
    """用各难度自己的拍号重排 inote；未提供映射的难度默认按 4/4 处理。"""
    newline = '\r\n' if '\r\n' in content else '\n'

    def reflow_field(match: re.Match) -> str:
        """保留字段头，仅把该难度的谱面体交给对应拍号映射重排。"""
        difficulty = int(match.group(2))
        meter_map = meter_maps.get(difficulty, MeterMap(default='4/4'))
        return match.group(1) + _reflow_inote(
            match.group(3), bpm, meter_map, newline,
        )

    return _INOTE_FIELD_RE.sub(reflow_field, content)


def _maidata_skeleton(content: str) -> tuple[str, list[tuple[int, str]]]:
    """将非谱面文本与按原顺序收集的 inote 分开，统一换行后供严格比较。"""
    fields: list[tuple[int, str]] = []

    def replace_field(match: re.Match) -> str:
        """以难度占位符替代谱面体，同时按原顺序收集待比较内容。"""
        difficulty = int(match.group(2))
        fields.append((difficulty, match.group(3)))
        return f'{match.group(1)}<INOTE_{difficulty}>'

    skeleton = _INOTE_FIELD_RE.sub(replace_field, content)
    return skeleton.replace('\r\n', '\n').replace('\r', '\n'), fields


def _inote_lexical_key(inote: str) -> str:
    """忽略标记、合法步长指令、逗号和空白，保留必须一致的音符词法内容。

    这里只做第一层筛查；被忽略的步长变更仍须通过后续实际音符时间校验。
    """
    value = _VALID_MARKER_RE.sub('', inote)
    value = _VALID_GRID_DIRECTIVE_RE.sub('', value)
    value = value.replace(',', '')
    return re.sub(r'\s+', '', value)


def _notes_match(left: list[Note], right: list[Note]) -> bool:
    """逐个比较音符属性，并以秒级绝对容差比较起始时间和持续时间。"""
    if len(left) != len(right):
        return False
    for a, b in zip(left, right):
        if (a.note_type != b.note_type or a.button != b.button
                or a.end_button != b.end_button or a.extra != b.extra):
            return False
        if not math.isclose(a.time_sec, b.time_sec, rel_tol=0.0,
                            abs_tol=_STRUCTURE_TOLERANCE_SEC):
            return False
        if not math.isclose(a.duration_sec, b.duration_sec, rel_tol=0.0,
                            abs_tol=_STRUCTURE_TOLERANCE_SEC):
            return False
    return True


def _timelines_match(left: list[tuple[float, float]],
                     right: list[tuple[float, float]]) -> bool:
    """要求 BPM 值与节点数量完全相同，仅节点时间允许极小的秒数误差。"""
    if len(left) != len(right):
        return False
    return all(
        left_bpm == right_bpm
        and math.isclose(left_time, right_time, rel_tol=0.0,
                         abs_tol=_STRUCTURE_TOLERANCE_SEC)
        for (left_time, left_bpm), (right_time, right_bpm)
        in zip(left, right)
    )


def sweep_maidata_semantically_equal(left: str, right: str) -> bool:
    """判断两个 maidata 是否仅存在 /S 和等价小节排版差异。

    先比歌曲头部、难度顺序和音符词法，再比较解析后的音符、初始等分数、
    BPM 时间线与结束时刻。任一步失败或解析异常都返回 False，不能只凭
    忽略空白后的文本或音符数量相同就认定人工谱仍与源谱一致。
    """
    left_skeleton, left_fields = _maidata_skeleton(left)
    right_skeleton, right_fields = _maidata_skeleton(right)
    if left_skeleton != right_skeleton:
        return False
    if [item[0] for item in left_fields] != [item[0] for item in right_fields]:
        return False
    try:
        left_bpm = parse_maidata_content(left).bpm
        right_bpm = parse_maidata_content(right).bpm
        if left_bpm != right_bpm:
            return False
        for (_, left_inote), (_, right_inote) in zip(left_fields, right_fields):
            if _inote_lexical_key(left_inote) != _inote_lexical_key(right_inote):
                return False
            left_clean = _VALID_MARKER_RE.sub('', left_inote)
            right_clean = _VALID_MARKER_RE.sub('', right_inote)
            left_notes, left_timeline, left_init = parse_inote(left_clean, left_bpm)
            right_notes, right_timeline, right_init = parse_inote(right_clean, right_bpm)
            if left_init != right_init:
                return False
            if not _notes_match(left_notes, right_notes):
                return False
            if not _timelines_match(left_timeline, right_timeline):
                return False
            _, left_times, _, left_has_end = _inote_groups_with_positions(
                left_clean, left_bpm,
            )
            _, right_times, _, right_has_end = _inote_groups_with_positions(
                right_clean, right_bpm,
            )
            if left_has_end != right_has_end:
                return False
            left_end = left_times[-1] if left_times else 0.0
            right_end = right_times[-1] if right_times else 0.0
            if not math.isclose(left_end, right_end, rel_tol=0.0,
                                abs_tol=_STRUCTURE_TOLERANCE_SEC):
                return False
    except Exception:
        return False
    return True


def _append_marker(group: str) -> str:
    """在一个逗号音符组末尾插入 /S，同时保留原换行和空白。"""
    trailing_start = len(group.rstrip())
    core = group[:trailing_start]
    trailing = group[trailing_start:]
    separator = '' if core.endswith('/') else '/'
    return f'{core}{separator}S{trailing}'


def _annotate_inote(inote: str, bpm: float,
                    sweep_times: Iterable[float]) -> str:
    """把机器识别到的时间映射回原始逗号组，并加入 /S。"""
    targets = [float(value) for value in sweep_times]
    if not targets:
        return inote

    groups = inote.split(',')
    # 给每个逗号组临时加标记，再交给正式解析器计算其准确时间。这样 BPM、
    # {N}、{#sec} 与反引号等规则只保留一套实现。
    probe = ','.join(_append_marker(group) for group in groups)
    notes, _, _ = parse_inote(probe, bpm)
    group_markers = [
        note for note in notes if note.note_type == NoteType.SWEEP_MARKER
    ]

    marked_groups: set[int] = set()
    for target in targets:
        if not group_markers:
            break
        index = min(
            range(len(group_markers)),
            key=lambda pos: abs(group_markers[pos].time_sec - target),
        )
        if abs(group_markers[index].time_sec - target) <= EVENT_MATCH_TOLERANCE_SEC:
            # 结束标记 E 会让解析器停止，因此有效 marker 与前面的 group 顺序一一对应。
            marked_groups.add(index)

    return ','.join(
        _append_marker(group) if index in marked_groups else group
        for index, group in enumerate(groups)
    )


def _seed_sweep_markers(content: str, bpm: float,
                        sweep_times_by_difficulty: Mapping[int, Iterable[float]]) -> str:
    """按难度向对应 inote 注入机器识别的扫键时间，保留其他字段。"""
    def annotate_field(match: re.Match) -> str:
        """将难度 ID 映射到机器扫键秒数；无记录的难度保持原文。"""
        difficulty = int(match.group(2))
        return match.group(1) + _annotate_inote(
            match.group(3), bpm, sweep_times_by_difficulty.get(difficulty, ()),
        )

    return _INOTE_FIELD_RE.sub(annotate_field, content)


def ensure_sweep_maidata(
    song_dir: str | Path,
    difficulty: int,
    sweep_times: Iterable[float] | None = None,
) -> tuple[Path, bool]:
    """确保目标难度人工谱存在，返回 (路径, 本次是否创建)。

    已有文件立即返回；首次从 maidata 提取唯一难度，并可用 sweep_times
    中的秒数填入初始 /S。发布前再次解析验证难度集合，避免混入其他谱面。
    """
    song_root = Path(song_dir)
    source = song_root / 'maidata.txt'
    output = sweep_maidata_path(song_root, difficulty)
    if output.is_file():
        return output, False
    if not source.is_file():
        raise FileNotFoundError(f'Missing maidata.txt: {song_root}')

    source_content = source.read_bytes().decode('utf-8')
    selected = extract_sweep_difficulty(source_content, difficulty)
    if sweep_times is not None:
        bpm = parse_maidata_content(selected).bpm
        selected = _seed_sweep_markers(
            selected, bpm, {difficulty: sweep_times},
        )

    parsed = parse_maidata_content(selected)
    if set(parsed.charts) != {difficulty}:
        found = '、'.join(str(value) for value in sorted(parsed.charts)) or '无'
        raise ValueError(
            f'迁移后的扫键文件必须只包含难度 {difficulty}，当前包含：{found}',
        )

    # 按原始 UTF-8 字节发布，避免改变 LF/CRLF 与 UTF-8 BOM。
    created = _publish_new_sweep_file(output, selected.encode('utf-8'))
    return output, created


def strip_sweep_markers(content: str) -> str:
    """移除 inote 字段里的 /S，供人工谱与源谱结构比较。"""
    def clean_field(match: re.Match) -> str:
        """只从谱面体去除合法 /S，不触碰歌曲头部和其他字段。"""
        return match.group(1) + _VALID_MARKER_RE.sub('', match.group(3))

    return _INOTE_FIELD_RE.sub(clean_field, content)


def _malformed_marker_warnings(content: str) -> list[str]:
    """收集形似 S 但带非法后缀的标记提示，供人工修正而非中断整个构建。"""
    warnings: list[str] = []
    for field_match in _INOTE_FIELD_RE.finditer(content):
        difficulty = field_match.group(2)
        for marker_match in _MARKER_LIKE_RE.finditer(field_match.group(3)):
            token = marker_match.group(0)
            if token != 'S':
                warnings.append(
                    f'难度 {difficulty} 存在无效扫键标记 {token!r}；请使用 /S',
                )
    return warnings


def _load_markers(path: Path, difficulty: int) -> tuple[list[float], list[str]]:
    """解析人工文件，返回该难度标记的秒数列表和可展示的诊断信息。"""
    content = path.read_text(encoding='utf-8')
    warnings = _malformed_marker_warnings(content)
    try:
        song = parse_maidata(str(path))
    except Exception as exc:
        return [], warnings + [f'无法解析 {path.name}: {exc}']
    chart = song.charts.get(difficulty)
    if chart is None:
        return [], warnings + [f'{path.name} 中没有难度 {difficulty}']
    markers = [
        float(note.time_sec)
        for note in chart.notes
        if note.note_type == NoteType.SWEEP_MARKER
    ]
    return markers, warnings


def _nearest_event_index(events: list[dict], time_sec: float) -> int | None:
    """寻找 5 毫秒容差内最近的事件；等距时取列表中靠前的一项。"""
    if not events:
        return None
    index = min(range(len(events)), key=lambda pos: abs(float(events[pos]['time']) - time_sec))
    if abs(float(events[index]['time']) - time_sec) <= EVENT_MATCH_TOLERANCE_SEC:
        return index
    return None


def apply_sweep_maidata(events: list[dict], song_dir: str | Path,
                         difficulty: int) -> SweepApplyResult:
    """以该难度人工 /S 文件为准，原地改写 events 的 is_sweep_start。

    首次创建时以现有机器标记初始化文件，随后先清空全部事件标记再应用
    人工时间。重复 /S 合并，找不到匹配事件的标记忽略并报警；源谱已变化
    只设置 stale 和警告，仍保留人工文件并按当前事件的时间尝试匹配。
    """
    song_root = Path(song_dir)
    machine_times = [
        float(event['time']) for event in events if event.get('is_sweep_start')
    ]
    path, created = ensure_sweep_maidata(
        song_root, difficulty, machine_times,
    )
    result = SweepApplyResult(path=path, created=created)

    # 人工文件是唯一真值；机器结果只用于文件首次创建时的初始填充。
    for event in events:
        event['is_sweep_start'] = False

    source_content = extract_sweep_difficulty(
        (song_root / 'maidata.txt').read_text(encoding='utf-8'),
        difficulty,
    )
    marker_content = path.read_text(encoding='utf-8')
    result.stale = not sweep_maidata_semantically_equal(
        marker_content, source_content,
    )
    if result.stale:
        result.warnings.append(
            f'{path.name} 除 /S 和等价小节排版外已与 maidata.txt 不一致；'
            '保留人工文件并按现有拍位应用',
        )

    markers, parse_warnings = _load_markers(path, difficulty)
    result.warnings.extend(parse_warnings)
    matched_indexes: list[int] = []
    for marker_time in markers:
        event_index = _nearest_event_index(events, marker_time)
        if event_index is None:
            result.warnings.append(
                f'难度 {difficulty} 的 /S（{marker_time:.6f}s）没有对应音符事件，已忽略',
            )
            continue
        matched_indexes.append(event_index)

    for event_index, count in sorted(Counter(matched_indexes).items()):
        if count > 1:
            result.warnings.append(
                f'难度 {difficulty} 的 {events[event_index]["time"]:.6f}s 存在重复 /S；按一个标记处理',
            )
        events[event_index]['is_sweep_start'] = True
    return result
