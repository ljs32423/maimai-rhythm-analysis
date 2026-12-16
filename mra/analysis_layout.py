"""桌面分析页和离屏成片共用的两栏布局与曲目信息。"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

from .difficulty import difficulty_name
from .song_library import chart_type
from .strip_sizing import default_height

DIFFICULTY_COLORS = ("#95ecff", "#73d9ff", "#b2f180", "#ffdb73",
                     "#ff999e", "#dda4ff", "#f6e9ff", "#ffa9d0")


@dataclass(frozen=True)
class AnalysisLayout:
    inset: float
    margin: float
    column: float
    padding: float
    shift: int
    side: int
    left: int
    card_x: int
    card_width: int


def analysis_layout(width: float, height: float, strip_height: float) -> AnalysisLayout:
    """只使用轨道上方的空间。等量左移两栏，平衡圆盘和信息卡外侧的黑边。"""
    inset = max(4, min(8, width * .005))
    margin = max(16, min(48, width * .02))
    column = max(430, min(820, width * .34))
    padding = max(10, min(24, width * .01))
    available = max(0, width - inset - column - margin)
    side = max(0, min(height - strip_height, available))
    left = inset + (available - side) / 2
    # 默认布局在超宽屏最多左移 3%。轨道再拉高 4 px，圆盘缩小 4 px，
    # 左侧多出 2 px 留白，两栏可再左移 1 px 让左右各分得 1 px。
    limit = width * .03 + max(0, strip_height - default_height(height)) / 4
    shift = math.floor(max(0, min(limit, (left - margin - padding) / 2)) + .5)
    return AnalysisLayout(inset, margin, column, padding, shift, round(side), round(left - shift),
                          round(width - column - margin + padding - shift), round(column - 2 * padding))


def chart_details(folder: Path, content: str, song, difficulty: int) -> dict:
    chart = song.charts[difficulty]
    kind = chart_type(folder, content)
    tempos = [value for _, value in chart.bpm_timeline] or [song.bpm]
    low, high = min(tempos), max(tempos)
    duration = int(max(n.time_sec + n.duration_sec for n in chart.notes))
    return {
        "title": song.title or folder.name, "artist": song.artist,
        "chartType": kind, "designer": chart.designer,
        "difficulty": difficulty, "level": chart.level, "difficultyName": difficulty_name(difficulty, kind, song.charts),
        "bpmRange": f"{low:g}" if math.isclose(low, high) else f"{low:g} – {high:g}",
        "chartDuration": f"{duration // 60}:{duration % 60:02d}",
        "genre": song.genre, "version": song.version,
    }
