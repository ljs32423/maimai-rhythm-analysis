"""在播放器正常播放时录制 Qt Quick 的整窗输出，不访问桌面。"""
from __future__ import annotations

from collections import deque
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QByteArray, QEventLoop, Qt, QTimer
from PySide6.QtGui import QRhi, QRhiReadbackDescription, QRhiReadbackResult, QRhiSwapChain, QRhiTexture


def available(window):
    """交换链只能由正在绘制窗口的线程访问。导出进程选用 basic 渲染循环。"""
    rhi = window.rhi()
    if not rhi or rhi.thread() != window.thread() or rhi.backend() != QRhi.Implementation.D3D11:
        return False
    swap_chain = window.swapChain()
    return bool(swap_chain and swap_chain.flags() & QRhiSwapChain.Flag.UsedAsTransferSource)


class WindowCapture:
    """按原速播放，在交换缓冲区前请求 GPU 回读。解码和写管道均在后台。"""

    def __init__(self, recorder, frames, fps, progress):
        self.recorder = recorder
        self.frames = frames
        self.fps = fps
        self.progress = progress
        self.window = recorder.window
        self.rhi = self.window.rhi()
        self.chain = self.window.swapChain()
        self.pending = deque()
        self.max_pending = self.rhi.resourceLimit(QRhi.ResourceLimit.MaxAsyncReadbackFrames) + 2
        self.inputs = Queue(maxsize=10)
        self.outputs = Queue(maxsize=6)
        self.errors = Queue()
        self.stop = Event()
        self.loop = QEventLoop()
        self.timer = QTimer()
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._play)
        self.start = None
        self.presented = self.captured = self.written = 0
        self.armed = False
        self.current = None

    def _read(self, source):
        try:
            for i in range(self.frames):
                if self.stop.is_set():
                    return
                pixels = next(source, None)
                if pixels is None:
                    raise RuntimeError(f"谱面播放提前结束，只有 {i} 帧")
                while not self.stop.is_set():
                    try:
                        self.inputs.put(pixels, timeout=.1)
                        break
                    except Full:
                        pass
        except Exception as exc:
            self.errors.put(exc)

    def _write(self, pipe):
        try:
            while self.written < self.frames and not self.stop.is_set():
                try:
                    frame = self.outputs.get(timeout=.1)
                except Empty:
                    continue
                if pipe.write(memoryview(frame)) != len(frame):
                    raise BrokenPipeError("视频编码器未接收完整画面")
                self.written += 1
        except Exception as exc:
            self.errors.put(exc)

    def _play(self):
        try:
            if not self.errors.empty() or self.written == self.frames:
                self.loop.quit()
                return
            if self.presented == self.frames:
                # 某些后端在下一次 present 时才返回最后一帧。
                if self.pending:
                    self.window.update()
                self.timer.start(2)
                return
            if self.outputs.full() or (not self.presented and self.inputs.qsize() < min(4, self.frames)):
                self.timer.start(2)
                return
            try:
                self.current = self.inputs.get_nowait()
            except Empty:
                self.timer.start(2)
                return
            if self.start is None:
                self.start = monotonic()
            ms = self.presented * 1000 / self.fps
            self.recorder.present(self.current, ms)
            self.presented += 1
            self.armed = True
            self.window.update()
        except Exception as exc:
            self.errors.put(exc)
            self.loop.quit()

    def _capture(self):
        if not self.armed:
            return
        try:
            self.armed = False
            if self.chain.currentPixelSize().toTuple() != self.recorder.size:
                raise RuntimeError("录制中屏幕分辨率发生变化，请重新导出")
            if len(self.pending) >= self.max_pending and not self.pending[0].pixelSize.isValid():
                raise RuntimeError("显卡未及时返回录制画面，请确认图形设备可用")
            # QRhi 保存结果指针直到 GPU 完成复制，不能提前释放或复用。
            result = QRhiReadbackResult()
            self.pending.append(result)
            batch = self.rhi.nextResourceUpdateBatch()
            batch.readBackTexture(QRhiReadbackDescription(), result)
            self.chain.currentFrameCommandBuffer().resourceUpdate(batch)
        except Exception as exc:
            self.errors.put(exc)
            self.loop.quit()

    def _presented(self):
        try:
            while self.pending and self.pending[0].pixelSize.isValid() and not self.outputs.full():
                result = self.pending.popleft()
                w, h = self.recorder.size
                data = result.data
                if (result.pixelSize.toTuple() != (w, h) or len(data) != w * h * 4
                        or result.format != QRhiTexture.Format.RGBA8):
                    raise RuntimeError("全屏窗口返回了不支持的录制格式")
                # result.data 的 Python 视图归回读对象所有。队列要独立持有共享存储。
                self.outputs.put_nowait(QByteArray(data))
                self.captured += 1
                if self.captured % 30 == 0:
                    self.progress(.05 + .93 * self.captured / self.frames,
                                  f"正在实时录制 F11 窗口  {self.captured // self.fps} 秒")
            if self.start is None or self.armed or self.timer.isActive():
                return
            wait = self.start + self.presented / self.fps - monotonic()
            self.timer.start(max(0, round(wait * 1000)))
        except Exception as exc:
            self.errors.put(exc)
            self.loop.quit()

    def _watch(self):
        if not self.errors.empty() or self.written == self.frames:
            self.loop.quit()
        elif self.written != self.last_count:
            self.last_count = self.written
            self.active = monotonic()
        elif monotonic() - self.active > (15 if self.written else 120):
            self.errors.put(RuntimeError("实时录制没有收到连续的播放画面"))
            self.loop.quit()

    def record(self, source, pipe):
        self.last_count = 0
        self.active = monotonic()
        watchdog = QTimer()
        watchdog.timeout.connect(self._watch)
        reader = Thread(target=self._read, args=(iter(source),), name="player-input")
        writer = Thread(target=self._write, args=(pipe,), name="movie-encoder")
        self.window.afterRendering.connect(self._capture, Qt.DirectConnection)
        self.window.afterFrameEnd.connect(self._presented, Qt.DirectConnection)
        try:
            reader.start()
            writer.start()
            watchdog.start(250)
            self.timer.start(0)
            self.loop.exec()
        finally:
            self.timer.stop()
            watchdog.stop()
            self.window.afterRendering.disconnect(self._capture)
            self.window.afterFrameEnd.disconnect(self._presented)
            self.stop.set()
            if self.pending:
                self.rhi.finish()
            reader.join()
            writer.join()
        if not self.errors.empty():
            raise self.errors.get()
        if not self.presented == self.captured == self.written == self.frames:
            raise RuntimeError(f"实时录制提前结束，写入了 {self.written}/{self.frames} 帧")
        seconds = monotonic() - self.start
        print(f"实时录制完成  {self.written} 帧，耗时 {seconds:.2f} 秒", flush=True)
