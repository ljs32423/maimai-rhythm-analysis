"""在真实 Qt 事件循环中模拟延迟一个 present 完成的 GPU 回读。"""
import io
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QByteArray, QObject, QSize, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QRhi, QRhiSwapChain, QRhiTexture

from mra.desktop.window_capture import WindowCapture, available


class _Window(QObject):
    afterRendering = Signal()
    afterFrameEnd = Signal()

    def __init__(self):
        super().__init__()
        self.device = SimpleNamespace(
            backend=lambda: QRhi.Implementation.D3D11, resourceLimit=lambda key: 1,
            thread=self.thread, nextResourceUpdateBatch=lambda: self, finish=lambda: None,
        )
        self.size = QSize(2, 2)
        self.pending = []
        self.times = []
        self.pixels = None
        self.send_results = True

    def rhi(self):
        return self.device

    def swapChain(self):
        return self

    def currentPixelSize(self):
        return self.size

    def flags(self):
        return QRhiSwapChain.Flag.UsedAsTransferSource

    def currentFrameCommandBuffer(self):
        return self

    def readBackTexture(self, description, result):
        self.pending.append((result, self.pixels))

    def resourceUpdate(self, batch):
        pass

    def present(self, pixels, time_ms):
        self.times.append(time_ms)
        self.pixels = pixels

    def update(self):
        QTimer.singleShot(0, self.draw)

    def draw(self):
        if self.send_results and self.pending:
            result, data = self.pending.pop(0)
            result.pixelSize = self.size
            result.format = QRhiTexture.Format.RGBA8
            result.data = QByteArray(data)
        self.afterRendering.emit()
        # 额外的界面刷新不应被当成新的一帧。
        self.afterRendering.emit()
        self.afterFrameEnd.emit()


class WindowCaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.window = _Window()
        self.recorder = SimpleNamespace(window=self.window, size=(2, 2), present=self.window.present)
        self.frames = [bytes([i]) * 16 for i in range(10)]
        self.stream = io.BytesIO()
        self.capture = WindowCapture(self.recorder, len(self.frames), 60, Mock())

    def test_real_clock_ignores_extra_paints_and_waits_for_last_readback(self):
        self.assertTrue(available(self.window))
        start = time.monotonic()
        self.capture.record(self.frames, self.stream)
        self.assertGreaterEqual(time.monotonic() - start, .13)
        self.assertEqual(self.stream.getvalue(), b"".join(self.frames))
        self.assertEqual(self.window.times, [i * 1000 / 60 for i in range(10)])
        self.assertEqual(self.capture.captured, 10)
        self.assertEqual(self.window.pending, [])

    def test_software_window_and_foreign_render_thread_do_not_read_the_swap_chain(self):
        self.window.device.thread = lambda: object()
        self.assertFalse(available(self.window))
        self.window.device = None
        self.assertFalse(available(self.window))

    def test_short_source_does_not_publish_a_partial_recording(self):
        with self.assertRaisesRegex(RuntimeError, "提前结束"):
            self.capture.record(self.frames[:2], self.stream)

    def test_writer_error_returns_to_encoder_for_fallback(self):
        broken = Mock()
        broken.write.side_effect = BrokenPipeError("closed")
        with self.assertRaisesRegex(BrokenPipeError, "closed"):
            self.capture.record(self.frames, broken)

    def test_resize_and_failed_gpu_readback_stop_capture(self):
        self.window.size = QSize(4, 4)
        with self.assertRaisesRegex(RuntimeError, "分辨率"):
            self.capture.record(self.frames, self.stream)
        self.window.size = QSize(2, 2)
        self.window.send_results = False
        retry = WindowCapture(self.recorder, len(self.frames), 60, Mock())
        with self.assertRaisesRegex(RuntimeError, "显卡"):
            retry.record(self.frames, self.stream)

    def test_failure_during_startup_is_propagated(self):
        def failed():
            yield self.frames[0]
            raise ValueError("no input")

        with self.assertRaisesRegex(ValueError, "no input"):
            self.capture.record(failed(), self.stream)
