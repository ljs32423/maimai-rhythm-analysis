"""实时缩略图和本地视频共用的圆形游玩区。"""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBackingStore, QGuiApplication, QPainter, QPainterPath, QRegion, QWindow
from PySide6.QtQuick import QQuickPaintedItem


def paint_corners(painter: QPainter, bounds: QRectF) -> None:
    """圆外填黑，圆内保持透明，保留完整直径和判定圈。"""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    path.addRect(bounds)
    path.addEllipse(bounds)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.fillPath(path, Qt.GlobalColor.black)


class PlayfieldMask(QQuickPaintedItem):
    _software_frame = None

    def set_software_frame(self, image):
        # Qt Quick 的纯软件后端不会显示 VideoOutput 的纹理。
        self._software_frame = image
        self.update()

    def paint(self, painter):
        if self._software_frame is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(self.boundingRect(), self._software_frame)
        paint_corners(painter, self.boundingRect())


class MaskWindow(QWindow):
    """DWM 在 Qt 场景上方合成。第二层缩略图只提供静态四角，不读取视频帧。"""

    def __init__(self):
        super().__init__()
        self.setFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                      | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        fmt = self.format()
        fmt.setAlphaBufferSize(8)
        self.setFormat(fmt)
        side = round(1080 / self.devicePixelRatio())
        left = min(screen.geometry().left() for screen in QGuiApplication.screens())
        self.setGeometry(left - side - 128, 0, side, side)
        self.show()

        # 在注册缩略图前提交透明表面，避免首帧以不透明的黑色覆盖整个谱面。
        self._buffer = QBackingStore(self)
        self._buffer.resize(self.size())
        region = QRegion(0, 0, side, side)
        self._buffer.beginPaint(region)
        try:
            with QPainter(self._buffer.paintDevice()) as painter:
                bounds = QRectF(0, 0, side, side)
                painter.setCompositionMode(QPainter.CompositionMode_Source)
                painter.fillRect(bounds, Qt.transparent)
                paint_corners(painter, bounds)
        finally:
            self._buffer.endPaint()
        self._buffer.flush(region)
