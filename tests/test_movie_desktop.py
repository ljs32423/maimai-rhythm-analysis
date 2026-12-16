"""离屏检查桌面成片入口。模拟录制进程及预览窗口，不使用真实端口。"""
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QPointF, QTimer, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest

from mra.desktop.__main__ import create_window
from mra.desktop.preferences import Preferences
from mra.desktop.viewer_clock import ViewerClock
from mra.desktop.workspace import Workspace
from mra.difficulty import movie_cover_paths, movie_path
from mra.export_movie import export_covers
from mra.movie_settings import MovieSettings
from mra.strip_sizing import export_height
from mra.web_jobs import AnalysisJob


class MovieDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])
        cls.addClassCleanup(cls.app.setQuitOnLastWindowClosed, cls.app.quitOnLastWindowClosed())
        cls.app.setQuitOnLastWindowClosed(False)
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
        self.ws.close()
        self.win.close()
        self.engine.deleteLater()
        QCoreApplication.sendPostedEvents(self.engine, QEvent.DeferredDelete)
        self.ws.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QCoreApplication.processEvents()
        gc.collect()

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
        check.stop()
        timeout.stop()
        check.timeout.disconnect()
        timeout.timeout.disconnect()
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

    def test_movie_settings_round_trip_and_reach_single_recording(self):
        self.win.resize(self.win.minimumWidth(), self.win.minimumHeight())
        player = self.win.findChild(QQuickItem, "player")
        player.setProperty("zoom", 1.25)
        self.win.findChild(QQuickItem, "sourceButton").clicked.emit()
        self.click("导出设置", self.win.findChild(QObject, "playbackOptions"))
        panel = self.win.findChild(QObject, "movieSettingsDialog")
        self.wait_for(lambda: panel.property("opened"))
        self.assertTrue(self.win.property("blocked"))

        def field(name):
            return panel.findChild(QQuickItem, "movie" + name)

        self.assertEqual(field("Fps").property("text"), "60")
        field("Resolution").setProperty("currentIndex", 5)
        field("Width").setProperty("text", "1601")
        field("Height").setProperty("text", "900")
        field("Fps").setProperty("text", "30")
        field("Quality").setProperty("currentIndex", 3)
        field("StripMode").setProperty("currentIndex", 1)
        field("StripHeight").setProperty("text", "120")
        field("KeyVolume").setProperty("text", "0")
        field("KeyVolume").textEdited.emit()
        self.win.grabWindow()
        self.assertLess(panel.property("height"), self.win.height())
        self.assertEqual(field("KeySlider").property("value"), 0.)
        self.click("保存设置", panel)
        self.assertIn("偶数", panel.property("error"))
        self.assertEqual(self.ws.preferences.movie_settings, MovieSettings())
        field("Width").setProperty("text", "1600")
        self.click("保存设置", panel)
        self.assertFalse(panel.property("visible"), panel.property("error"))
        expected = MovieSettings(1600, 900, 30, "maximum", 120, 0)
        self.assertEqual(Preferences(self.root).movie_settings, expected)
        self.assertEqual(Preferences(self.output).movie_settings, MovieSettings())
        self.assertEqual(player.property("zoom"), 1.25)
        self.export.clicked.emit()
        self.choose(self.output)
        self.wait_for(lambda: self.submit.called)
        self.assertEqual(self.submit.call_args.kwargs["settings"], expected)
        self.assertEqual(self.ws.job["stripHeight"], 120)
        self.assertEqual(self.ws.job["fps"], 30)
        self.assertEqual(self.ws.job["videoSize"], "1600 × 900")
        self.assertEqual(self.ws.job["keyVolume"], 0)

    def test_movie_settings_cancel_and_restore_from_runtime_and_batch(self):
        self.win.home(False)
        self.win.findChild(QQuickItem, "openSettings").clicked.emit()
        settings = self.win.findChild(QObject, "settingsDialog")
        self.click("导出设置", settings)
        panel = self.win.findChild(QObject, "movieSettingsDialog")
        panel.findChild(QQuickItem, "movieResolution").setProperty("currentIndex", 2)
        panel.findChild(QQuickItem, "movieFps").setProperty("text", "90")
        self.click("保存设置", panel)
        self.assertEqual(self.ws.preferences.movie_settings, MovieSettings(1920, 1080, 90))
        settings.close()
        self.ws.batch.selectMode(True)
        queue = self.win.findChild(QObject, "batchDialog")
        queue.open()
        self.click("导出设置", queue)
        self.assertEqual(panel.findChild(QQuickItem, "movieFps").property("text"), "90")
        self.click("恢复默认", panel)
        self.click("取消", panel)
        self.assertEqual(self.ws.preferences.movie_settings.fps, 90)
        self.click("导出设置", queue)
        self.click("恢复默认", panel)
        self.click("保存设置", panel)
        self.assertEqual(self.ws.preferences.movie_settings, MovieSettings())
        self.assertTrue(queue.property("visible"))

    def test_player_toolbar_without_cover_button_fits_minimum_window(self):
        self.win.resize(self.win.minimumWidth(), self.win.minimumHeight())
        self.win.grabWindow()
        row = self.export.parentItem()
        buttons = [item for item in row.childItems() if item.isVisible() and hasattr(item, "clicked")]
        self.assertIsNone(self.win.findChild(QQuickItem, "exportCovers"))
        self.assertEqual([item.property("glyph") for item in buttons], ["grid", "download", "settings", "expand"])
        edge = 0
        for item in sorted(buttons, key=lambda button: button.x()):
            self.assertGreaterEqual(item.x(), edge)
            self.assertGreater(item.width(), 0)
            edge = item.x() + item.width()
        self.assertLessEqual(edge, row.width() + 1)

    def test_cover_export_keeps_preview_and_existing_video(self):
        video = movie_path(self.folder, 5, self.ws.song["title"], self.output)
        video.write_bytes(b"my movie")
        self.win.findChild(QQuickItem, "player").exportCovers.emit()
        self.choose(self.output)
        panel = self.win.findChild(QObject, "coverExportDialog")
        self.wait_for(lambda: self.ws.coverJob["status"] != "running")
        self.assertEqual(self.ws.coverJob["status"], "completed", self.ws.coverJob)
        self.assertTrue(panel.property("hasCovers"))
        expected = movie_cover_paths(video)
        self.assertEqual(self.ws.coverJob["coverPaths"], {k: str(v) for k, v in expected.items()})
        self.assertCountEqual(self.output.iterdir(), [video, *expected.values()])
        self.assertEqual(video.read_bytes(), b"my movie")
        self.assertEqual(self.ws.job, {})
        self.assertTrue(self.ws.live.ready)
        self.assertFalse(self.ws.exporting)
        self.viewer.close.assert_not_called()
        self.submit.assert_not_called()
        with patch("mra.desktop.workspace.QDesktopServices.openUrl", return_value=True) as launch:
            self.ws.openCover("16x9", True)
            self.click("打开目录", panel)
            self.assertEqual([Path(c.args[0].toLocalFile()) for c in launch.call_args_list],
                             [expected["16x9"], self.output])

    def test_picker_exports_both_jpegs_and_can_be_reopened_from_the_result(self):
        self.win.resize(self.win.minimumWidth(), self.win.minimumHeight())
        self.win.findChild(QQuickItem, "sourceButton").clicked.emit()
        self.click("封面选段", self.win.findChild(QObject, "playbackOptions"))
        panel = self.win.findChild(QObject, "coverPicker")
        self.wait_for(lambda: panel.property("opened"))
        self.win.grabWindow()
        self.assertLess(panel.property("width"), self.win.width())
        self.assertLess(panel.property("height"), self.win.height())
        self.assertFalse(panel.property("manual"))
        self.click("下一个点", panel)
        self.assertIsNone(self.ws.coverStart)
        self.click("保存并导出封面", panel)
        self.assertEqual(self.ws.coverStart, .5)
        self.choose(self.output)
        self.wait_for(lambda: self.ws.coverJob["status"] != "running")
        self.assertEqual(self.ws.coverJob["status"], "completed", self.ws.coverJob)
        reference = export_covers(self.folder, 5, self.root / "reference", cover_start_seconds=.5)
        for ratio, path in reference.items():
            self.assertEqual(Path(self.ws.coverJob["coverPaths"][ratio]).read_bytes(), path.read_bytes())
        self.click("封面选段", self.win.findChild(QObject, "coverExportDialog"))
        self.wait_for(lambda: panel.property("opened"))
        self.assertTrue(panel.property("manual"))
        self.assertEqual(panel.property("point")["index"], 1)
        self.click("自动选取", panel)
        self.click("保存选段", panel)
        self.assertIsNone(self.ws.coverStart)
        self.submit.assert_not_called()

    def test_select_multiple_difficulties_and_resume_preview_only_after_queue(self):
        batch = self.ws.batch
        batch._timer.setInterval(10)
        self.ws.catalog.cache_path = self.root / "index.json"
        self.win.home(False)
        self.ws.scan()
        self.wait_for(lambda: not self.ws.scanning)
        grid = self.win.findChild(QQuickItem, "library")
        header = grid.property("headerItem")
        header.findChild(QQuickItem, "batchButton").clicked.emit()
        self.assertEqual(batch.mode, "selecting")

        def first_card():
            return next((c for c in grid.property("contentItem").childItems()
                         if c.property("songKey") == self.folder.name), None)

        self.wait_for(first_card)
        card = first_card()
        badge = next(c for c in self._children(card) if c.objectName() == "difficultyBadge4")
        point = badge.mapToScene(QPointF(badge.width() / 2, badge.height() / 2))
        QTest.mouseClick(self.win, Qt.LeftButton, Qt.NoModifier, point.toPoint())
        self.assertEqual(batch.picked(self.folder.name), [4])
        self.win.findChild(QQuickItem, "addResults").clicked.emit()
        self.assertEqual(batch.picked(self.folder.name), [4, 5])
        self.assertTrue(self.win.property("showingLibrary"))
        self.win.findChild(QQuickItem, "showQueue").clicked.emit()
        panel = self.win.findChild(QObject, "batchDialog")
        self.wait_for(lambda: panel.property("opened"))
        self.assertTrue(panel.property("skipExisting"))
        self.click("保留两份", panel)
        self.assertFalse(panel.property("skipExisting"))
        self.click("选择目录并导出", panel)
        first = AnalysisJob("first", self.folder, 4, False, status="running", movie=True)
        self.submit.side_effect = [first, self.job]
        player = self.win.findChild(QQuickItem, "player")
        player.setProperty("zoom", 1.5)
        self.choose(self.output)
        self.wait_for(lambda: self.submit.call_count == 1)
        player.setProperty("zoom", .75)
        self.assertFalse(self.ws.live.ready)
        self.assertFalse(self.ws.export(QUrl.fromLocalFile(str(self.output)), False))
        self.click("后台导出", panel)
        self.assertFalse(panel.property("visible"))
        first.status = "failed"
        first.error = "模拟失败"
        self.wait_for(lambda: self.submit.call_count == 2)
        self.assertFalse(self.ws.live.ready)
        self.viewer.close.assert_called_once()
        self.win.findChild(QQuickItem, "showQueue").clicked.emit()
        self.job.status = "completed"
        self.wait_for(lambda: not batch.running and self.ws.live.ready)
        self.assertEqual(batch.state["failed"], 1)
        self.assertEqual(batch.state["completed"], 1)
        self.assertTrue(panel.findChild(QObject, "retryFailed").property("visible"))
        self.assertEqual([c.args[1] for c in self.submit.call_args_list], [4, 5])
        self.assertEqual([c.kwargs["strip_zoom"] for c in self.submit.call_args_list], [1.5, 1.5])

    def _children(self, item):
        for child in item.childItems():
            yield child
            yield from self._children(child)

    def test_movie_in_selected_directory_can_be_left_in_background_and_opened(self):
        player = self.win.findChild(QQuickItem, "player")
        self.wait_for(lambda: self.win.findChild(QObject, "media").property("seekable"))
        player.jump(1200)
        player.setProperty("rate", .75)
        player.setProperty("zoom", 1.25)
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
                                            output_name=self.ws.job["outputName"], keep_both=True, strip_zoom=1.25,
                                            screen_name=self.win.screen().name(), cover_start_seconds=None)
        self.assertEqual(self.ws.job["stripHeight"], export_height(self.win.screen().size().height(), 1.25))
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
                                            output_name=video.name, keep_both=False, strip_zoom=1.,
                                            screen_name=self.win.screen().name(), cover_start_seconds=None)
        self.assertEqual(video.read_bytes(), b"old")

    def test_existing_cover_alone_requests_confirmation_and_previews_use_numbered_files(self):
        base = movie_path(self.folder, 5, self.ws.song["title"], self.output)
        old = movie_cover_paths(base)["4x3"]
        old.write_bytes(b"existing")
        self.export.clicked.emit()
        self.choose(self.output)
        self.assertTrue(self.confirm.property("visible"))
        self.assertEqual(self.confirm.property("path"), str(old))
        self.submit.assert_not_called()
        self.click("保留两份", self.confirm)
        self.wait_for(lambda: self.submit.called)
        video = base.with_stem(base.stem + " (2)")
        video.write_bytes(b"video")
        paths = movie_cover_paths(video)
        for key, path in paths.items():
            image = QImage(160 if key == "16x9" else 120, 90, QImage.Format_RGB32)
            image.fill(Qt.cyan)
            self.assertTrue(image.save(str(path)))
        self.job.movie_path = str(video)
        self.job.cover_paths = {key: str(path) for key, path in paths.items()}
        self.job.status = "completed"
        self.wait_for(lambda: self.dialog.property("hasCovers"))
        self.assertLess(self.dialog.property("height"), self.win.height())
        self.assertEqual(old.read_bytes(), b"existing")
        previews = {item.objectName(): item for item in self._children(self.dialog.property("contentItem"))
                    if item.objectName().startswith("coverPreview")}
        with patch("mra.desktop.workspace.QDesktopServices.openUrl", return_value=True) as launch:
            for key, path in paths.items():
                self.assertEqual(QUrl(self.ws.job["coverUrls"][key]).toLocalFile(), path.as_posix())
                preview = previews["coverPreview" + key]
                self.assertTrue(preview.isVisible())
                # 缩略图异步解码。等到图片有了实际尺寸再模拟删除，避免 Windows 仍占用 JPG。
                thumbnail = next(item for item in preview.property("contentItem").childItems()
                                 if item.property("source") is not None)
                self.wait_for(lambda: thumbnail.implicitHeight() > 0)
                self.assertAlmostEqual(thumbnail.implicitWidth() / thumbnail.implicitHeight(),
                                       16 / 9 if key == "16x9" else 4 / 3, delta=.01)
                preview.clicked.emit()
                launch.assert_called_with(QUrl.fromLocalFile(str(path)))
            paths["4x3"].unlink()
            self.ws.openCover("4x3")
            self.assertEqual(launch.call_count, 2)

    def test_keep_both_passes_no_replace_option_to_worker(self):
        video = movie_path(self.folder, 5, self.ws.song["title"], self.output)
        video.write_bytes(b"old")
        self.export.clicked.emit()
        self.choose(self.output)
        self.click("保留两份", self.confirm)
        self.wait_for(lambda: self.submit.called)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=video.name, keep_both=True, strip_zoom=1.,
                                            screen_name=self.win.screen().name(), cover_start_seconds=None)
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
                                       output_name=self.ws.job["outputName"], keep_both=True, strip_zoom=1.,
                                       screen_name=self.win.screen().name(), cover_start_seconds=None)
        self.click("停止导出")
        self.wait_for(lambda: self.cancel.called)
        self.cancel.assert_called_once_with(self.job.id)
        self.job.status = "cancelled"
        self.wait_for(lambda: self.ws.live.ready)
        self.assertFalse(self.ws.exporting)

    def test_changing_difficulty_does_not_redirect_movie_or_restart_viewer(self):
        self.assertTrue(self.ws.setCoverStart(0))
        self.export.clicked.emit()
        self.choose(self.output)
        self.assertFalse(self.ws.setCoverStart(2))
        self.click("在后台继续")
        self.ws.select(self.folder.name, 4)
        self.wait_for(lambda: not self.ws.loading and self.ws.job["status"] == "running")
        self.assertEqual(self.ws.job["difficultyName"], "MASTER")
        self.assertIsNone(self.ws.coverStart)
        self.assertFalse(self.ws.live.ready)
        self.submit.assert_called_once_with(self.folder, 5, movie=True, output_dir=self.output,
                                            output_name=self.ws.job["outputName"], keep_both=True, strip_zoom=1.,
                                            screen_name=self.win.screen().name(), cover_start_seconds=0.)
        self.job.status = "failed"
        self.job.error = "录制失败"
        self.wait_for(lambda: self.ws.live.ready)
        self.assertEqual(self.viewer.play.call_args.args[1], 4)
        self.assertEqual(self.export.property("text"), "导出视频")
