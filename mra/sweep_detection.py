"""按外圈按键的移动方向识别扫键起点，人工修正在计算后由 sweeps 叠加。"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations, pairwise

from .simai_parser import NoteType

_MAX_STEP = 4 / 16  # 十六分或更密，单位为四分拍
_PACKED_STEP_SEC = 0.100  # 相邻两键同拍挤在一组三击末尾时，要求实际间隔也足够短
_ANCHORED_STEP_SEC = 0.125  # 有另一手或相邻乐句佐证的独立三击
_EPS = 1e-6


@dataclass(frozen=True, slots=True)
class _Path:
    """某只手在当前节奏点的键位和方向。可沿 8/1 边界前进或后退。"""

    key: int
    direction: int

    def at(self, steps: int) -> int:
        return (self.key - 1 + steps * self.direction) % 8 + 1

    def advance(self, steps: int = 1) -> _Path:
        return _Path(self.at(steps), self.direction)

    def reverse(self) -> _Path:
        return _Path(self.key, -self.direction)


def _buttons(event) -> frozenset[int]:
    """星头算一次点击，滑条路径和触摸区不提供外键。"""
    return frozenset(n.button for n in event["notes"]
                     if n.note_type != NoteType.SLIDE and 1 <= n.button <= 8)


def _has_hold(event, key: int) -> bool:
    return any(n.button == key and n.note_type == NoteType.HOLD for n in event["notes"])


def _has_star(event, key: int) -> bool:
    return any(n.button == key and n.is_star and n.note_type != NoteType.SLIDE
               for n in event["notes"])


def _fast_steps(events, limit: float) -> bool:
    """拍距相同的三击也可能跨越变速点，两个实际间隔都要足够短。"""
    return all(b["time"] - a["time"] <= limit + _EPS for a, b in pairwise(events))


def _accent(event, key: int) -> tuple[bool, bool]:
    notes = [n for n in event["notes"] if n.button == key and n.note_type != NoteType.SLIDE]
    return any(n.is_ex for n in notes), any(n.is_break for n in notes)


def _triples(a, b, c) -> set[_Path]:
    """一只手连续经过三个节奏点的所有走法，允许各点上另有按键。"""
    return {_Path(k, d) for k in a for d in (1, -1)
            if (k - 1 + d) % 8 + 1 in b and (k - 1 + 2 * d) % 8 + 1 in c}


def _hold_crossing(events, i: int) -> set[_Path]:
    """2/8h,1,,7,6。在空位上另一只手仍按住 8，允许 2→1→7→6 连成一次扫动。"""
    if i < 0 or i + 3 >= len(events):
        return set()
    first, second, third, fourth = events[i:i + 4]
    step = second["beat"] - first["beat"]
    if (not _EPS < step <= _MAX_STEP + _EPS
            or abs(third["beat"] - second["beat"] - 2 * step) > _EPS
            or abs(fourth["beat"] - third["beat"] - step) > _EPS):
        return set()
    a, b, c, d = map(_buttons, (first, second, third, fourth))
    if len(a) != 2 or len(b) != 1 or len(c) != 1:
        return set()
    missing_time = (second["time"] + third["time"]) / 2
    held = {n.button for n in first["notes"] if n.note_type == NoteType.HOLD
            and n.time_sec + n.duration_sec + _EPS >= missing_time}
    return {p for p in _triples(a - held, b, held) if p.at(3) in c and p.at(4) in d}


def _two_hands(a, b, c, paths) -> set[_Path]:
    """两手可以分叉或合流。相邻双押原地重复时不能交换两手凑出移动。"""
    if len(b) != 2 or len(a) > 3 or len(c) > 2 or a == b or b == c:
        return set()
    result = set()
    for left, right in combinations(paths, 2):
        if (left.at(1) != right.at(1)
                and (len(a) == 1 or left.key != right.key)
                and (len(c) == 1 or left.at(2) != right.at(2))):
            result.update((left, right))
    return result


class _Run:
    """同一密集片段中，先确认各手的路径，再沿键位传递已有的扫动。"""

    def __init__(self, chart, start, end):
        events = chart[start:end]
        self.events = events
        self.before = chart[max(0, start - 4):start]
        self.after = chart[end:end + 4]
        self.keys = [_buttons(e) for e in events]
        self.gaps = [b["beat"] - a["beat"] for a, b in pairwise(events)]
        # 短 HOLD 可以参与交接三扫，持续到第三击的长按才固定在原键。
        # 变速段按实际落键时间判断，片段末尾缺少第三击时沿用最后一步的间隔。
        self.held = []
        for i, (a, b) in enumerate(pairwise(events)):
            third = events[i + 2]["time"] if i + 2 < len(events) else 2 * b["time"] - a["time"]
            self.held.append({n.button for n in a["notes"] if n.note_type == NoteType.HOLD
                              and n.time_sec + n.duration_sec + _EPS >= third})
        moving = [buttons - held if held else buttons
                  for buttons, held in zip(self.keys, self.held)]
        self.paths = [_triples(a, b, c)
                      for a, b, c in zip(moving, moving[1:], self.keys[2:])]
        self.both = [_two_hands(*self.keys[i:i + 3], paths)
                     for i, paths in enumerate(self.paths)]
        self.heads: list[set[_Path]] = [set() for _ in self.keys]
        self.exchanges: set[int] = set()

    def even(self, i: int) -> bool:
        return abs(self.gaps[i] - self.gaps[i + 1]) <= _EPS

    def trill(self, end: int) -> bool:
        """ABAB 的最后一对不能借给后续三扫。前一对已经成扫时除外。"""
        if end < 3:
            return False
        a, b, c, d = self.keys[end - 3:end + 1]
        if (a != c or b != d or len(a) != 1 or len(b) != 1
                or (next(iter(a)) - next(iter(b))) % 8 not in (1, 7)):
            return False
        if end >= 4 and self.paths[end - 4]:
            return False
        # 4,5,4b 后从 4b 开始的 32 分扫，不能误推到下一键 5。
        return self.gaps[end - 1] + _EPS >= self.gaps[end - 2]

    def alternating(self, i: int, path: _Path) -> bool:
        """排除轴键交互、对称双押收尾及从慢点击进入的交互。"""
        first, middle, last = self.keys[i:i + 3]
        # 2/5,{32}3,4,3,4 中 3 和 4 交替，不能借较慢的 2 补成三扫。
        if (i + 3 < len(self.keys) and self.keys[i + 3] == middle
                and self.gaps[i] + _EPS >= 1.5 * self.gaps[i + 1] and self.even(i + 1)):
            return True
        if not i or self.keys[i - 1] != self.keys[i + 1]:
            return False
        # 3,7,4,7,5,7,6,7,8 中的 7 始终由同一只手点。末三键跨过轴键，
        # 只有继续到第四键或节奏改变时，才可能脱离交互起扫。
        if (i >= 4 and len(first) == len(last) == 1
                and self.keys[i - 3] == middle
                and self.keys[i - 2] == {path.at(-1)} and self.keys[i - 4] == {path.at(-2)}
                and (i + 3 == len(self.keys) or path.at(3) not in self.keys[i + 3])
                and all(self.even(j) for j in range(i - 4, i + 1))):
            return True
        # 3,4,2/5,4,3 是两手分开再收回。3,4,3,2,3,4,3,2 的末三键仍在交替。
        # 若已经沿这条路扫来，turns 会保留真折返。
        if (i >= 2 and self.keys[i - 2] == last and self.even(i - 2) and self.even(i - 1)
                and self.even(i) and (i + 3 == len(self.keys) or path.at(3) not in self.keys[i + 3])):
            if path.at(3) in first:
                return True
            if len(first) == 1 and i >= 3 and self.keys[i - 3] == middle and self.even(i - 3):
                return True
        if i + 3 == len(self.keys):
            return False
        # 6,5,6,7,6 和 6,5,6,7,6/8 中间的 5,6,7。
        after = self.keys[i + 3]
        return (middle == after or (len(after) == 2 and len(first) == 1
                                    and bool((middle | first) & after)))

    def handoffs(self) -> None:
        """1,2,3/7,6,2/5 中上一手收于 3，下一手同拍从 7 起扫。"""
        for j in range(2, len(self.paths)):
            chord = self.keys[j]
            if len(chord) != 2 or not self.paths[j - 2] or not self.paths[j]:
                continue
            a, b = chord
            if ((a - b) % 8 in (1, 7)
                    or not self.even(j - 2) or not self.even(j)
                    or len(self.keys[j - 1]) != 1 or len(self.keys[j + 1]) != 1
                    or self.keys[j - 1] == self.keys[j + 1] or self.trill(j - 1)
                    or len(self.keys[j - 2]) > 2 or len(self.keys[j + 2]) > 2):
                continue
            for incoming in self.paths[j - 2]:
                for outgoing in self.paths[j]:
                    if incoming.at(2) != outgoing.key:
                        self.exchanges.add(j)
                        self.heads[j - 2].add(incoming)
                        self.heads[j].add(outgoing)

    def adjacent_handoffs(self) -> None:
        """1,2,3,4/5,6,7 中 4 和 5 可以由两只手交接，也可以由同一手一路扫过。

        仅在整组连续重打，或高速两段四扫以另一组双押收尾时拆分。
        """
        blocks = {}
        for j in range(3, len(self.keys) - 2):
            if (len(self.keys[j]) != 2 or not self.paths[j - 3] or not self.paths[j]
                    or len(self.keys[j - 3]) > 2
                    or any(len(self.keys[j + t]) != 1 for t in (-2, -1, 1, 2))
                    or not all(self.even(t) for t in range(j - 3, j + 1))):
                continue
            for p in self.paths[j - 3]:
                if (self.keys[j] != {p.at(3), p.at(4)} or p.advance(4) not in self.paths[j]
                        or (j >= 4 and p.at(-1) in self.keys[j - 4] and self.even(j - 4))):
                    continue
                previous = blocks.get(j - 6)
                head = self.keys[j - 3]
                # 中间一拍必须真的重落或已经确认换手。连续的 4/5、1/8、4/5
                # 若都能沿同一方向通过，就仍是一整圈。
                if (previous and self.even(j - 5) and self.even(j - 4)
                        and ((len(head) == 1 and previous == p)
                             or (j - 3 in self.exchanges and previous.direction == p.direction))):
                    self.exchanges.update((j - 6, j))
                elif (len(head) == 1 and self.gaps[j] <= 4 / 24 + _EPS
                      and j + 3 < len(self.keys) and self.even(j + 1)
                      and len(self.keys[j + 3]) == 2 and p.at(7) in self.keys[j + 3]
                      and not self.keys[j + 3] & {p.key, p.at(6)}):
                    self.exchanges.add(j)
                if len(head) == 1:
                    blocks[j] = p

    def mirrored_pairs(self, single: list[int]) -> None:
        """只在双手以同一节奏交替、对称且连续换位时承认成组二扫。

        例如 87 12 | 87 12 | 76 23 | 76 23 | 65 34。每组四键互异，
        两手的起键之和不变，且至少同向换位两次。孤立两键和原地交互不算。
        """
        if len(self.keys) < 12:
            return
        # 每种四键分组只向前读一次，长时间原地重复也无需从每一拍重查。
        for offset in range(4):
            start = offset
            written = offset
            axis = delta = shift = changes = 0
            for i in range(offset, len(single) - 3, 4):
                a, b, c, d = single[i:i + 4]
                step = (b - a) % 8
                if (not all((a, b, c, d)) or len({a, b, c, d}) != 4
                        or step not in (1, 7) or (c - d) % 8 != step
                        or not self.even(i) or not self.even(i + 1)
                        or self.held[i] or self.held[i + 2]):
                    start = i + 4
                    continue
                move = (a - single[i - 4]) % 8 if i > start else 0
                if (i == start or (a + c) % 8 != axis or step != delta
                        or not self.even(i - 2) or not self.even(i - 1)
                        or move not in (0, 1, 7) or (move and shift and move != shift)):
                    start = written = i
                    axis, delta = (a + c) % 8, step
                    shift = changes = 0
                    continue
                if move:
                    shift = move
                    changes += 1
                if changes >= 2:
                    direction = 1 if delta == 1 else -1
                    for j in range(written, i + 1, 4):
                        self.heads[j].add(_Path(single[j], direction))
                        self.heads[j + 2].add(_Path(single[j + 2], -direction))
                    written = i + 4

    def rotating_pairs(self, single: list[int]) -> None:
        """81 67 45 23 81。每组顺扫两键，下一组逆向移两格，走完一圈后还要重复。"""
        for i in range(len(single) - 9):
            k = single[i]
            if not k or not single[i + 1] or k != single[i + 8]:
                continue
            delta = (single[i + 1] - k) % 8
            if delta not in (1, 7):
                continue
            p = _Path(k, 1 if delta == 1 else -1)
            if not all(single[i + j] == p.at(-j) and single[i + j + 1] == p.at(1 - j)
                       and not self.held[i + j] for j in range(0, 10, 2)):
                continue
            if all(self.even(j) for j in range(i, i + 8)):
                for j in range(0, 10, 2):
                    self.heads[i + j].add(p.advance(-j))

    def shifting_triples(self) -> None:
        """7,6,5 | 6,5,4 | 5,4,3。三组同向且逐组移一键，组间要重新落手。"""
        for i in range(len(self.keys) - 8):
            if not self.paths[i] or not self.paths[i + 3] or not self.paths[i + 6]:
                continue
            if any(len(b) != 1 for b in self.keys[i:i + 9]) or not all(
                    self.even(j) for j in range(i, i + 7)):
                continue
            for p in self.paths[i]:
                if p.advance() in self.paths[i + 3] and p.advance(2) in self.paths[i + 6]:
                    for j in range(3):
                        self.heads[i + j * 3].add(p.advance(j))

    def adjacent_phrase(self, path: _Path, other: int) -> bool:
        """相隔半拍的两组三扫，前后换手或互为镜像。"""
        for nearby, before in ((self.before, True), (self.after, False)):
            # 对面也必须是独立的一组三击，不能截取 8,1,8,1,2/7 的末三拍。
            if len(nearby) == 4:
                edge = nearby[:2] if before else nearby[-2:]
                if edge[1]["beat"] - edge[0]["beat"] <= _MAX_STEP + _EPS:
                    continue
            phrase = nearby[-3:] if before else nearby[:3]
            if len(phrase) != 3:
                continue
            gap = (self.events[0]["beat"] - phrase[-1]["beat"] if before
                   else phrase[0]["beat"] - self.events[-1]["beat"])
            if (gap > 0.5 + _EPS or any(abs(b["beat"] - a["beat"] - self.gaps[0]) > _EPS
                                       for a, b in pairwise(phrase))):
                continue
            a, b, c = map(_buttons, phrase)
            if len(a) != 1 or len(b) != 1 or len(c) != 2:
                continue
            for neighbor in _triples(a, b, c):
                if before and path.key in c - {neighbor.at(2)}:
                    return True
                if not before and neighbor.key == other:
                    return True
                # 1,2,3/4 接 8,7,5/6，两组都要从各自的首击起算。
                if (other == path.at(3) and neighbor == path.advance(-1).reverse()
                        and neighbor.at(3) in c and _fast_steps(phrase, _ANCHORED_STEP_SEC)
                        and _fast_steps(self.events, _ANCHORED_STEP_SEC)):
                    return True
        return False

    def chord_tail(self, i: int, path: _Path) -> bool:
        """双押尾须有独立证据，不能仅凭交互末两键补出三扫。"""
        a, b, c = self.keys[i:i + 3]
        if len(b) != 1 or len(c) != 2:
            return False
        # 7,6,4/5,3,2 中两枚相邻键同拍，下一击从另一侧接出。
        if (path.at(3) in c and i + 4 < len(self.keys)
                and self.even(i + 1) and self.even(i + 2)
                and path.at(4) in self.keys[i + 3] and path.at(5) in self.keys[i + 4]):
            return True
        if len(a) == 2:
            return not i and a != c
        other = next(iter(c - {path.at(2)}))
        # 1,2,3/7,2,1 在 3 上折返。对称按开的 1,2,3/8,2,1 不套这条规则。
        if (other != path.at(-1) and i + 2 < len(self.paths)
                and self.keys[i + 3] == b and self.keys[i + 4] == a
                and self.even(i + 1) and self.even(i + 2)
                and path.advance(2).reverse() in self.paths[i + 2]):
            return True
        packed = other == path.at(3)
        if packed and i + 3 == len(self.keys) and _has_hold(self.events[i + 2], other):
            return True
        # 只看独立的一组三击，连续交互中偶然出现的三个相邻键不算。
        gap = self.gaps[i]
        if ((i and self.gaps[i - 1] + _EPS < 1.5 * gap) or
                (i + 2 < len(self.gaps) and self.gaps[i + 2] + _EPS < 1.5 * gap)):
            return False
        if gap <= 4 / 48 + _EPS:
            return True
        if packed and _fast_steps(self.events[i:i + 3], _PACKED_STEP_SEC):
            return True
        if len(self.keys) != 3:
            return False
        return self.isolated_tail(path, other)

    def isolated_tail(self, path: _Path, other: int) -> bool:
        """其余独立三击要有另一手的动作、邻组交接或音符类型作证。"""
        if self.repeated_star(path, other) or self.adjacent_phrase(path, other):
            return True
        if _fast_steps(self.events, _ANCHORED_STEP_SEC) and self.anchored_tail(path, other):
            return True
        if other == path.at(-1):
            return False
        # 3,2,1星/5星 收在两个星头上，一拍内两键同时复按。
        chord = self.keys[2]
        if (self.after and self.after[0]["beat"] - self.events[2]["beat"] <= 1 + _EPS
                and _buttons(self.after[0]) == chord
                and all(_has_star(self.events[2], k) for k in chord)):
            return True
        # 三枚保护或绝赞落在同一条路上，另一个键不带同样的修饰。
        first = _accent(self.events[0], path.key)
        if (any(first) and first != _accent(self.events[2], other)
                and all(_accent(self.events[j], path.at(j)) == first for j in (1, 2))):
            return True
        return self.gaps[0] <= 4 / 32 + _EPS and _has_hold(self.events[2], path.at(2))

    def anchored_tail(self, path: _Path, other: int) -> bool:
        """从独立三击两侧的复按、长按和星头判断另一键是否由另一只手打。"""
        end = self.events[2]
        last = path.at(2)
        prev = self.before[-1] if self.before else None
        nxt = self.after[0] if self.after else None
        before = self.events[0]["beat"] - prev["beat"] if prev else float("inf")
        after = nxt["beat"] - end["beat"] if nxt else float("inf")
        if other == path.at(-1):
            # 3/8, 8,7,1/6, 1。双押后 8 重落，下一手的 1 也独立复按。
            return (before <= 0.5 + _EPS and after <= 0.5 + _EPS and len(_buttons(prev)) == 2
                    and path.key in _buttons(prev) and _buttons(nxt) == {other})
        if other in (path.key, path.at(1)):
            return False
        if after <= 0.5 + _EPS:
            keys = _buttons(nxt)
            # 8,7,5/6 后复按 5 或继续到 4。
            if other == path.at(3) and (other in keys or keys == {path.at(4)}):
                return True
            # 4,3,2/8 后 8 连续单点，不能把 8 算进 4→3→2。
            if (keys == {other} and len(self.after) > 1 and _buttons(self.after[1]) == keys
                    and self.after[1]["beat"] - nxt["beat"] <= 0.5 + _EPS):
                return True
        if _has_hold(end, last):
            if (len(self.before) >= 2 and before <= 0.5 + _EPS
                    and prev["beat"] - self.before[-2]["beat"] <= 0.5 + _EPS
                    and _buttons(prev) == _buttons(self.before[-2]) == {path.key}):
                return True
            if _has_hold(end, other) and prev and any(
                    n.note_type == NoteType.HOLD and n.button == path.at(-1)
                    and abs(n.time_sec + n.duration_sec - self.events[0]["time"]) <= _EPS
                    for n in prev["notes"]):
                return True
        if (_has_hold(end, other) and before <= 2 + _EPS
                and _has_hold(prev, other) and _has_star(end, last)):
            return True
        if after > 1 + _EPS:
            return False
        # 2,3,4/7星 后在 7 上复按，同时 2 起星。两手的星头和复按交错。
        if (_has_star(end, other) and _has_star(nxt, path.key)
                and _buttons(nxt) == {path.key, other}):
            return True
        return (before <= 0.5 + _EPS and _buttons(prev) == {path.key}
                and _has_star(end, last) and _buttons(nxt) == {path.at(3)})

    def repeated_star(self, path: _Path, other: int) -> bool:
        """另一手在同一个键上独立起星。普通 8,1,2/7 仍然排除。"""
        if not self.before:
            return False
        previous = self.before[-1]
        if self.events[0]["beat"] - previous["beat"] > 0.5 + _EPS or other not in _buttons(previous):
            return False
        return (_has_star(self.events[2], other)
                or (other != path.at(-1) and _has_star(previous, other)))

    def woven(self) -> None:
        """一手从双押起扫，途中另一只手独立点击或长按。"""
        for i in range(len(self.keys) - 3):
            a, b = self.keys[i:i + 2]
            if len(a) != 2 or len(b) != 1 or b & self.held[i + 1]:
                continue
            gap = self.gaps[i]
            if abs(2 * gap - self.gaps[i + 1]) <= _EPS:
                self.heads[i].update(_hold_crossing(self.events, i))
                continue
            # 4/8,7,4h,6,5，7 到 6 之间穿插了另一只手的 4。
            if (i + 4 >= len(self.keys) or abs(gap - self.gaps[i + 3]) > _EPS
                    or abs(gap - self.gaps[i + 1] - self.gaps[i + 2]) > _EPS):
                continue
            for p in _triples(a - self.held[i], b, self.keys[i + 3]):
                if self.keys[i + 2] == a - {p.key} and p.at(3) in self.keys[i + 4]:
                    self.heads[i].add(p)

    def candidates(self) -> None:
        self.handoffs()
        self.adjacent_handoffs()
        if len(self.keys) >= 10:
            single = [next(iter(b)) if len(b) == 1 else 0 for b in self.keys]
            self.mirrored_pairs(single)
            self.rotating_pairs(single)
        self.shifting_triples()
        self.woven()
        for i, paths in enumerate(self.paths):
            if not paths or self.trill(i + 1):
                continue
            a, b, c = self.keys[i:i + 3]
            if self.both[i] and not (len(a) == 1 and self.trill(i)):
                self.heads[i].update(self.both[i])
            if max(len(a), len(b), len(c)) > 2:
                continue
            for p in paths:
                if len(b) == len(c) == 1:
                    if not self.alternating(i, p):
                        self.heads[i].add(p)
                elif self.even(i):
                    if len(self.keys) == 3 and len(a) == 1 and len(b) == len(c) == 2:
                        x, = b - {p.at(1)}
                        y, = c - {p.at(2)}
                        if (x - y) % 8 in (1, 7) and b != c:
                            self.heads[i].add(p)
                    # 3/4,3/5,3/6 中一手打固定的 3，另一手从 4 起扫。
                    if (a & b & c) - {p.key, p.at(1), p.at(2)} or self.chord_tail(i, p):
                        self.heads[i].add(p)

        # 从已确认的出发或折返点向前接回同一条路径。1,2,3/7,4,5
        # 的 3 并非新起点，8,1,8,1,2/7,3,4 则不能接回交互中的 1。
        for i in range(len(self.paths) - 2, -1, -1):
            if (not self.paths[i] or self.both[i + 1] or not self.even(i)
                    or self.trill(i) or self.trill(i + 1)):
                continue
            a, b, c = self.keys[i:i + 3]
            if len(a) != 1 or {len(b), len(c)} != {1, 2}:
                continue
            for p in self.paths[i]:
                turning = _Path(p.at(3), -p.direction)
                if (p.advance() in self.heads[i + 1] or
                        (p.advance() in self.paths[i + 1] and turning in self.heads[i + 3])):
                    self.heads[i].add(p)

    def skips_one(self, i: int, p: _Path) -> bool:
        """同向绕过一个空键。短扫须恰好空一格，长扫还允许高速连续绕圈。"""
        if not i or i + 1 >= len(self.gaps):
            return False
        gap = self.gaps[i]
        if (abs(gap - 2 * self.gaps[i - 1]) <= _EPS
                and abs(gap - 2 * self.gaps[i + 1]) <= _EPS):
            # 8,7,6,,4,3,2 是两次三扫。至少一边走了四键，或空位有长按，才跨过去。
            return ((i >= 3 and all(p.at(-j) in self.keys[i - j] for j in range(1, 4)))
                    or (i + 4 < len(self.keys)
                        and all(p.at(j + 1) in self.keys[i + j] for j in range(2, 5)))
                    or p.advance(-1) in _hold_crossing(self.events, i - 1))
        # 两侧各有至少五个同向邻键才连起来，避免把两个独立的三扫合并。
        return (gap <= 4 / 24 + _EPS and self.even(i) and self.even(i - 1)
                and i >= 4 and i + 5 < len(self.keys)
                and all(p.at(-j) in self.keys[i - j] for j in range(1, 5))
                and all(p.at(j + 1) in self.keys[i + j] for j in range(2, 6)))

    def follow(self, i: int, p: _Path, active: list[set[_Path]]) -> None:
        """按键位继续已有的扫动。另一手单击、加入或退出均不重置这一手。"""
        following = self.keys[i + 1]
        if not 1 <= len(following) <= 2 or p.key in self.held[i]:
            return
        if p.at(1) in following:
            active[i + 1].add(p.advance())
            # 2,1/8,7 同向经过相邻键。4,5h/6,7,8 中 5 持续占手，6 由另一手重起。
            if (p.at(2) in following and i + 1 not in self.exchanges
                    and not _has_hold(self.events[i + 1], p.at(2))
                    and (i + 1 == len(self.held) or p.at(1) not in self.held[i + 1])):
                active[i + 1].add(p.advance(2))
        elif len(following) == 1:
            if (i + 2 < len(self.keys) and p.at(1) in self.keys[i + 2]
                    and self.gaps[i] + self.gaps[i + 1] <= _MAX_STEP + _EPS):
                active[i + 2].add(p.advance())
            elif p.at(2) in following and self.skips_one(i, p):
                active[i + 1].add(p.advance(2))

    def turns(self, i: int, incoming: set[_Path]) -> None:
        """只从实际扫到的键折返。双手连续交接中间的单键不另作转向。"""
        if not incoming or i >= len(self.paths) or not self.even(i):
            return
        handing_off = i + 1 in self.exchanges and (i - 1 in self.exchanges or i + 3 in self.exchanges)
        for p in self.paths[i]:
            if p.reverse() not in incoming:
                continue
            # 6/8,5/7,8,1 的 7 从 8 接来，不能从另一只手的 6 提前折返。
            parallel = p.advance(2).reverse() in incoming
            if handing_off or (parallel and p.at(-1) in self.keys[i + 1]):
                self.heads[i].discard(p)
            elif not parallel and (len(self.keys[i + 1]) == 1 or len(self.keys[i + 2]) == 1):
                self.heads[i].add(p)

    def star_handoff(self, i: int, previous: set[_Path]) -> None:
        """1,8,7,6 之后另一手从 4 扫到 2，第一手在 5 同拍起星。"""
        a, b, c = self.keys[i:i + 3]
        if (len(a) != 1 or len(b) != 1 or len(c) != 2 or self.trill(i + 1)
                or not self.even(i - 1) or not self.even(i)
                or not all(_has_star(self.events[i + 2], k) for k in c)):
            return
        # 要求上一手实际扫到了 6，普通的 4,3,2/5 对称收尾没有这个依据。
        for p in self.paths[i]:
            if (p.advance(-2) in previous and p.at(-2) not in self.held[i - 1]
                    and p.at(-1) in c):
                self.heads[i].add(p)

    def mark(self) -> None:
        self.candidates()
        active: list[set[_Path]] = [set() for _ in self.keys]
        single = False
        for i, heads in enumerate(self.heads[:-1]):
            if i and i + 3 == len(self.keys) and active[i - 1] and self.paths[i]:
                self.star_handoff(i, active[i - 1])
            # 双扫收尾后一只手在同一键重新点击并加速，例如 2/7,1/8,1x,2x,3x。
            if (i >= 3 and len(self.keys[i]) == 1 and self.keys[i] < self.keys[i - 1]
                    and self.both[i - 3] and self.gaps[i - 1] + _EPS >= 1.5 * self.gaps[i]):
                active[i].clear()
            single = len(self.keys[i]) == 1 and (single or not active[i])
            self.turns(i, active[i])
            if i + 1 < len(self.paths) and self.heads[i + 1]:
                if len(self.keys[i]) == 1 and self.both[i] and self.both[i + 1] and active[i]:
                    # 3,2,1,2/8,3/7,4/6 中 1 已经是收尾，双手从 2/8 开始。
                    heads.clear()
                elif not i and self.both[i + 1] and len(self.keys[i]) == 1 and self.even(i):
                    # 一手提前一步起扫，如 4,3/5,4/6,5/7。
                    if any(p.advance() in self.both[i + 1] for p in self.paths[i]):
                        heads.update(self.paths[i])
                        active[i + 1].update(self.both[i + 1])
                if (self.gaps[i] + _EPS >= 1.5 * self.gaps[i + 1]
                        and self.even(i + 1) and not self.trill(i)):
                    # 不借较慢的末键，连续单扫在加速前已折返的仍标在转向处。
                    heads.difference_update({p for p in heads if p.advance() in self.heads[i + 1]
                                             and not (single and p.reverse() in active[i])})
                    if len(self.keys[i]) == 2 and self.gaps[i] >= 3 * self.gaps[i + 1]:
                        active[i].clear()
            if heads - active[i]:
                self.events[i]["is_sweep_start"] = True
            for p in active[i] | heads:
                self.follow(i, p, active)


def mark_sweep_starts(events: list[dict]) -> None:
    """只标新起扫或折返，同拍的多条扫键共用一个标记。"""
    start = 0
    for i, event in enumerate(events):
        event["is_sweep_start"] = False
        if not i:
            continue
        gap = event["beat"] - events[i - 1]["beat"]
        # 只在确有长按占住中间一格时，才允许短扫跨出十六分的分段边界。
        if _EPS < gap <= _MAX_STEP + _EPS:
            continue
        if gap <= 2 * _MAX_STEP + _EPS and _hold_crossing(events, i - 2):
            continue
        if i - start >= 3:
            _Run(events, start, i).mark()
        start = i
    if len(events) - start >= 3:
        _Run(events, start, len(events)).mark()
