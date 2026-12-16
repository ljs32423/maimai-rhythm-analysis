"""供投稿封面使用的曲绘读取、字体和标题换行。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetricsF, QImage, QImageReader, QTextLayout, QTextOption

_MONO = ["Consolas", "Microsoft YaHei UI", "monospace"]
_SANS = ["Microsoft YaHei UI", "Yu Gothic", "Noto Sans CJK SC", "sans-serif"]


@lru_cache(maxsize=64)
def _font(size, mono=False):
    font = QFont(_MONO if mono else _SANS)
    font.setPixelSize(size)
    font.setWeight(QFont.Weight.Bold)
    return font


def read_artwork(path: Path | None) -> QImage:
    """按图像方向读取投稿封面所用的曲绘。"""
    if not path:
        return QImage()
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    return reader.read()


def _title_lines(title: str, width: int, *, sizes=(34, 31, 28, 25), max_lines=3) -> tuple[list[str], int]:
    """按字体度量换行，优先保留完整单词。"""
    title = " ".join(title.split())
    for size in sizes:
        font = _font(size)
        layout = QTextLayout(title, font)
        options = QTextOption()
        options.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(options)
        layout.beginLayout()
        lines = []
        while len(lines) < max_lines:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            # Qt 的字符索引按 UTF-16 计算，直接读取布局中对应的文本片段。
            start = line.textStart() * 2
            stop = start + line.textLength() * 2
            raw = title.encode("utf-16-le")
            lines.append(raw[start:stop].decode("utf-16-le").strip())
        remaining = len(lines) == max_lines and layout.createLine().isValid()
        layout.endLayout()
        if not remaining:
            break
        if size == sizes[-1]:
            lines[-1] = QFontMetricsF(font).elidedText(
                raw[start:].decode("utf-16-le"), Qt.ElideRight, width,
            )
    return lines or ["—"], size
