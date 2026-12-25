"""在一行谱面的白底区排版时值。这里只改变文字，横坐标始终取自落键。"""
from __future__ import annotations

from itertools import groupby, pairwise
from typing import NamedTuple


MIN_LABEL_SIZE = 7.0
LABEL_CHAR_WIDTH = .64  # 黑体数字约半个 em，估宽时也预留字间留白。
_GLYPH_WIDTH = .56  # 比估宽略窄，为回退字体和抗锯齿保留间隙。


class ValueLabel(NamedTuple):
    x: float
    text: str
    style: tuple[str, str, str]
    size: float

    def primitive(self, y: float, size: float, width: float | None = None) -> tuple:
        """在原有文字原语末尾附加最大字宽，所有后端共用同一份限制。"""
        color, weight, style = self.style
        if width is None:
            width = len(self.text) * size * _GLYPH_WIDTH
        return ('text', self.x, y, self.text, color, size, weight, style, 'middle', width)


def _fits(a: ValueLabel, b: ValueLabel) -> bool:
    """相邻字形能否在保留最小字号和留白的前提下放下。"""
    required = LABEL_CHAR_WIDTH * MIN_LABEL_SIZE * (len(a.text) + len(b.text)) / 2
    return b.x - a.x + 1e-6 >= required


def _lane(labels, y, size):
    """按相邻文字的长度比例分配可用宽度。混合时值再密也不能丢字或挪动起点。"""
    widths = [len(item.text) * size * _GLYPH_WIDTH for item in labels]
    for i, (a, b) in enumerate(pairwise(labels)):
        # 两个半宽合计最多占间距的 7/8。
        per_char = 1.75 * (b.x - a.x) / max(1, len(a.text) + len(b.text))
        widths[i] = min(widths[i], per_char * len(a.text))
        widths[i + 1] = min(widths[i + 1], per_char * len(b.text))
    for item, width in zip(labels, widths):
        primitive = item.primitive(y, size, width)
        yield primitive


def _stagger(labels, top, height):
    size = min(MIN_LABEL_SIZE, height * .60)
    for row in (0, 1):
        yield from _lane(labels[row::2], top + height * (.25 + .5 * row), size)


def _repeat_marks(groups, top, height):
    """次数对准组内的键。括线只在不碰本组和相邻组次数时绘制。"""
    size = min(5., height)
    y = top + height / 2
    counts = [ValueLabel(group[len(group) // 2].x, f'×{len(group)}', group[0].style, size)
              for group in groups]
    yield from _lane(counts, y, size)
    half = [len(c.text) * size * _GLYPH_WIDTH / 2 for c in counts]
    for i, (group, count) in enumerate(zip(groups, counts)):
        left, right = group[0].x, group[-1].x
        if min(count.x - left, right - count.x) < half[i] + 1.5:
            continue
        if i and left - counts[i - 1].x < half[i - 1] + .5:
            continue
        if i + 1 < len(counts) and counts[i + 1].x - right < half[i + 1] + .5:
            continue
        for x, direction in ((left, 1), (right, -1)):
            yield ('line', x, top + .4, x, y + .2, count.style[0], .4)
            # 长串也能从首键顺着括线读到次数，数字两侧留白。
            end = count.x - direction * (half[i] + .7)
            yield ('line', x, y, end, y, count.style[0], .4)


def _dense_labels(labels, top, height):
    # 一对相邻文字撞在一起，不代表需要合并。先检查隔一个键的实际距离。
    if all(_fits(a, b) for a, b in zip(labels, labels[2:])):
        yield from _stagger(labels, top, height)
        return

    # 按到下一键的显示时值分组，不能按圆点颜色或最近间隔分组。
    values, groups = [], []
    for text, run in groupby(labels, key=lambda item: item.text):
        group = list(run)
        if len(group) == 1 or text in ('', '-'):
            values.extend(group)
            continue
        values.append(group[0])
        groups.append(group)

    if not groups:
        yield from _stagger(values, top, height)
    elif all(_fits(a, b) for a, b in pairwise(values)):
        yield from _repeat_marks(groups, top, 5)
        yield from _lane(values, top + (height + 5) / 2, MIN_LABEL_SIZE)
    else:
        # 如 128、128、128 后面紧跟 128/61，次数下方仍需错排，保留完整分数。
        yield from _repeat_marks(groups, top, 4.5)
        yield from _stagger(values, top + 4.5, height - 4.5)


def label_primitives(labels: list[ValueLabel], top: float, height: float):
    """只对最小字号下仍相撞的连续区域换行，孤立标签保持原有位置和字号。"""
    # 长分数可能越过相邻的短标签。按落键顺序合并整个相交范围，每段至多出栈一次。
    spans = []
    for start, item in enumerate(labels):
        half = max(LABEL_CHAR_WIDTH * MIN_LABEL_SIZE, _GLYPH_WIDTH * item.size) * len(item.text) / 2
        left, right = item.x - half, item.x + half
        while spans and left < spans[-1][1] - 1e-6:
            prev_left, prev_right, start = spans.pop()
            left, right = min(left, prev_left), max(right, prev_right)
        spans.append((left, right, start))

    for i, (_, _, start) in enumerate(spans):
        end = spans[i + 1][2] if i + 1 < len(spans) else len(labels)
        if end == start + 1:
            item = labels[start]
            yield item.primitive(top + height / 2, item.size)
        else:
            # 同时保持 SVG 的阅读顺序和桌面版的绘制顺序。
            yield from sorted(_dense_labels(labels[start:end], top, height), key=lambda p: p[1])
