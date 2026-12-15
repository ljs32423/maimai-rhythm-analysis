"""用原曲绘和当前谱面的节奏条在本地绘制两种比例的投稿封面。"""
from __future__ import annotations

from pathlib import Path
import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                          QPainter, QPainterPath, QPen, QRadialGradient, QTransform)

from .analysis_layout import DIFFICULTY_COLORS
from .difficulty import MOVIE_COVER_SIZES, movie_cover_paths
from .movie_panel import _font, _title_lines

_DISPLAY = ["Arial Black", "Segoe UI Black", "Noto Sans SC", "Microsoft YaHei UI", "sans-serif"]
_DARK = QColor("#0b0b22")


def _gradient(rect, start, end):
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor(start))
    gradient.setColorAt(1, QColor(end))
    return gradient


def _letters(text, *, slant=0., spacing=0., chinese=False):
    families = ["Noto Sans SC", "Microsoft YaHei UI", "Noto Sans CJK SC"] if chinese else _DISPLAY
    font = QFont(families)
    font.setPixelSize(160)
    font.setWeight(QFont.Weight.Bold if chinese else QFont.Weight.Black)
    font.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    path = QPainterPath()
    path.addText(0, 0, font, text)
    return QTransform().shear(-slant, 0).map(path)


def _fit(path, rect, limit=10.):
    box = path.boundingRect()
    scale = min(limit, rect.width() / max(1., box.width()), rect.height() / max(1., box.height()))
    placed = QTransform.fromScale(scale, scale).map(path)
    return placed.translated(rect.center() - placed.boundingRect().center())


def _stroke(painter, path, color, width):
    painter.strokePath(path, QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))


def _caption(painter, rect, lines, size):
    path = QPainterPath()
    for i, line in enumerate(lines):
        glyphs = QPainterPath()
        glyphs.addText(0, 0, _font(size), line)
        path.addPath(glyphs.translated(-glyphs.boundingRect().center().x(), i * size * 1.15))
    path = _fit(path, rect, limit=1.)
    weight = min(6., size * .08)
    _stroke(painter, path.translated(0, weight), QColor("#92040918"), weight * 1.6)
    _stroke(painter, path, QColor("#ce0b0a20"), weight)
    painter.fillPath(path, Qt.white)


def _title(painter, details, rect):
    """先保留主曲名的字号，长版本名、合作署名可单独排在下方。"""
    title = " ".join(details["title"].split())
    # 空白曲名可能只剩文件夹的谱面类型，优先显示曲师，避免重复 DX 标签。
    title = re.sub(r"\s*\[(?:DX|标准)\]$", "", title, flags=re.I) or details.get("artist") or "—"
    width = rect.width()
    if QFontMetricsF(_font(86)).horizontalAdvance(title) <= width:
        _caption(painter, rect, [title], 164)
        return
    parts = (re.fullmatch(r"(.+?)\s*(\([^()]+\)|（[^（）]+）)", title)
             or re.fullmatch(r"(.+?)\s+(feat\..+)", title, re.I))
    if parts and QFontMetricsF(_font(60)).horizontalAdvance(parts[1]) <= width:
        _caption(painter, rect.adjusted(0, 0, 0, -78), [parts[1]], 144)
        subtitle = rect.adjusted(0, rect.height() - 64, 0, 0)
        if QFontMetricsF(_font(40)).horizontalAdvance(parts[2]) <= width:
            _caption(painter, subtitle, [parts[2]], 60)
        else:
            _caption(painter, subtitle, *_title_lines(parts[2], width, sizes=(32, 29, 26, 23), max_lines=2))
        return
    lines, size = _title_lines(title, width, sizes=(100, 92, 84, 76, 68), max_lines=2)
    if lines[-1].endswith("…"):
        lines, size = _title_lines(title, width, sizes=(65, 58, 51, 44, 38))
    _caption(painter, rect, lines, size)


def _dial(painter, radius, tint):
    """八段判定圈，既衬托方形曲绘，也用作缺少曲绘时的独立图案。"""
    painter.save()
    painter.scale(radius / 400, radius / 400)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor("#6effffff"), 2))
    painter.drawEllipse(QPointF(), 400, 400)
    for i in range(8):
        painter.rotate(45)
        painter.setPen(QPen(tint if i % 2 else QColor("#c0ffffff"), 7, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(QRectF(-418, -418, 836, 836), 2 * 16, 41 * 16)
        painter.setPen(QPen(QColor("#90ffffff"), 3))
        painter.drawLine(0, -427, 0, -441)
    painter.restore()


def _jacket(painter, art, x, y, size, tint):
    painter.save()
    painter.translate(x, y)
    painter.scale(size / 640, size / 640)
    glow = QRadialGradient(0, 0, 580)
    glow.setColorAt(.35, tint)
    glow.setColorAt(1, Qt.transparent)
    painter.fillRect(QRectF(-580, -580, 1160, 1160), glow)
    _dial(painter, 398, tint)
    painter.rotate(-5)
    box = QRectF(-320, -320, 640, 640)
    edge = _gradient(box, "#79ebff", tint)
    painter.fillRect(box.translated(25, 32), QColor("#80030817"))
    painter.fillRect(box.translated(16, 20), edge)
    painter.fillRect(box.adjusted(-5, -5, 5, 5), Qt.white)
    painter.fillRect(box, _DARK)
    if not art.isNull():
        side = min(art.width(), art.height())
        crop = QRectF((art.width() - side) / 2, (art.height() - side) / 2, side, side)
        painter.drawImage(box, art, crop)
    else:
        painter.fillRect(box, _gradient(box, "#224675", "#180d37"))
        _dial(painter, 255, tint)
        note = _fit(_letters("♫", slant=.16), QRectF(-135, -140, 270, 280))
        painter.fillPath(note, edge)
    painter.restore()


def _headline(painter, kind):
    """以右栏中心为原点绘制系列标题、谱面类型和两侧的节拍装饰。"""
    word = _fit(_letters("maimai", slant=.16), QRectF(-226, -211, 294, 70))
    painter.fillPath(word, Qt.white)
    label = QPainterPath()
    label.addRoundedRect(QRectF(-68, -38, 136, 76), 14, 14)
    label = QTransform().shear(-.19, 0).map(label).translated(164, -176)
    painter.fillPath(label, QColor("#ffb548" if kind == "DX" else "#78deff"))
    kind_path = _letters(kind, slant=.13, chinese=kind != "DX")
    painter.fillPath(_fit(kind_path, QRectF(106, -200, 116, 48)), _DARK)
    for sign in (-1, 1):
        painter.save()
        painter.scale(sign, 1)
        painter.fillRect(QRectF(280, -178, 118, 4), QColor("#8affffff"))
        painter.translate(268, -176)
        painter.rotate(45)
        painter.fillRect(QRectF(-8, -8, 16, 16), Qt.white)
        painter.restore()
    path = _fit(_letters("节奏解析", slant=.15, spacing=15, chinese=True), QRectF(-426, -91, 852, 182))
    shade = path.translated(-4, 14)
    _stroke(painter, shade, _DARK, 19)
    painter.fillPath(shade, _gradient(shade.boundingRect(), "#36e8ff", "#af69ff"))
    _stroke(painter, path, _DARK, 10)
    painter.fillPath(path, Qt.white)
    _stroke(painter, path, Qt.white, 2)


def _difficulty(painter, details, tint):
    painter.save()
    painter.shear(-.19, 0)
    box = QRectF(-355, -68, 710, 136)
    plate = QPainterPath()
    plate.addRoundedRect(box, 18, 18)
    painter.fillPath(plate.translated(0, 11), QColor("#a3090a22"))
    accent = QColor.fromHsvF(tint.hsvHueF(), .8, .81)
    bright = QColor.fromHsvF(tint.hsvHueF(), .64, .97)
    reverse = details["difficulty"] == 6
    if details["difficulty"] in (2, 3):
        # 亮绿和亮黄在白字下对比度较低。
        bright, accent = bright.darker(133), accent.darker(135)
    painter.fillPath(plate, _gradient(box, bright, accent))
    painter.save()
    painter.setClipPath(plate)
    painter.fillRect(QRectF(-355, -68, 457, 136) if reverse else QRectF(102, -68, 253, 136), Qt.white)
    for x in (-345, -319):
        painter.fillRect(QRectF(x, -68, 11, 136), tint if reverse else QColor("#53ffffff"))
    painter.restore()
    _stroke(painter, plate, Qt.white, 5)
    name = _fit(_letters(details["difficultyName"]), QRectF(-284, -42, 357, 84))
    painter.fillPath(name, accent if reverse else Qt.white)
    level = _fit(_letters(details["level"] or "—"), QRectF(119, -46, 219, 92))
    painter.fillPath(level, Qt.white if reverse else accent.darker(120))
    painter.restore()


def _render(details, art, strip, width, height):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(_DARK)
    strip_height = round(width * strip.height() / strip.width())
    body = QRectF(0, 0, width, height - strip_height)
    tint = QColor(DIFFICULTY_COLORS[details["difficulty"]])
    with QPainter(image) as painter:
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if not art.isNull():
            backdrop = art.scaled(420, 280, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            scale = max(width / backdrop.width(), body.height() / backdrop.height())
            area = QRectF(0, 0, backdrop.width() * scale, backdrop.height() * scale)
            area.moveCenter(body.center())
            painter.drawImage(area, backdrop)
        painter.fillRect(body, _gradient(body, "#840a0b23", "#da080b1f"))
        painter.save()
        # 共用 1920 宽的两栏布局，让曲名的字号选择和换行在两版中保持一致。
        # 4:3 多出的高度分给上下边距和右栏的两段行距，曲绘与曲名保持居中。
        base_width, base_height = MOVIE_COVER_SIZES["16x9"]
        unit = width / base_width
        painter.scale(unit, unit)
        gap = (height / unit - base_height) / 4
        painter.translate(0, 2 * gap)
        _jacket(painter, art, 445, 444, 628, tint)
        _title(painter, details, QRectF(881, 421, 968, 196))
        painter.translate(1365, 267 - gap)
        emphasis = 1.1 if gap > 0 else 1.
        painter.scale(emphasis, emphasis)
        _headline(painter, details["chartType"])
        painter.translate(0, (472 + 2 * gap) / emphasis)
        _difficulty(painter, details, tint)
        painter.restore()
        painter.drawImage(QRectF(0, body.height(), width, strip_height), strip)
    return image


def render_covers(movie: Path, details: dict, jacket: QImage, strip: QImage) -> dict[str, Path]:
    """只在临时目录写入，两个比例都生成后再由导出任务发布。"""
    paths = movie_cover_paths(movie)
    for ratio, path in paths.items():
        image = _render(details, jacket, strip, *MOVIE_COVER_SIZES[ratio])
        for quality in (95, 88, 78):
            if not image.save(str(path), "JPEG", quality):
                raise OSError(f"无法写入封面 {path.name}")
            if 0 < path.stat().st_size < 2_000_000:
                break
        else:
            raise ValueError(f"封面过大 {path.name}")
    return paths
