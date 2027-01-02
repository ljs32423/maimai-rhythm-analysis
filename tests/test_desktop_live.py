"""离屏加载桌面 QML 和曲库。仅模拟 Windows 预览进程与 DWM 窗口。"""
import gc
import os
import re
from ctypes import addressof
from ctypes.wintypes import MSG
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QGuiApplication, QWheelEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtTest import QTest

from mra.desktop.__main__ import (
    HTMAXBUTTON, WM_CANCELMODE, WM_CAPTURECHANGED, WM_LBUTTONUP, WM_NCLBUTTONDOWN, WM_NCLBUTTONUP,
    _MaximizeButton, create_window,
)
from mra.desktop.viewer_clock import ViewerClock
from mra.desktop.workspace import Workspace
from mra.difficulty import DIFFICULTY_NAMES, sweep_json_path, sweep_maidata_path
from mra.sweeps import SweepEdits
from mra.song_store import read_sweep


SCORE = """&title=离屏试听
&first=0.25
&wholebpm=120
&lv_4=11
&inote_4=(120){4}3,4,5,E
&lv_5=13+
&inote_5=(120){4}1,2/3,4,5,E
"""


class DesktopLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QUICK_BACKEND", "software")
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])
        # 各用例复用同一个应用。关闭上一扇窗口不应让下一个事件循环提前退出。
        cls.addClassCleanup(cls.app.setQuitOnLastWindowClosed, cls.app.quitOnLastWindowClosed())
        cls.app.setQuitOnLastWindowClosed(False)
        QQuickStyle.setStyle("Basic")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.folder = root / "试听 %20 #1"
        self.folder.mkdir()
        (self.folder / "maidata.txt").write_text(SCORE, encoding="utf-8")
        # Qt 按文件头探测格式。使用可定位的静音 WAV，保留曲库约定的 track.mp3 文件名。
        with wave.open(str(self.folder / "track.mp3"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(8000 * 2 * 6))

        self.thumbnail = self.stub("Thumbnail").return_value
        self.factory = self.stub("ViewerSession")
        self.session = self.factory.return_value
        self.session.start.return_value = 123
        self.session.alive.return_value = True
        self.session.play.side_effect = lambda *args: ViewerClock(args[2])
        self.session.resume.return_value = ViewerClock(0)
        self.session.pause.return_value = ViewerClock(0)
        self.session.audio.return_value = None
        self.session.keep_alive.return_value = None

        self.ws = Workspace(root)
        self.ws.catalog.cache_path = root / "cache.json"
        self.live = self.ws.live
        self.addCleanup(self.ws.close)
        self.engine, self.win = create_window(self.ws)
        self.addCleanup(self.dispose_window)
        self.player = self.win.findChild(QQuickItem, "player")
        self.viewport = self.win.findChild(QQuickItem, "viewerViewport")
        self.media = self.win.findChild(QObject, "media")
        self.win.show()
        self.assertTrue(QTest.qWaitForWindowActive(self.win))

    def stub(self, name):
        patcher = patch("mra.desktop.live." + name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def dispose_window(self):
        # 和桌面应用退出时相同，先停止后台会话，再销毁 QML 和上下文。
        self.ws.close()
        self.win.close()
        self.engine.deleteLater()
        QCoreApplication.sendPostedEvents(self.engine, QEvent.DeferredDelete)
        self.ws.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QCoreApplication.processEvents()
        gc.collect()

    def wait_for(self, condition):
        if condition():
            return
        loop = QEventLoop()
        timer = QTimer(interval=10)
        timer.timeout.connect(lambda: loop.quit() if condition() else None)
        timer.start()
        timeout = QTimer(interval=6000, singleShot=True)
        timeout.timeout.connect(loop.quit)
        timeout.start()
        loop.exec()
        timer.stop()
        timeout.stop()
        timer.timeout.disconnect()
        timeout.timeout.disconnect()
        self.assertTrue(condition(), f"等待桌面实时预览超时 {self.ws.errorText} {self.live.error}")

    def choose_song(self):
        self.ws.scan()
        self.wait_for(lambda: not self.ws.scanning)
        self.assertTrue(self.win.property("showingLibrary"))
        self.factory.assert_not_called()
        grid = self.win.findChild(QQuickItem, "library")

        def first_card():
            return next((item for item in grid.property("contentItem").childItems()
                         if item.property("songKey") == self.folder.name), None)

        self.wait_for(first_card)
        card = first_card()
        point = card.mapToScene(QPointF(card.width() / 2, card.height() / 2))
        QTest.mouseClick(self.win, Qt.LeftButton, Qt.NoModifier, point.toPoint())
        self.assertEqual(self.ws.selected, self.folder.name)

    def load(self):
        self.choose_song()
        self.wait_for(lambda: not self.ws.scanning and not self.ws.loading and not self.live.busy)
        self.assertEqual(self.ws.errorText, "")
        self.wait_for(lambda: self.media.property("seekable"))

    def open_options(self):
        self.win.findChild(QQuickItem, "sourceButton").clicked.emit()
        menu = self.win.findChild(QObject, "playbackOptions")
        self.wait_for(lambda: menu.property("opened"))
        return [item for item in menu.findChildren(QQuickItem) if item.isVisible()]

    def click_item(self, item):
        point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        QTest.mouseMove(self.win, point)
        QTest.mouseClick(self.win, Qt.LeftButton, Qt.NoModifier, point)
        QCoreApplication.processEvents()

    def type_height(self, field, digits):
        self.click_item(field)
        self.assertTrue(field.hasActiveFocus())
        QTest.keyClick(self.win, Qt.Key_A, Qt.ControlModifier)
        for digit in digits:
            QTest.keyClick(self.win, Qt.Key(ord(digit)))
        self.assertEqual(field.property("text"), digits)

    def test_playback_options_show_viewer_without_source_choices(self):
        self.load()
        items = self.open_options()
        labels = {item.property("text") for item in items}
        self.assertTrue({"MajdataViewX", "键音", "音符流速", "轨道高度", "上一首", "下一首"} <= labels)
        self.assertTrue({"实时简图", "已录视频", "重试 MajdataViewX", "A–B 循环"}.isdisjoint(labels))
        self.assertFalse(any(item.property("text") == "MajdataViewX" and hasattr(item, "clicked")
                             for item in items))

    def test_initial_frame_and_seek_use_one_viewer(self):
        self.load()
        self.assertTrue(self.live.ready)
        self.assertTrue(self.player.property("nativeView"))
        self.assertFalse(self.player.property("playing"))
        self.assertTrue(self.viewport.isVisible())
        self.assertIsNone(self.win.findChild(QQuickItem, "circle"))
        self.session.play.assert_called_once_with(self.folder, 5, 0, 1, 7.5, .7, True, True)
        self.assertEqual(self.thumbnail.show.call_args.args[1], 123)

        self.player.jump(1500)
        self.wait_for(lambda: not self.live.busy)
        self.assertEqual(self.session.play.call_args.args[2], 1500)
        self.assertEqual(self.player.property("chartMs"), 1250)
        self.factory.assert_called_once()
        self.session.close.assert_not_called()
        self.assertFalse((self.folder / "outputs").exists())

    def test_analysis_layout_and_return_to_library(self):
        self.win.resize(1420, 930)
        self.load()
        strip = self.win.findChild(QQuickItem, "strip")
        controls = self.win.findChild(QQuickItem, "analysisControls")
        self.assertEqual(strip.width(), 1420)
        self.assertEqual(strip.height(), 162)
        self.assertEqual(strip.y() + strip.height(), self.win.height())
        self.assertEqual(self.viewport.width(), 768)
        self.assertEqual(self.viewport.height(), self.viewport.width())
        right = self.viewport.mapToScene(QPointF(self.viewport.width(), 0)).x()
        self.assertLess(right, controls.mapToScene(QPointF()).x())
        self.assertEqual(self.ws.song["measureCount"], 1)
        self.player.jump(1500)
        self.wait_for(lambda: not self.live.busy)
        QTest.keyClick(self.win, Qt.Key.Key_Escape)
        self.wait_for(lambda: self.win.property("showingLibrary"))
        self.assertFalse(self.viewport.isVisible())
        self.thumbnail.hide.assert_called()
        self.win.findChild(QQuickItem, "catalog").browse.emit()
        self.wait_for(self.viewport.isVisible)
        self.assertEqual(self.player.property("clockMs"), 1500)
        self.factory.assert_called_once()

    def test_black_background_and_centered_viewport_on_width_only_resize(self):
        self.assertEqual(self.win.color().name(), "#000000")
        self.win.resize(1420, 810)
        self.load()
        self.assertEqual(self.win.color().name(), "#000000")
        side = self.viewport.width()
        self.thumbnail.show.reset_mock()
        self.win.resize(1600, 810)
        QCoreApplication.processEvents()
        self.assertEqual(self.viewport.width(), side)
        point = self.viewport.mapToScene(QPointF())
        expected = tuple(round(v * self.win.devicePixelRatio()) for v in (point.x(), point.y(), side, side))
        self.thumbnail.show.assert_called()
        self.assertEqual(self.thumbnail.show.call_args.args[2:], expected)

    def test_preview_and_controls_shift_together_without_moving_the_strip(self):
        self.win.resize(1440, 810)
        self.load()
        controls = self.win.findChild(QQuickItem, "analysisControls")
        strip = self.win.findChild(QQuickItem, "strip")
        for width, height in ((1440, 810), (1420, 930), (1040, 660), (1040, 930), (1920, 810)):
            with self.subTest(width=width, height=height):
                self.win.resize(width, height)
                QCoreApplication.processEvents()
                left = self.viewport.mapToScene(QPointF()).x()
                card = controls.mapToScene(QPointF()).x()
                right = width - card - controls.width()
                self.assertGreaterEqual(left, 4)
                self.assertGreater(card, left + self.viewport.width())
                self.assertEqual(strip.mapToScene(QPointF()).x(), 0)
                self.assertEqual(strip.width(), width)
                if width == 1440:
                    # 1440 × 810 的原始圆盘与卡片分别从 x=132 和 x=937 开始。
                    self.assertAlmostEqual(left, 89, delta=1)
                    self.assertAlmostEqual(card, 894, delta=1)
                    self.assertEqual(self.viewport.width(), 664)
                elif width == 1420:
                    self.assertAlmostEqual(left, right, delta=2)
                elif width == 1040:
                    self.assertAlmostEqual(right, 31, delta=1)
                else:
                    self.assertAlmostEqual(right, width * .06, delta=1)

    def test_strip_height_drag_reset_and_rate_do_not_move_the_clock(self):
        self.win.resize(1440, 810)
        self.load()
        self.player.jump(750)
        self.wait_for(lambda: not self.live.busy)
        self.session.play.reset_mock()
        strip = self.win.findChild(QQuickItem, "strip")
        handle = self.win.findChild(QQuickItem, "stripResize")
        self.assertEqual(strip.height(), 146)
        initial_scale = strip._readout.layout.scale_x
        self.assertEqual(strip._readout.layout.zoom, 1.)
        point = handle.mapToScene(QPointF(600, 3)).toPoint()
        end = point - QPointF(0, 36).toPoint()
        QTest.mousePress(self.win, Qt.LeftButton, Qt.NoModifier, point)
        QTest.mouseMove(self.win, end)
        QTest.mouseRelease(self.win, Qt.LeftButton, Qt.NoModifier, end)
        self.assertEqual(strip.height(), 182)
        self.assertAlmostEqual(self.player.property("zoom"), 182 / 146)
        self.assertTrue(self.win.findChild(QQuickItem, "stripHeightPanel").isVisible())
        self.assertEqual(self.win.findChild(QQuickItem, "stripHeightQuickInput").property("text"), "182")
        self.assertEqual(self.win.findChild(QQuickItem, "stripHeightInput").property("text"), "182")
        self.assertAlmostEqual(strip._readout.layout.scale_x, initial_scale * 182 / 146)
        self.assertAlmostEqual(self.ws.preferences.initialPlayback["zoom"], 182 / 146)
        self.assertEqual(self.viewport.height() + strip.height(), 810)
        QTest.mouseDClick(self.win, Qt.LeftButton, Qt.NoModifier,
                          handle.mapToScene(QPointF(600, 3)).toPoint())
        self.assertEqual(self.player.property("zoom"), 1.)
        self.assertEqual(strip.height(), 146)
        self.assertAlmostEqual(strip._readout.layout.scale_x, initial_scale)
        self.session.play.assert_not_called()
        layout = strip._readout.layout
        for rate in (2., .25, 1.5, 1.):
            self.player.setProperty("rate", rate)
            self.assertEqual(self.player.property("rate"), rate)
            self.assertIs(strip._readout.layout, layout)
            self.assertAlmostEqual(layout.scale_x, initial_scale)
        self.assertEqual(strip.height(), 146)
        self.assertEqual(self.player.property("clockMs"), 750)
        self.assertEqual(strip.positionMs, 500)

    def test_strip_height_input_syncs_with_options_and_clamps_on_small_windows(self):
        self.win.resize(1440, 810)
        self.load()
        strip = self.win.findChild(QQuickItem, "strip")
        quick = self.win.findChild(QQuickItem, "stripHeightQuickInput")
        field = self.win.findChild(QQuickItem, "stripHeightInput")
        self.session.play.reset_mock()
        self.player.setProperty("immersive", True)
        QTest.mouseMove(self.win, strip.mapToScene(QPointF(500, 3)).toPoint())
        self.wait_for(quick.isVisible)
        self.type_height(quick, "173")
        self.assertFalse(self.win.property("hotkeys"))
        QTest.keyClick(self.win, Qt.Key_Return)
        self.assertEqual(strip.height(), 173)
        self.assertEqual(field.property("text"), "173")
        self.assertTrue(self.win.property("hotkeys"))
        self.assertAlmostEqual(self.ws.preferences.initialPlayback["zoom"], 173 / 146)

        self.player.setProperty("immersive", False)
        self.open_options()
        self.type_height(field, "171")
        QTest.keyClick(self.win, Qt.Key_Up)
        self.assertEqual(strip.height(), 172)
        QTest.keyClick(self.win, Qt.Key_Down)
        self.assertEqual(strip.height(), 171)
        QTest.keyClick(self.win, Qt.Key_Return)
        self.click_item(self.win.findChild(QQuickItem, "stripHeightMinus"))
        self.assertEqual(strip.height(), 170)
        self.click_item(self.win.findChild(QQuickItem, "stripHeightPlus"))
        self.assertEqual(quick.property("text"), "171")
        self.type_height(field, "999")
        QTest.keyClick(self.win, Qt.Key_Return)
        self.assertEqual(strip.height(), 290)
        self.assertFalse(self.win.findChild(QQuickItem, "stripHeightPlus").isEnabled())
        self.win.resize(1040, 660)
        QCoreApplication.processEvents()
        self.assertEqual(field.property("text"), "140")
        self.win.resize(1440, 810)
        QCoreApplication.processEvents()
        self.assertEqual(field.property("text"), "290")
        self.type_height(field, "1")
        QTest.keyClick(self.win, Qt.Key_Return)
        self.assertEqual(strip.height(), 73)
        self.click_item(self.win.findChild(QQuickItem, "resetStripHeight"))
        self.assertEqual(strip.height(), 146)
        self.assertEqual(self.player.property("zoom"), 1)
        self.session.play.assert_not_called()

    def test_height_input_escape_cancels_and_click_outside_confirms(self):
        self.win.resize(1440, 810)
        self.load()
        strip = self.win.findChild(QQuickItem, "strip")
        field = self.win.findChild(QQuickItem, "stripHeightQuickInput")
        QTest.mouseMove(self.win, strip.mapToScene(QPointF(700, 3)).toPoint())
        self.wait_for(field.isVisible)
        self.type_height(field, "175")
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.assertEqual(strip.height(), 146)
        self.assertEqual(field.property("text"), "146")
        self.assertFalse(self.win.property("showingLibrary"))
        self.type_height(field, "149")
        self.click_item(self.viewport)
        self.assertEqual(strip.height(), 149)
        self.wait_for(lambda: not field.isVisible())
        self.assertTrue(self.win.property("hotkeys"))

    def test_height_panel_clears_controls_and_entire_native_viewer_at_maximum_height(self):
        self.load()
        strip = self.win.findChild(QQuickItem, "strip")
        panel = self.win.findChild(QQuickItem, "stripHeightPanel")
        controls = self.win.findChild(QQuickItem, "analysisControls")
        self.player.setProperty("zoom", 2.)
        for size in ((1040, 660), (1040, 780), (1440, 810), (1420, 930)):
            with self.subTest(size=size):
                self.win.resize(*size)
                QCoreApplication.processEvents()
                QTest.mouseMove(self.win, strip.mapToScene(QPointF(550, 3)).toPoint())
                self.wait_for(panel.isVisible)
                origin = panel.mapToScene(QPointF())
                self.assertGreater(origin.x(), self.viewport.mapToScene(QPointF(self.viewport.width(), 0)).x())
                self.assertGreaterEqual(origin.y(), controls.mapToScene(QPointF(0, controls.height())).y())
                self.assertLess(origin.y() + panel.height(), strip.y())

    def test_difficulty_button_stays_visible_in_fullscreen_and_switches_chart(self):
        self.load()
        self.player.setProperty("immersive", True)
        button = self.win.findChild(QQuickItem, "difficulty")
        arrow = self.win.findChild(QQuickItem, "difficultyArrow")
        self.assertTrue(arrow.isVisible())
        self.assertTrue(button.isEnabled())
        self.assertIn("MASTER", button.property("text"))
        self.click_item(arrow)
        popup = self.win.findChild(QObject, "difficultyList")
        self.wait_for(lambda: popup.property("opened"))
        self.click_item(button)
        self.assertFalse(popup.property("visible"))
        self.click_item(button)
        self.wait_for(lambda: popup.property("opened"))
        choices = {item.objectName(): item for item in popup.property("contentItem").childItems()}
        self.assertEqual(choices["difficultyChoice5"].property("glyph"), "check")
        self.click_item(choices["difficultyChoice4"])
        self.wait_for(lambda: not self.ws.loading and not self.live.busy)
        self.assertFalse(popup.property("visible"))
        self.assertEqual(self.ws.song["difficulty"], 4)
        self.assertIn("EXPERT", button.property("text"))

    def test_single_difficulty_has_no_dropdown(self):
        (self.folder / "maidata.txt").write_text(SCORE.split("&lv_5")[0], encoding="utf-8")
        self.load()
        button = self.win.findChild(QQuickItem, "difficulty")
        self.assertIn("EXPERT", button.property("text"))
        self.assertFalse(button.isEnabled())
        self.assertFalse(self.win.findChild(QQuickItem, "difficultyArrow").isVisible())
        self.click_item(button)
        self.assertFalse(self.win.findChild(QObject, "difficultyList").property("visible"))

    def test_appearance_controls_follow_renderer(self):
        panel = self.win.findChild(QObject, "settingsDialog")
        glass = panel.findChild(QQuickItem, "glassMode")
        lite = panel.findChild(QQuickItem, "liteMode")
        with patch.object(self.ws.editor, "saveChart") as save:
            panel.open()
            self.wait_for(lambda: panel.property("opened"))
            available = self.win.property("glassAvailable")
            self.assertEqual(glass.isEnabled(), available)
            self.assertEqual(glass.property("checked"), available)
            self.assertEqual(lite.property("checked"), not available)
            lite.clicked.emit()
            self.assertFalse(self.win.property("glassEnabled"))
            self.assertFalse(self.ws.preferences.glass)
            self.assertTrue(lite.property("checked"))
            self.ws.preferences.glass = True
            self.assertEqual(self.win.property("glassEnabled"), available)
            panel.close()
            save.assert_not_called()
        self.assertFalse(self.win.property("blocked"))

    def test_collection_lens_keeps_buttons_clickable_across_mode_changes(self):
        header = self.win.findChild(QQuickItem, "library").property("headerItem")
        lens = header.findChild(QQuickItem, "collectionLens")
        row = lens.parentItem().property("current").parentItem()
        tabs = {item.objectName(): item for item in row.childItems()}
        for enabled, key in ((True, "played"), (False, "imports"), (True, "")):
            self.ws.preferences.glass = enabled
            tab = tabs["collection_" + key]
            self.click_item(tab)
            self.assertEqual(self.ws.library.collection, key)
            self.assertTrue(tab.property("checked"))
            self.assertEqual(lens.isVisible(), self.win.property("glassEnabled"))
            if lens.isVisible():
                self.wait_for(lambda: lens.property("travel") == 0 and lens.width() == tab.width()
                              and lens.mapToScene(QPointF()) == tab.mapToScene(QPointF()))
                self.assertGreater(row.z(), lens.z())

    def title_bar_message(self, handler, event, hit=HTMAXBUTTON, hwnd=None):
        msg = MSG(self.win.winId() if hwnd is None else hwnd, event, hit)
        return handler.nativeEventFilter(b"windows_generic_MSG", addressof(msg))

    def test_title_bar_maximize_enters_fullscreen_and_restores_window(self):
        handler = _MaximizeButton(self.win)
        hint = self.win.findChild(QQuickItem, "fullscreenHint")
        normal = self.win.geometry()
        for library, key in ((True, Qt.Key_Escape), (False, Qt.Key_F11)):
            if not library:
                self.load()
            self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONDOWN), (True, 0))
            self.assertEqual(self.win.windowState(), Qt.WindowNoState)
            self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONUP), (True, 0))
            self.wait_for(lambda: self.win.windowState() == Qt.WindowFullScreen)
            self.wait_for(hint.isVisible)
            self.assertFalse(self.win.property("wasMax"))
            self.assertTrue(self.player.property("immersive"))
            QTest.keyClick(self.win, key)
            self.wait_for(lambda: self.win.windowState() == Qt.WindowNoState)
            self.assertFalse(hint.isVisible())
            self.assertEqual(self.win.geometry(), normal)
            self.assertEqual(self.win.property("showingLibrary"), library)

    def test_title_bar_maximize_ignores_cancelled_clicks_and_preserves_native_controls(self):
        handler = _MaximizeButton(self.win)
        for hit in (2, 8, 20):  # 标题栏、最小化、关闭
            self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONDOWN, hit), (False, 0))
        self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONDOWN, hwnd=0), (False, 0))
        for event, hit in ((WM_NCLBUTTONUP, 2), (WM_LBUTTONUP, 0), (WM_CANCELMODE, 0), (WM_CAPTURECHANGED, 0)):
            self.title_bar_message(handler, WM_NCLBUTTONDOWN)
            self.title_bar_message(handler, event, hit)
            self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONUP), (False, 0))
            self.assertEqual(self.win.windowState(), Qt.WindowNoState)

        self.win.findChild(QQuickItem, "filterSongs").clicked.emit()
        self.wait_for(lambda: self.win.property("blocked"))
        self.title_bar_message(handler, WM_NCLBUTTONDOWN)
        self.title_bar_message(handler, WM_NCLBUTTONUP)
        self.assertEqual(self.win.windowState(), Qt.WindowNoState)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: not self.win.property("blocked"))
        self.win.showMaximized()
        self.wait_for(lambda: self.win.windowState() == Qt.WindowMaximized)
        self.assertEqual(self.title_bar_message(handler, WM_NCLBUTTONDOWN), (False, 0))

    def test_fullscreen_hint_times_out_and_returns_on_each_entry(self):
        header = self.win.findChild(QQuickItem, "library").property("headerItem")
        self.assertIsNone(header.findChild(QQuickItem, "libraryFullscreen"))
        hint = self.win.findChild(QQuickItem, "fullscreenHint")
        self.assertFalse(hint.isVisible())
        self.assertIn("按 Esc 退出全屏", [item.property("text") for item in hint.childItems()])
        normal = self.win.geometry()
        QTest.keyClick(self.win, Qt.Key_F11)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowFullScreen)
        self.wait_for(lambda: hint.isVisible() and hint.opacity() == 1)
        self.assertFalse(self.win.property("blocked"))
        self.wait_for(lambda: not hint.isVisible())
        self.assertEqual(self.win.windowState(), Qt.WindowFullScreen)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowNoState)
        self.assertEqual(self.win.geometry(), normal)

        self.win.showMaximized()
        self.wait_for(lambda: self.win.windowState() == Qt.WindowMaximized)
        QTest.keyClick(self.win, Qt.Key_F11)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowFullScreen)
        self.wait_for(hint.isVisible)
        QTest.keyClick(self.win, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(header.findChild(QQuickItem, "search").hasActiveFocus())
        self.assertEqual(self.win.windowState(), Qt.WindowFullScreen)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowMaximized)
        self.assertFalse(hint.isVisible())
        self.assertTrue(self.win.property("showingLibrary"))

    def test_double_click_shows_exit_hint_outside_native_preview(self):
        self.load()
        hint = self.win.findChild(QQuickItem, "fullscreenHint")
        center = self.viewport.mapToScene(self.viewport.boundingRect().center()).toPoint()
        QTest.mouseDClick(self.win, Qt.LeftButton, Qt.NoModifier, center)
        self.wait_for(hint.isVisible)
        right = self.viewport.mapToScene(QPointF(self.viewport.width(), 0)).x()
        self.assertGreaterEqual(hint.x(), right)
        self.assertLessEqual(hint.x() + hint.width(), self.win.width())
        strip = self.win.findChild(QQuickItem, "strip")
        fixed = self.viewport.mapToScene(QPointF()), self.viewport.size(), strip.y(), strip.size()
        QTest.keyClick(self.win, Qt.Key_Plus, Qt.ControlModifier)
        self.win.grabWindow()
        self.assertEqual(self.ws.preferences.uiScale, 110)
        self.assertEqual((self.viewport.mapToScene(QPointF()), self.viewport.size(), strip.y(), strip.size()), fixed)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: not hint.isVisible())
        self.assertFalse(self.win.property("showingLibrary"))

    def test_fullscreen_survives_library_dialog_and_song_navigation(self):
        QTest.keyClick(self.win, Qt.Key_F11)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowFullScreen)
        self.win.findChild(QQuickItem, "filterSongs").clicked.emit()
        self.wait_for(lambda: self.win.property("blocked"))
        QTest.keyClick(self.win, Qt.Key_F11)
        self.assertEqual(self.win.windowState(), Qt.WindowFullScreen)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: not self.win.property("blocked"))
        self.assertEqual(self.win.windowState(), Qt.WindowFullScreen)

        self.load()
        self.assertTrue(self.player.property("immersive"))
        QTest.keyClick(self.win, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(self.win.property("showingLibrary"))
        self.assertEqual(self.win.windowState(), Qt.WindowFullScreen)
        QTest.keyClick(self.win, Qt.Key_F11)
        self.wait_for(lambda: self.win.windowState() == Qt.WindowNoState)

    def test_help_search_and_guides_stay_in_the_dialog(self):
        warnings = []
        connection = self.engine.warnings.connect(lambda issues: warnings.extend(e.toString() for e in issues))
        self.addCleanup(self.engine.warnings.disconnect, connection)
        self.win.resize(1040, 660)
        self.ws.preferences.uiScale, self.ws.preferences.fontScale = 200, 140
        self.win.grabWindow()
        self.assertIsNone(self.win.findChild(QObject, "helpDialog"))
        self.click_item(self.win.findChild(QQuickItem, "libraryHelp"))
        panel = self.win.findChild(QObject, "helpDialog")
        self.wait_for(lambda: panel.property("opened"))
        search = panel.findChild(QQuickItem, "helpSearch")
        results = panel.findChild(QQuickItem, "helpResults")
        self.assertTrue(self.win.property("blocked"))
        self.assertTrue(search.hasActiveFocus())
        self.assertGreater(results.width(), 550)
        self.assertIn("歌曲库", results.property("model")[0]["heading"])
        QTest.keyClick(self.win, Qt.Key_PageDown)
        self.assertGreater(results.property("contentY"), results.property("originY"))
        QTest.keyClick(self.win, Qt.Key_PageUp)
        self.assertAlmostEqual(results.property("contentY"), results.property("originY"))

        def find(query):
            search.setProperty("text", query)
            return results.property("model")

        self.assertIn("分析页", find("f5")[0]["heading"])
        self.assertIn("重做", find("Ctrl + Shift + Z")[0]["title"])
        self.assertEqual([row["title"] for row in find("Ctrl++")], ["放大界面"])
        self.assertNotIn("F11", [key for row in find("F1") for key in row["labels"]])
        self.assertTrue(any(not row["labels"] for row in find("书签")))
        self.assertFalse(find("不存在的帮助内容"))
        QTest.keyClick(self.win, Qt.Key_F, Qt.ControlModifier)
        self.assertEqual(search.property("selectedText"), "不存在的帮助内容")
        self.assertEqual(self.win.findChild(QQuickItem, "search").property("text"), "")
        topics = panel.findChild(QQuickItem, "helpTopic0").parentItem()
        guides = [node for node in topics.childItems() if node.objectName().startswith("helpTopic")
                  and node.property("number")]
        self.assertGreaterEqual(len(guides), 6)
        for guide in guides:
            self.click_item(guide)
            self.assertEqual(search.property("text"), "")
            self.assertEqual(results.property("model")[0]["heading"], guide.property("text"))
            self.assertGreaterEqual(results.property("count"), 4)
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.assertFalse(self.win.property("blocked"))
        self.assertTrue(self.win.property("showingLibrary"))
        self.assertEqual(warnings, [])

    def test_help_follows_the_page_and_does_not_trigger_playback_keys(self):
        self.load()
        self.click_item(self.win.findChild(QQuickItem, "playerHelp"))
        panel = self.win.findChild(QObject, "helpDialog")
        self.wait_for(lambda: panel.property("opened"))
        results = panel.findChild(QQuickItem, "helpResults")
        self.assertIn("播放", results.property("model")[0]["heading"])
        for key in (Qt.Key_Space, Qt.Key_Right, Qt.Key_F11):
            QTest.keyClick(self.win, key)
        self.assertFalse(self.player.property("playing"))
        self.assertEqual(self.player.property("clockMs"), 0)
        self.assertFalse(self.win.property("fullScreen"))
        QTest.keyClick(self.win, Qt.Key_F, Qt.ControlModifier)
        self.assertFalse(self.win.property("showingLibrary"))
        QTest.keyClick(self.win, Qt.Key_F1)
        self.assertTrue(self.win.property("hotkeys"))
        QTest.keyClick(self.win, Qt.Key_F11)
        self.wait_for(lambda: self.win.property("fullScreen"))
        QTest.keyClick(self.win, Qt.Key_F1)
        self.wait_for(lambda: panel.property("opened"))
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.assertFalse(self.win.property("blocked"))
        self.assertTrue(self.win.property("fullScreen"))
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: not self.win.property("fullScreen"))
        self.click_item(self.win.findChild(QQuickItem, "toLibrary"))
        self.assertTrue(self.win.property("showingLibrary"))
        QTest.keyClick(self.win, Qt.Key_F1)
        self.wait_for(lambda: panel.property("opened"))
        self.assertIn("歌曲库", results.property("model")[0]["heading"])
        self.click_item(panel.findChild(QQuickItem, "closeHelp"))
        self.assertFalse(self.win.property("blocked"))

    def test_help_includes_application_shortcuts(self):
        QTest.keyClick(self.win, Qt.Key_F1)
        panel = self.win.findChild(QObject, "helpDialog")
        self.wait_for(lambda: panel.property("opened"))
        results = panel.findChild(QQuickItem, "helpResults")
        labels = {key.replace(" ", "") for row in results.property("model") for key in row["labels"]}
        # 包括 Python 缩放事件、标准保存键、数字输入框和歌曲列表的 Keys 处理。
        required = {"Ctrl+＋", "Ctrl+=", "Ctrl+-", "Ctrl+0", "Ctrl+滚轮", "Ctrl+S",
                    "Enter", "Home", "End", "↑", "↓", "Esc"}
        symbols = {"Space": "空格", "Left": "←", "Right": "→", "Escape": "Esc",
                   "PgUp": "PageUp", "PgDown": "PageDown"}
        for path in (Path(__file__).resolve().parents[1] / "mra/desktop/qml").rglob("*.qml"):
            for value in re.findall(r'\bsequences?\s*:\s*("[^"]+"|\[[^\]]+\])', path.read_text("utf-8")):
                for key in re.findall(r'"([^"]+)"', value):
                    required.add("+".join(symbols.get(part, part) for part in key.split("+")))
        self.assertFalse(required - labels, required - labels)

    def click_filter(self, panel, group, label):
        choices = panel.findChild(QQuickItem, group)
        item = next(child for child in choices.childItems() if child.property("text") == label)
        self.click_item(item)

    def test_filter_preview_presets_and_cross_generation_selection(self):
        self.win.resize(1040, 660)
        lib = self.ws.library
        lib.replace([dict(id=k, title="目标" if k != "C" else "其他", version=v,
                          chart_type="DX", difficulties=[dict(id=5, name="MASTER", level=level)])
                     for k, v, level in [("A", "FiNALE", "14.2"), ("B", "PRiSM", "13.8"), ("C", "PRiSM", "14.4")]])
        self.win.findChild(QQuickItem, "search").setProperty("text", "目标")
        panel = self.win.findChild(QObject, "libraryFilters")
        self.win.findChild(QQuickItem, "filterSongs").clicked.emit()
        self.wait_for(lambda: panel.property("opened"))
        self.click_filter(panel, "filterClassic", "FiNALE")
        self.click_filter(panel, "filterVersion", "PRiSM")
        self.click_filter(panel, "filterDifficulty", "MASTER")
        minimum = panel.findChild(QQuickItem, "levelMin")
        minimum.setProperty("text", "14.0")
        self.wait_for(lambda: panel.property("count") == 1)
        self.assertEqual(lib.rowCount(), 2)
        self.assertEqual(lib.matchedDifficulty("A"), 0)
        panel.findChild(QQuickItem, "presetName").setProperty("text", "跨代紫谱")
        self.click_item(panel.findChild(QQuickItem, "savePreset"))
        self.assertEqual(self.ws.preferences.preset("跨代紫谱"),
                         {"version": ["FiNALE", "PRiSM"], "difficulty": [5], "levelMin": "14.0"})
        minimum.setProperty("text", "10")
        self.wait_for(lambda: panel.property("count") == 2)
        choice = panel.findChild(QQuickItem, "filterPresets")
        choice.setProperty("currentIndex", 1)
        choice.activated.emit(1)
        self.assertEqual(minimum.property("text"), "14.0")
        delete = panel.findChild(QQuickItem, "deletePreset")
        self.click_item(delete)
        self.assertEqual(self.ws.preferences.presetNames, ["跨代紫谱"])
        self.click_item(delete)
        self.assertEqual(self.ws.preferences.presetNames, [])
        self.click_item(panel.findChild(QQuickItem, "applyFilters"))
        self.assertEqual([r["id"] for r in lib.rows], ["A"])
        self.assertEqual(lib.matchedDifficulty("A"), 5)

    def test_browser_zoom_and_font_controls_are_independent(self):
        self.win.resize(1366, 768)
        grid = self.win.findChild(QQuickItem, "library")
        search = self.win.findChild(QQuickItem, "search")
        prefs = self.ws.preferences
        initial_size = self.win.size()
        self.wait_for(lambda: grid.property("columns") == 4)
        old_font = search.property("font").pixelSize()
        search.forceActiveFocus()
        QTest.keyClick(self.win, Qt.Key_Equal, Qt.ControlModifier)
        self.assertEqual(prefs.uiScale, 110)
        self.wait_for(lambda: grid.property("columns") == 3)
        QTest.keyClick(self.win, Qt.Key_Plus, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(prefs.uiScale, 125)
        QTest.keyClick(self.win, Qt.Key_Minus, Qt.ControlModifier | Qt.KeypadModifier)
        self.assertEqual(prefs.uiScale, 110)
        self.assertEqual(search.property("text"), "")
        self.assertEqual(self.win.size(), initial_size)
        self.assertEqual(search.property("font").pixelSize(), old_font)
        QTest.keyClick(self.win, Qt.Key_Comma, Qt.ControlModifier)
        panel = self.win.findChild(QObject, "settingsDialog")
        self.wait_for(lambda: panel.property("opened"))
        self.click_item(panel.findChild(QQuickItem, "fontScaleUp"))
        self.assertEqual((prefs.uiScale, prefs.fontScale), (110, 110))
        self.assertGreater(search.property("font").pixelSize(), old_font)
        QTest.keyClick(self.win, Qt.Key_0, Qt.ControlModifier)
        self.assertEqual((prefs.uiScale, prefs.fontScale), (100, 110))
        self.click_item(panel.findChild(QQuickItem, "uiScaleDown"))
        self.assertEqual((prefs.uiScale, prefs.fontScale), (90, 110))
        self.click_item(panel.findChild(QQuickItem, "resetDisplay"))
        self.assertEqual((prefs.uiScale, prefs.fontScale), (100, 100))
        self.assertEqual(search.property("font").pixelSize(), old_font)
        panel.close()

    def test_zoomed_popups_stay_in_the_window_and_outside_the_disc(self):
        self.win.resize(1040, 660)
        prefs = self.ws.preferences
        panel = self.win.findChild(QObject, "settingsDialog")
        panel.open()
        self.wait_for(lambda: panel.property("opened"))
        for ui, font in ((200, 140), (75, 80), (150, 120), (100, 100)):
            prefs.uiScale, prefs.fontScale = ui, font
            self.win.grabWindow()
            bg = panel.property("background")
            center = bg.mapToScene(bg.boundingRect().center())
            self.assertAlmostEqual(center.x(), self.win.width() / 2, delta=1)
            self.assertAlmostEqual(center.y(), self.win.height() / 2, delta=1)
            self.assertGreaterEqual(min(bg.mapToScene(QPointF()).toTuple()), 0)
        panel.close()
        self.load()
        prefs.uiScale, prefs.fontScale = 200, 140
        self.win.grabWindow()
        right = self.viewport.mapToScene(QPointF(self.viewport.width(), 0)).x()
        for name in ("difficultyList", "navigationPopup", "playbackOptions"):
            popup = self.win.findChild(QObject, name)
            popup.open()
            self.wait_for(lambda: popup.property("opened"))
            self.win.grabWindow()
            bg = popup.property("background")
            corner = bg.mapToScene(QPointF(bg.width(), bg.height()))
            self.assertGreaterEqual(bg.mapToScene(QPointF()).x(), right, name)
            self.assertGreaterEqual(bg.mapToScene(QPointF()).y(), 0, name)
            self.assertLessEqual(corner.x(), self.win.width(), name)
            self.assertLessEqual(corner.y(), self.win.height(), name)
            popup.close()

    def test_zoom_wheel_keeps_the_current_row_and_respects_limits(self):
        self.win.resize(1366, 768)
        grid = self.win.findChild(QQuickItem, "library")
        self.ws.library.replace([dict(id=str(i), difficulties=[]) for i in range(150)])
        prefs = self.ws.preferences
        self.wait_for(lambda: grid.property("count") == 150)
        grid.setProperty("contentY", grid.property("cellHeight") * 5)
        self.win.grabWindow()
        index = grid.indexAt(20, grid.property("contentY") + 1)
        self.assertGreater(index, 0)

        def wheel(delta, modifier=Qt.ControlModifier):
            point = QPointF(320, 380)
            event = QWheelEvent(point, point, QPoint(), QPoint(0, delta), Qt.NoButton, modifier,
                                Qt.ScrollUpdate, False)
            QCoreApplication.sendEvent(self.win, event)
            QCoreApplication.processEvents()

        wheel(60)
        self.assertEqual(prefs.uiScale, 100)
        wheel(60)
        self.assertEqual(prefs.uiScale, 110)
        self.win.grabWindow()
        first = grid.indexAt(20, grid.property("contentY") + 1)
        self.assertLessEqual(first, index)
        self.assertLess(index, first + grid.property("columns"))
        wheel(240)
        self.assertEqual(prefs.uiScale, 150)
        wheel(1200)
        self.assertEqual(prefs.uiScale, 200)
        wheel(-2400)
        self.assertEqual(prefs.uiScale, 75)
        wheel(120, Qt.NoModifier)
        self.assertEqual(prefs.uiScale, 75)
        self.assertEqual(prefs.cardSize, 1)

    def test_analysis_zoom_only_changes_cards_and_keeps_native_geometry(self):
        self.load()
        prefs = self.ws.preferences
        def item(name):
            return self.win.findChild(QQuickItem, name)

        strip = item("strip")
        cards = item("analysisCards")
        toolbar = item("sourceButton").parentItem().parentItem()
        controls = item("analysisControls")

        def bounds(node):
            return (node.mapToScene(QPointF()), node.mapToScene(QPointF(node.width(), node.height())))

        for size, height_scale in (((1040, 660), 1.), ((1040, 780), 1.), ((1366, 768), 2.), ((1920, 1080), 1.)):
            with self.subTest(size=size, height_scale=height_scale):
                self.win.resize(*size)
                self.player.setProperty("zoom", height_scale)
                prefs.uiScale = prefs.fontScale = 100
                self.win.grabWindow()
                fixed = [bounds(node) for node in (self.viewport, strip, toolbar)]
                zoom = self.player.property("zoom")
                for ui, font in ((75, 80), (125, 100), (150, 80), (150, 120), (200, 140), (100, 100)):
                    prefs.uiScale, prefs.fontScale = ui, font
                    self.win.grabWindow()
                    self.assertEqual([bounds(node) for node in (self.viewport, strip, toolbar)], fixed)
                    self.assertEqual(item("toLibrary").property("text"), "歌曲库")
                    self.assertEqual(item("sourceButton").property("text"), "播放选项")
                    row = item("toLibrary").parentItem()
                    for button in row.childItems():
                        content = button.property("contentItem")
                        if content and button.isVisible():
                            self.assertGreaterEqual(button.width(), content.implicitWidth())
                            self.assertLessEqual(button.x() + button.width(), row.width() + 1)
                    self.assertEqual(self.player.property("zoom"), zoom)
                    self.assertEqual(cards.scale(), ui / 100)
                    self.assertGreater(bounds(cards)[0].x(), fixed[0][1].x())
                    self.assertLessEqual(bounds(cards)[1].x(), size[0])
                    self.assertGreaterEqual(bounds(cards)[0].y(), fixed[2][1].y())
                    self.assertLessEqual(bounds(controls)[1].y(), fixed[1][0].y())
                    self.assertLessEqual(bounds(item("difficulty"))[1].y(), bounds(item("songDetails"))[1].y())
                    for name in ("play", "bookmark", "speedInput", "delayInput", "seek"):
                        left, right = bounds(item(name))
                        self.assertGreaterEqual(left.x(), bounds(controls)[0].x(), name)
                        self.assertLessEqual(right.x(), bounds(controls)[1].x() + 1, name)
                        self.assertGreater(right.x(), left.x(), name)

    def test_card_density_and_focus_preserve_playback_layout(self):
        self.win.resize(1366, 768)
        grid = self.win.findChild(QQuickItem, "library")
        size = self.win.findChild(QQuickItem, "cardSize")
        for index, columns in [(0, 5), (2, 3), (1, 4)]:
            size.activated.emit(index)
            self.wait_for(lambda: grid.property("columns") == columns)
            self.assertLessEqual(grid.property("headerItem").height(), 130)
        self.load()
        meta = self.win.findChild(QQuickItem, "songMetadata")
        strip = self.win.findChild(QQuickItem, "strip")
        previous = (strip.size(), self.viewport.size())
        self.click_item(self.win.findChild(QQuickItem, "focusMode"))
        self.assertFalse(meta.isVisible())
        self.assertTrue(self.win.findChild(QQuickItem, "analysisControls").isVisible())
        self.assertEqual(previous, (strip.size(), self.viewport.size()))
        QTest.keyClick(self.win, Qt.Key_I, Qt.ControlModifier)
        self.assertTrue(meta.isVisible())

    def test_hover_preview_uses_chart_offset_and_delay_without_seeking(self):
        (self.folder / "maidata.txt").write_text(SCORE.replace("1,2/3,4,5,E", "1,2/3,4,5,6,7,8,1,2,3,4,5,E"), encoding="utf-8")
        self.load()
        seek = self.win.findChild(QQuickItem, "seek")
        preview = self.win.findChild(QQuickItem, "seekPreview")
        point = seek.mapToScene(QPointF(seek.width() * .44, seek.height() / 2))
        QTest.mouseMove(self.win, point.toPoint())
        self.wait_for(preview.isVisible)
        self.assertEqual(preview.property("measure"), 2)
        self.player.setProperty("shift", 600)
        self.assertEqual(preview.property("measure"), 1)
        self.assertEqual(self.player.property("clockMs"), 0)
        self.assertFalse(self.player.property("playing"))
        self.player.setProperty("clockMs", 3000)
        self.assertAlmostEqual(seek.property("value"), 3000)

    def test_library_multi_select_apply_cancel_and_remove_one_chip(self):
        lib = self.ws.library
        lib.replace([
            dict(id="a", version="PRiSM", chart_type="DX"),
            dict(id="b", version="PRiSM PLUS", chart_type="标准"),
            dict(id="c", version="PRiSM PLUS", chart_type="宴"),
            dict(id="d", version="CiRCLE", chart_type="标准"),
        ])
        header = self.win.findChild(QQuickItem, "library").property("headerItem")
        panel = self.win.findChild(QObject, "libraryFilters")

        def open_filters():
            header.findChild(QQuickItem, "filterSongs").clicked.emit()
            self.wait_for(lambda: panel.property("opened"))

        open_filters()
        for version in ("PRiSM", "PRiSM PLUS"):
            self.click_filter(panel, "filterVersion", version)
        for kind in ("DX", "标准"):
            self.click_filter(panel, "filterType", kind)
        self.assertEqual(lib.rowCount(), 4)
        self.click_item(panel.findChild(QQuickItem, "applyFilters"))
        self.assertEqual([row["id"] for row in lib.rows], ["a", "b"])
        self.assertEqual(lib.filters, {"version": ["PRiSM", "PRiSM PLUS"], "type": ["DX", "标准"]})

        open_filters()
        self.click_filter(panel, "filterVersion", "不限")
        self.click_filter(panel, "filterType", "DX")
        QTest.keyClick(self.win, Qt.Key_Escape)
        self.wait_for(lambda: not panel.property("opened"))
        self.assertEqual(lib.filters, {"version": ["PRiSM", "PRiSM PLUS"], "type": ["DX", "标准"]})

        chips = header.findChild(QQuickItem, "resetFilters").parentItem()
        self.click_item(next(item for item in chips.childItems() if item.objectName() == "clear_type_DX"))
        self.assertEqual(lib.filters, {"version": ["PRiSM", "PRiSM PLUS"], "type": ["标准"]})
        self.assertEqual([row["id"] for row in lib.rows], ["b"])
        open_filters()
        self.click_filter(panel, "filterType", "宴")
        difficulty = panel.findChild(QQuickItem, "filterDifficulty")
        self.assertTrue(difficulty.isEnabled())
        self.click_filter(panel, "filterDifficulty", "MASTER")
        self.click_filter(panel, "filterDifficulty", "Re:MASTER")
        self.click_filter(panel, "filterType", "标准")
        self.assertFalse(difficulty.isEnabled())
        self.click_item(panel.findChild(QQuickItem, "applyFilters"))
        self.assertNotIn("difficulty", lib.filters)
        self.assertEqual([row["id"] for row in lib.rows], ["c"])

    def test_library_filters_sort_and_direct_chart_selection(self):
        self.win.resize(1040, 660)
        grid = self.win.findChild(QQuickItem, "library")
        header = grid.property("headerItem")
        lib = self.ws.library
        charts = [dict(id=4, name="EXPERT", level="11"), dict(id=5, name="MASTER", level="13+")]
        rows = [dict(id=str(i), version="maimai", version_id=0) for i in range(125)]
        rows.extend(dict(id=key, bpm=bpm, version="PRiSM", version_id=23, genre="maimai",
                         chart_type="DX", difficulties=charts) for key, bpm in
                    [("slow", 100), (self.folder.name, 120)])
        lib.replace(rows)
        self.wait_for(lambda: grid.property("count") == len(rows))
        self.assertIsNone(header.findChild(QQuickItem, "quickVersion"))
        header.findChild(QQuickItem, "filterSongs").clicked.emit()
        panel = self.win.findChild(QObject, "libraryFilters")
        self.wait_for(lambda: panel.property("opened"))
        self.click_filter(panel, "filterVersion", "PRiSM")
        self.click_filter(panel, "filterDifficulty", "MASTER")
        panel.findChild(QQuickItem, "applyFilters").clicked.emit()
        self.assertEqual(lib.filters, {"version": ["PRiSM"], "difficulty": [5]})
        self.assertEqual(lib.rowCount(), 2)
        self.assertEqual(lib.matchedDifficulty(self.folder.name), 5)
        sort = header.findChild(QQuickItem, "sortField")
        sort.activated.emit(sort.find("BPM", Qt.MatchFlag.MatchExactly))
        self.assertEqual(lib.keyAt(0), self.folder.name)
        direction = header.findChild(QQuickItem, "sortDirection")
        direction.clicked.emit()
        self.assertEqual(lib.keyAt(0), "slow")
        header.findChild(QQuickItem, "resetFilters").clicked.emit()
        self.assertEqual(lib.filters, {})
        self.assertEqual(lib.rowCount(), len(rows))
        self.assertEqual(lib.sort_key, "bpm")
        direction.clicked.emit()

        def expert_badge(item):
            if item.objectName() == "difficultyBadge4":
                return item
            for child in item.childItems():
                if badge := expert_badge(child):
                    return badge

        def first_expert():
            return next((expert_badge(item) for item in grid.property("contentItem").childItems()
                         if item.property("songKey") == self.folder.name and item.isVisible()), None)

        self.wait_for(first_expert)
        badge = first_expert()
        point = badge.mapToScene(QPointF(badge.width() / 2, badge.height() / 2))
        QTest.mouseClick(self.win, Qt.LeftButton, Qt.NoModifier, point.toPoint())
        self.wait_for(lambda: not self.ws.loading and bool(self.ws.song))
        self.assertEqual(self.ws.song["difficulty"], 4)

    def test_all_seven_difficulties_fit_in_one_card_at_column_breakpoint(self):
        self.win.resize(1280, 660)
        row = dict(id="all", title="较长的歌曲名称" * 12, artist="A" * 90, chart_type="DX",
                   difficulties=[dict(id=n, name=name, level="14.5") for n, name in DIFFICULTY_NAMES.items()])
        self.ws.library.replace([row])
        grid = self.win.findChild(QQuickItem, "library")

        def first_card():
            return next((item for item in grid.property("contentItem").childItems()
                         if item.property("songKey") == "all"), None)

        def badges(item):
            for child in item.childItems():
                if child.objectName().startswith("difficultyBadge"):
                    yield child
                yield from badges(child)

        self.wait_for(first_card)
        card = first_card()
        self.wait_for(lambda: len(list(badges(card))) == len(DIFFICULTY_NAMES))
        self.wait_for(lambda: len({b.mapToScene(QPointF()).x() for b in badges(card)}) == len(DIFFICULTY_NAMES))
        edge = 0
        for badge in badges(card):
            top_left = badge.mapToItem(card, QPointF())
            self.assertGreaterEqual(top_left.x(), edge)
            self.assertGreaterEqual(badge.width(), 30)
            edge = top_left.x() + badge.width()
            self.assertLessEqual(top_left.y() + badge.height(), card.height())
        self.assertLessEqual(edge, card.width())

    def test_rapid_seek_updates_clock_and_only_reloads_latest_target(self):
        self.load()
        self.session.play.reset_mock()
        for ms in range(1000, 1600, 20):
            self.player.jump(ms)
            self.assertEqual(self.player.property("clockMs"), ms)
        self.wait_for(lambda: not self.live.busy)
        self.assertLessEqual(self.session.play.call_count, 2)
        self.assertEqual(self.session.play.call_args.args[2], 1580)
        self.player.jump(1700)
        self.player.jump(1750)
        self.live.release()
        self.assertFalse(self.live._seek_timer.isActive())

    def test_paused_audio_clock_applies_first_and_manual_delay_once(self):
        self.load()
        strip = self.win.findChild(QQuickItem, "strip")
        self.assertFalse(strip.prefetch)
        self.player.setProperty("shift", 73.)
        self.session.pause.return_value = ViewerClock(2254.9)
        self.player.toggle()
        self.wait_for(lambda: not self.live.busy)
        self.assertTrue(strip.prefetch)
        self.player.toggle()
        self.wait_for(lambda: not self.live.busy)
        self.assertFalse(strip.prefetch)
        self.assertAlmostEqual(self.player.property("clockMs"), 2254.9)
        self.assertAlmostEqual(self.player.property("chartMs"), 2254.9 - 250 - 73)
        self.assertEqual(self.player.property("shift"), 73.)

    def test_frame_clock_filters_late_early_pairs_without_changing_audio_position(self):
        with patch("mra.desktop.live.time") as timer:
            for hz, rate in ((60, .25), (120, 1.), (144, 2.)):
                with self.subTest(hz=hz, rate=rate):
                    step = 1. / hz
                    clock = ViewerClock(4000.).play(10., rate)
                    self.live._finish(self.live._revision, "resume", 0, clock, "")
                    timer.perf_counter.return_value = 10.025
                    self.assertEqual(self.live.framePosition(), 4000.)
                    start = clock.start + 2.
                    for i in range(-64, 1):
                        timer.perf_counter.return_value = start + i * step
                        previous = self.live.framePosition()
                    for i in range(1, 301):
                        # 模拟每隔 30 帧贴图时延后 4 ms，下一帧又回到原有刷新节拍。
                        now = start + step * i + (.004 if i % 30 == 1 else 0.)
                        timer.perf_counter.return_value = now
                        shown = self.live.framePosition()
                        self.assertAlmostEqual((shown - previous) / rate, 1000 * step, delta=.6)
                        self.assertAlmostEqual(self.live.position(), clock.at(now))
                        self.assertLessEqual(abs(shown - self.live.position()), 8 * rate)
                        previous = shown
                    self.assertAlmostEqual(previous, clock.at(now), delta=.05)
                    # 窗口恢复或真正卡住后，第一帧直接回到音频时间。
                    timer.perf_counter.return_value = now + .4
                    self.assertEqual(self.live.framePosition(), self.live.position())

    def test_frame_clock_relocks_on_seek_and_tracks_a_new_refresh_rate(self):
        with patch("mra.desktop.live.time") as timer:
            now = 12.
            self.live._clock = ViewerClock(5000., now, 1.)
            previous = 5000.
            for step in [1 / 60] * 80 + [1 / 144] * 100 + [.024, .001] + [1 / 120] * 100:
                now += step
                timer.perf_counter.return_value = now
                shown = self.live.framePosition()
                self.assertGreater(shown, previous)
                self.assertLessEqual(abs(shown - self.live.position()), 8.00001)
                previous = shown
            self.assertAlmostEqual(shown, self.live.position(), delta=.1)
            self.live._finish(self.live._revision, "load", 0, ViewerClock(100., now, 1.), "")
            timer.perf_counter.return_value = now + .002
            self.assertAlmostEqual(self.live.framePosition(), 102.)

    def test_measure_bookmarks_and_shortcuts_apply_offset_once(self):
        (self.folder / "maidata.txt").write_text(
            SCORE.replace("{4}1,2/3,4,5,E", "{4}1,2/3,4,5,(180)1,2,3,4,{24}8,1,2,E"),
            encoding="utf-8")
        self.load()
        self.player.setProperty("shift", 73.)
        QTest.keyClick(self.win, Qt.Key_Right, Qt.ShiftModifier)
        self.wait_for(lambda: not self.live.busy)
        self.assertAlmostEqual(self.player.property("clockMs"), 2323.)
        QTest.keyClick(self.win, Qt.Key_B, Qt.ControlModifier)
        self.wait_for(lambda: self.player.property("marked"))
        self.assertEqual(self.ws.preferences.bookmarks(self.folder.name, 5), [2])
        self.assertTrue(self.player.property("marked"))
        QTest.keyClick(self.win, Qt.Key_Right, Qt.AltModifier)
        self.wait_for(lambda: not self.live.busy)
        self.assertAlmostEqual(self.player.property("clockMs"), 2323 + 4000 / 3)
        QTest.keyClick(self.win, Qt.Key_Left, Qt.ControlModifier)
        self.wait_for(lambda: not self.live.busy)
        self.assertAlmostEqual(self.player.property("clockMs"), 2323.)
        QTest.keyClick(self.win, Qt.Key_G, Qt.ControlModifier)
        target = self.win.findChild(QQuickItem, "measureTarget")
        self.wait_for(target.hasActiveFocus)
        target.setProperty("text", "1")
        QTest.keyClick(self.win, Qt.Key_Return)
        self.wait_for(lambda: not self.live.busy)
        self.assertAlmostEqual(self.player.property("clockMs"), 323.)
        self.assertFalse(self.player.property("marked"))

    def test_idle_connection_stays_active_without_moving_paused_strip(self):
        self.load()
        self.player.jump(1500.)
        self.wait_for(lambda: not self.live.busy)
        self.assertTrue(self.live._heartbeat.isActive())
        self.live._heartbeat.timeout.emit()
        self.wait_for(lambda: self.session.keep_alive.called)
        self.assertFalse(self.live.busy)
        self.assertEqual(self.player.property("clockMs"), 1500.)
        self.assertEqual(self.player.property("chartMs"), 1250.)
        self.live.release()
        self.assertFalse(self.live._heartbeat.isActive())

    def test_sweep_actions_in_menu_and_height_input_owns_undo(self):
        self.load()
        self.ws.toggleSweep(0)
        self.wait_for(lambda: not self.ws.savingSweep)
        self.open_options()

        def get(name):
            return self.win.findChild(QQuickItem, name)

        self.click_item(get("clearSweeps"))
        self.wait_for(lambda: not self.ws.savingSweep)
        self.assertEqual(self.ws.sweepInfo["count"], 0)
        for key, count in ((Qt.Key_Z, 1), (Qt.Key_Y, 0)):
            QTest.keyClick(self.win, key, Qt.ControlModifier)
            self.wait_for(lambda: not self.ws.savingSweep)
            self.assertEqual(self.ws.sweepInfo["count"], count)
        self.click_item(get("undoSweep"))
        self.wait_for(lambda: not self.ws.savingSweep)
        self.assertEqual(self.ws.sweepInfo["count"], 1)
        field = get("stripHeightInput")
        self.type_height(field, "120")
        QTest.keyClick(self.win, Qt.Key_Z, Qt.ControlModifier)
        self.assertFalse(self.ws.savingSweep)
        self.assertEqual(self.ws.sweepInfo["count"], 1)
        self.assertTrue(self.ws.sweepInfo["canRedo"])
        self.assertIsNone(get("sweepText"))

    def test_failed_save_preserves_undo_history_and_never_rebuilds_the_song(self):
        self.load()
        self.ws.toggleSweep(0)
        self.wait_for(lambda: not self.ws.savingSweep)
        before = self.ws.sweepInfo
        notices = []
        self.ws.notice.connect(notices.append)
        with patch("mra.song_store._atomic_text", side_effect=PermissionError("只读")):
            self.ws.changeSweeps("undo")
            self.wait_for(lambda: not self.ws.savingSweep)
        self.assertEqual(before, self.ws.sweepInfo)
        self.assertIn("无法写入", notices[-1])
        with patch("mra.desktop.workspace._prepare_chart") as reload:
            self.ws.changeSweeps("undo")
            self.wait_for(lambda: not self.ws.savingSweep)
            self.assertEqual(self.ws.sweepInfo["count"], 0)
            self.assertTrue(self.ws.sweepInfo["canRedo"])
            reload.assert_not_called()
        self.ws.select(self.folder.name, 4)
        self.wait_for(lambda: not self.ws.loading)
        self.assertFalse(self.ws.sweepInfo["canRedo"])
        self.assertFalse(self.ws.sweepInfo["canUndo"])

    def test_right_click_marks_current_point_without_restarting_viewer(self):
        self.win.resize(1250, 800)
        self.load()
        self.player.jump(750)
        self.player.setProperty("zoom", 1.5)
        self.wait_for(lambda: not self.live.busy)
        self.session.play.reset_mock()
        strip = self.win.findChild(QQuickItem, "strip")
        position = QPointF(round(strip.width() * .168), strip.height() * 23 / 60)
        point = strip.mapToScene(position).toPoint()
        self.assertEqual(strip.eventAt(position.x(), position.y())["index"], 1)
        for marked in (True, False):
            QTest.mouseClick(self.win, Qt.RightButton, Qt.NoModifier, point)
            self.wait_for(lambda: not self.ws.savingSweep)
            self.assertEqual(strip.eventAt(position.x(), position.y())["marked"], marked)
            self.assertEqual(read_sweep(self.folder, 5)["markers"], int(marked))
            self.assertEqual(self.player.property("clockMs"), 750)
        self.assertEqual((self.folder / "maidata.txt").read_text(encoding="utf-8"), SCORE)
        path = sweep_json_path(self.folder, 5)
        self.assertFalse(sweep_maidata_path(self.folder, 5).exists())
        self.assertTrue(path.with_suffix(".json.bak").exists())
        for key, count in [(Qt.Key_Z, 1), (Qt.Key_Y, 0), (Qt.Key_Z, 1)]:
            QTest.keyClick(self.win, key, Qt.ControlModifier)
            self.wait_for(lambda: not self.ws.savingSweep)
            self.assertEqual(self.ws.sweepInfo["count"], count)
            self.assertEqual(self.player.property("clockMs"), 750)
        self.ws.changeSweeps("clear")
        self.wait_for(lambda: not self.ws.savingSweep)
        self.assertEqual(self.ws.sweepInfo["count"], 0)
        self.assertFalse(self.ws.sweepInfo["canRedo"])
        self.assertFalse(self.ws.sweepInfo["isAuto"])
        self.ws.changeSweeps("auto")
        self.wait_for(lambda: not self.ws.savingSweep)
        self.assertTrue(self.ws.sweepInfo["isAuto"])
        self.session.play.assert_not_called()
        outside = SweepEdits(added=frozenset({1})).serialize(5)
        path.write_text(outside, encoding="utf-8")
        notices = []
        self.ws.notice.connect(notices.append)
        self.ws.toggleSweep(0)
        self.wait_for(lambda: not self.ws.savingSweep)
        self.assertIn("重新加载", notices[-1])
        self.assertEqual(path.read_text(encoding="utf-8"), outside)
        QTest.keyClick(self.win, Qt.Key_F5)
        self.wait_for(lambda: not self.ws.loading and not self.live.busy)
        self.assertTrue(self.ws._manifest["timing"]["rhythm_events"][1][2])

    def test_timing_audio_and_difficulty(self):
        self.load()
        self.player.jump(1200)
        self.player.setProperty("rate", .75)
        self.player.setProperty("speed", 6.5)
        self.wait_for(lambda: not self.live.busy)
        self.assertEqual(self.session.play.call_args.args[2:5], (1200, .75, 6.5))
        self.win.findChild(QQuickItem, "keys").clicked.emit()
        self.assertFalse(self.player.property("viewerKeys"))
        self.win.findChild(QQuickItem, "volume").setProperty("value", .5)
        self.wait_for(lambda: self.session.audio.called)
        self.assertEqual(self.session.audio.call_args.args, (.5,))
        self.assertEqual(self.session.play.call_args.args[2:5], (1200, .75, 6.5))
        self.assertEqual(self.session.play.call_args.args[-2:], (False, True))

        self.ws.select(self.folder.name, 4)
        self.wait_for(lambda: not self.ws.loading and not self.live.busy)
        self.session.play.assert_called_with(self.folder, 4, 0, .75, 6.5, .5, False, True)
        self.assertEqual(self.player.property("clockMs"), 0)
        self.factory.assert_called_once()

    def test_toggle_while_starting_and_close(self):
        starting, allow = Event(), Event()
        self.addCleanup(allow.set)

        def start():
            self.factory.call_args.args[1]("正在准备 MajdataViewX…")
            starting.set()
            if not allow.wait(5):
                raise TimeoutError("未解除模拟启动等待")
            return 123

        self.session.start.side_effect = start
        self.choose_song()
        self.wait_for(starting.is_set)
        self.assertTrue(self.live.busy)
        self.wait_for(lambda: self.player.property("preparing") == "正在准备 MajdataViewX…")
        self.player.toggle()
        allow.set()
        self.wait_for(lambda: not self.live.busy and self.live.ready)
        self.assertEqual(self.player.property("preparing"), "")
        self.assertTrue(self.player.property("playing"))
        self.assertFalse(self.session.play.call_args.args[-1])
        self.player.toggle()
        self.wait_for(lambda: not self.live.busy)
        self.assertFalse(self.live.playing)
        self.session.pause.assert_called_once()
        self.player.toggle()
        self.wait_for(lambda: not self.live.busy)
        self.session.resume.assert_called_once()
        self.ws.close()
        self.assertTrue(self.factory.call_args.args[0].is_set())
        self.session.close.assert_called_once()
        self.assertFalse(self.live.ready)

    def test_startup_error_visible_and_retry(self):
        self.session.start.side_effect = [RuntimeError("预览端口被占用"), 123]
        self.load()
        self.assertEqual(self.live.error, "预览端口被占用")
        self.assertFalse(self.live.ready)
        visible = [item for item in self.player.findChildren(QQuickItem) if item.isVisible()]
        self.assertIn(self.live.error, [item.property("text") for item in visible])
        self.assertNotIn("使用简图", [item.property("text") for item in visible])
        self.assertTrue(self.player.property("nativeView"))
        retry = next(item for item in visible
                     if item.property("text") == "重试" and hasattr(item, "clicked"))
        retry.clicked.emit()
        self.wait_for(lambda: not self.live.busy and self.live.ready)
        self.assertEqual(self.live.error, "")
        self.assertEqual(self.factory.call_count, 2)
        self.session.close.assert_called_once()
        self.session.play.assert_called_once()

    def test_close_cancels_pending_start(self):
        starting = Event()

        def start():
            abort = self.factory.call_args.args[0]
            starting.set()
            if not abort.wait(5):
                raise TimeoutError("启动没有被取消")
            raise InterruptedError("取消预览")

        self.session.start.side_effect = start
        self.choose_song()
        self.wait_for(starting.is_set)
        self.ws.close()
        self.session.close.assert_called_once()
        self.assertTrue(self.factory.call_args.args[0].is_set())
        self.session.play.assert_not_called()
        self.thumbnail.show.assert_not_called()
        self.assertFalse(self.live.busy)
        self.assertEqual(self.live.error, "")
        self.assertFalse(self.live.ready)
