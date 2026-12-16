"""为实时录制创建独立的 F11 播放窗口。"""
from __future__ import annotations

from contextlib import contextmanager
from time import monotonic, sleep

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtQuick import QQuickItem, QSGRendererInterface

from ..strip_sizing import export_height
from .__main__ import create_window
from .playfield import PlayfieldMask
from .strip import RhythmStrip
from .workspace import Workspace


def recording_screen(name=""):
    if not name:
        screen = QGuiApplication.primaryScreen()
    else:
        screen = next((s for s in QGuiApplication.screens() if s.name() == name), None)
    if screen is None:
        raise RuntimeError("找不到录制用的显示器，请确认显示设置后重试")
    return screen


class PlayerRecorder:
    """向原有的 VideoOutput 播放带时码的谱面，保留完整控件树。"""

    def __init__(self, window, zoom, screen):
        self.window = window
        self.screen = screen
        self.player = window.findChild(QQuickItem, "player")
        self.strip = window.findChild(RhythmStrip, "strip")
        self.sink: QVideoSink = window.findChild(QQuickItem, "playfieldVideo").property("videoSink")
        self.player.setProperty("zoom", zoom)
        window.setProperty("showingLibrary", False)
        window.setFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                        | Qt.WindowTransparentForInput | Qt.NoDropShadowWindowHint)
        window.setOpacity(0)
        window.setScreen(screen)
        window.showFullScreen()
        jacket = window.findChild(QQuickItem, "playerJacket")
        media = window.findChild(QMediaPlayer, "media")
        deadline = monotonic() + 5
        while True:
            QCoreApplication.processEvents()
            if media.error() != QMediaPlayer.NoError:
                raise RuntimeError(f"无法载入原曲：{media.errorString()}")
            if media.duration() > 0 and (not jacket.property("source").toString() or jacket.property("loaded")):
                break
            if monotonic() >= deadline:
                raise RuntimeError("全屏播放页未能载入原曲或曲绘，请检查歌曲文件")
            sleep(.01)
        if self.strip.error or not self.strip.ready:
            raise RuntimeError(self.strip.error or "节奏条未就绪")
        # 先完成窗口布局、曲绘和着色器初始化，避免将过渡画面写入开头。
        image = self._grab()
        software = window.rendererInterface().graphicsApi() == QSGRendererInterface.Software
        self.software_output = window.findChild(PlayfieldMask) if software else None
        self.size = (image.width(), image.height())
        self.dpr = window.devicePixelRatio()
        if any(abs(n * self.dpr - px) > 1 for n, px in zip(window.size().toTuple(), self.size)):
            raise RuntimeError("全屏录制分辨率与当前显示缩放不匹配")
        self.height = export_height(screen.size().height(), zoom)
        self._check_layout()

    def _check_layout(self):
        if (self.window.screen() != self.screen or self.window.devicePixelRatio() != self.dpr
                or not self.player.property("immersive") or self.window.size() != self.screen.size()
                or self.strip.height() != self.height or self.strip.width() != self.window.width()):
            raise RuntimeError("全屏窗口或轨道尺寸不符，请确认显示设置后重试")

    def _grab(self):
        QCoreApplication.processEvents()
        image = self.window.grabWindow()
        if image.isNull():
            raise RuntimeError("未能读取全屏播放器画面")
        return image.convertToFormat(QImage.Format_RGB32)

    def present(self, pixels: np.ndarray | QVideoFrame, time_ms: float):
        # DWM 缩略图位于 Qt 窗口之外。播放时用本地视频的控件和圆形遮罩，
        # 窗口正常提交画面，录制器从渲染完成信号采集。
        if isinstance(pixels, QVideoFrame):
            frame = QVideoFrame(pixels)
        else:
            if (pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.shape[2] != 4
                    or not pixels.flags.c_contiguous or not pixels.size):
                raise ValueError("播放器需要连续的 BGRA 谱面帧")
            h, w, _ = pixels.shape
            image = QImage(pixels.data, w, h, pixels.strides[0], QImage.Format_RGB32)
            frame = QVideoFrame(image)
        if not frame.isValid():
            raise RuntimeError("播放器收到无效谱面画面")
        self.player.setProperty("clockMs", time_ms)
        if self.software_output is not None:
            self.software_output.set_software_frame(frame.toImage().copy())
        else:
            frame.setStartTime(round(time_ms * 1000))
            self.sink.setVideoFrame(frame)
        self._check_layout()

    def frame(self, pixels: np.ndarray | QVideoFrame, time_ms: float) -> QImage:
        """无硬件交换链时的兼容采集，也可用于单张画面检查。"""
        self.present(pixels, time_ms)
        result = self._grab()
        self._check_layout()
        if (result.width(), result.height()) != self.size:
            raise RuntimeError("录制中屏幕缩放发生变化，请重新导出")
        return result


@contextmanager
def recording_window(root, chart, zoom, screen):
    """使用独立的播放窗口，不扫描曲库、不抢焦点，也不修改练习状态。"""
    desk = Workspace(root, recording=True)
    engine = window = None
    try:
        engine, window = create_window(desk)
        desk._set_song(*chart)
        yield PlayerRecorder(window, zoom, screen)
    finally:
        if window is not None:
            window.hide()
        if engine is not None:
            engine.deleteLater()
            QCoreApplication.sendPostedEvents(engine, QEvent.DeferredDelete)
        desk.close()
