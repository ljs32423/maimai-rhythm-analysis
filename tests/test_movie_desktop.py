"""离屏检查桌面成片入口。模拟录制进程及预览窗口，不使用真实端口。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle

from mra.desktop.__main__ import create_window
from mra.desktop.viewer_clock import ViewerClock
from mra.desktop.workspace import Workspace
from mra.difficulty import movie_path
from mra.web_jobs import AnalysisJob


class MovieDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])
        QQuickStyle.setStyle("Basic")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "歌曲 %20 #1"
        self.folder.mkdir()
        self.output = self.root / "解析视频 %20 #2"
        self.output.mkdir()
        (self.folder / "maidata.txt").write_text(
            "&title=录制测试\n&wholebpm=120\n&lv_5=13+\n&inote_5=(120){4}1,2,3,E\n"
            "&lv_4=11\n&inote_4=(120){4}4,5,6,E\n", encoding="utf-8")
        with wave.open(str(self.folder / "track.mp3"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(8000 * 2 * 4))

        self.enterContext(patch("mra.desktop.live.Thumbnail"))
        self.viewer = self.enterContext(patch("mra.desktop.live.ViewerSession")).return_value
        self.viewer.start.return_value = 123
        self.viewer.alive.return_value = True
        self.viewer.play.side_effect = lambda *args: ViewerClock(args[2])
        self.ws = Workspace(self.root)
        self.addCleanup(self.ws.close)
        self.ws._timer.setInterval(10)
        self.job = AnalysisJob("id", self.folder, 5, False, status="running", movie=True,
                               step="正在合成视频", progress=.65)
        self.submit = self.enterContext(patch.object(self.ws._jobs, "submit", return_value=self.job))
        self.cancel = self.enterContext(patch.object(self.ws._jobs, "cancel"))
        self.engine, self.win = create_window(self.ws)
        self.addCleanup(self.dispose_window)
        self.win.show()
        self.win.openSong(self.folder.name)
        self.wait_for(lambda: self.ws.live.ready)
        self.export = self.win.findChild(QQuickItem, "export")
        self.dialog = self.win.findChild(QObject, "exportDialog")
        self.confirm = self.win.findChild(QObject, "confirmOverwrite")

    def dispose_window(self):
        self.win.close()
        self.engine.deleteLater()
        QCoreApplication.sendPostedEvents(self.engine, QEvent.DeferredDelete)

    def wait_for(self, predicate):
        loop = QEventLoop()
        check = QTimer(interval=10)
        check.timeout.connect(lambda: loop.quit() if predicate() else None)
        check.start()
        timeout = QTimer(interval=8000, singleShot=True)
        timeout.timeout.connect(loop.quit)
        timeout.start()
        if not predicate():
            loop.exec()
        self.assertTrue(predicate(), f"等待操作超时 {self.ws.errorText} {self.ws.job}")

    def click(self, name, dialog=None):
        for item in (dialog or self.dialog).findChildren(QQuickItem):
            if item.isVisible() and item.isEnabled() and item.property("text") == name and hasattr(item, "clicked"):
                item.clicked.emit()
                return
        self.fail(f"找不到可用按钮 {name}")

    @property
    def picker(self):
        return next((dialog for dialog in self.win.findChildren(QObject, "exportFolderDialog")
                     if dialog.property("visible")), None)

    def choose(self, output):
        picker = self.picker
        self.assertIsNotNone(picker)
        picker.setProperty("selectedFolder", QUrl.fromLocalFile(str(output)))
        picker.accept()

    def test_dismiss_or_invalid_directory_keeps_preview(self):
        self.export.clicked.emit()
        self.assertIsNotNone(self.picker)
        self.assertTrue(self.win.property("blocked"))
        self.assertFalse(self.dialog.property("visible"))
        self.picker.reject()
        self.assertFalse(self.win.property("blocked"))
        self.assertFalse(self.ws.export(QUrl(), False))
        self.assertFalse(self.ws.export(QUrl.fromLocalFile(str(self.output / "missing")), False))
        self.assertEqual(self.ws.job, {})
        self.assertTrue(self.ws.live.ready)
        self.viewer.close.assert_not_called()
        self.submit.assert_not_called()

    def test_movie_in_selected_directory_can_be_left_in_background_and_opened(self):
        player = self.win.findChild(QQuickItem, "player")
        self.wait_for(lambda: self.win.findChild(QObject, "media").property("seekable"))
        player.jump(1200)
        player.setProperty("rate", .75)
        self.wait_for(lambda: not self.ws.live.busy)
        self.export.clicked.emit()
        self.choose(self.output)
        self.wait_for(lambda: self.ws.job.get("step") == self.job.step)
        self.assertTrue(self.viewer.close.called)
        self.assertFalse(self.ws.live.ready)
        self.assertTrue(self.dialog.property("running"))
        self.assertEqual(self.ws.job["progress"], .65)
        self.assertEqual(self.ws.job["outputDir"], str(self.output))
        self.click("在后台继续")
        self.assertFalse(self.dialog.property("visible"))
        self.export.clicked.emit()
        self.assertIsNone(self.picker)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=self.ws.job["outputName"], keep_both=True)
        video = movie_path(self.folder, 5, self.ws.song["title"], output_dir=self.output)
        video.write_bytes(b"mp4")
        self.job.movie_path = str(video)
        self.job.status = "completed"
        self.wait_for(lambda: self.ws.live.ready)
        self.assertEqual(self.viewer.play.call_args.args[2:4], (1200, .75))
        self.assertEqual(self.export.property("text"), "查看成片")
        self.assertEqual(self.dialog.findChild(QObject, "exportDetails").property("text"), str(video))
        self.click("重新导出")
        self.assertEqual(Path(self.picker.property("currentFolder").toLocalFile()), self.output)
        self.choose(self.output)
        self.assertTrue(self.confirm.property("visible"))
        self.assertEqual(self.confirm.property("path"), str(video))
        self.click("取消", self.confirm)
        self.assertEqual(self.ws.job["status"], "completed")
        self.assertTrue(self.dialog.property("visible"))
        with patch("mra.desktop.workspace.QDesktopServices.openUrl") as launch:
            self.click("播放视频")
            self.export.clicked.emit()
            self.click("打开目录")
            self.assertEqual([Path(c.args[0].toLocalFile()) for c in launch.call_args_list],
                             [video, video.parent])
        self.submit.assert_called_once()

    def test_existing_file_requires_confirmation_before_handoff(self):
        video = movie_path(self.folder, 5, self.ws.song["title"], output_dir=self.output)
        video.write_bytes(b"old")
        self.export.clicked.emit()
        self.choose(self.output)
        self.assertTrue(self.confirm.property("visible"))
        self.viewer.close.assert_not_called()
        self.submit.assert_not_called()
        self.click("覆盖并导出", self.confirm)
        self.wait_for(lambda: self.submit.called)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=video.name, keep_both=False)
        self.assertEqual(video.read_bytes(), b"old")

    def test_keep_both_passes_no_replace_option_to_worker(self):
        video = movie_path(self.folder, 5, self.ws.song["title"], self.output)
        video.write_bytes(b"old")
        self.export.clicked.emit()
        self.choose(self.output)
        self.click("保留两份", self.confirm)
        self.wait_for(lambda: self.submit.called)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=video.name, keep_both=True)
        self.assertEqual(video.read_bytes(), b"old")

    def test_release_is_nonblocking_and_can_be_cancelled_before_submit(self):
        allow = Event()
        self.addCleanup(allow.set)
        self.viewer.close.side_effect = lambda: allow.wait(5)
        self.export.clicked.emit()
        self.choose(self.output)
        self.assertTrue(self.ws.exporting)
        self.click("停止导出")
        self.assertEqual(self.ws.job["status"], "cancelled")
        allow.set()
        self.wait_for(lambda: self.ws.live.ready)
        self.submit.assert_not_called()

    def test_submit_failure_retry_and_cancel_restore_viewer(self):
        self.submit.side_effect = [RuntimeError("无法启动录制"), self.job]
        self.export.clicked.emit()
        self.choose(self.output)
        self.wait_for(lambda: self.ws.live.ready)
        self.assertEqual(self.ws.job["status"], "failed")
        self.assertEqual(self.dialog.findChild(QObject, "exportDetails").property("text"), "无法启动录制")
        self.click("重试")
        other = self.root / "其他目录"
        other.mkdir()
        self.choose(other)
        self.wait_for(lambda: self.ws.job["status"] == "running")
        self.submit.assert_called_with(self.folder, 5, movie=True, output_dir=other,
                                       output_name=self.ws.job["outputName"], keep_both=True)
        self.click("停止导出")
        self.wait_for(lambda: self.cancel.called)
        self.cancel.assert_called_once_with(self.job.id)
        self.job.status = "cancelled"
        self.wait_for(lambda: self.ws.live.ready)
        self.assertFalse(self.ws.exporting)

    def test_changing_difficulty_does_not_redirect_movie_or_restart_viewer(self):
        self.export.clicked.emit()
        self.choose(self.output)
        self.click("在后台继续")
        self.ws.select(self.folder.name, 4)
        self.wait_for(lambda: not self.ws.loading and self.ws.job["status"] == "running")
        self.assertEqual(self.ws.job["difficultyName"], "MASTER")
        self.assertFalse(self.ws.live.ready)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=self.ws.job["outputName"], keep_both=True)
        self.job.status = "failed"
        self.job.error = "录制失败"
        self.wait_for(lambda: self.ws.live.ready)
        self.assertEqual(self.viewer.play.call_args.args[1], 4)
        self.assertEqual(self.export.property("text"), "导出视频")
