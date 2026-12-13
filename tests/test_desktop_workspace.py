"""桌面入口与曲库联动的离屏回归测试。所有可写路径均放在临时目录。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QObject, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuickControls2 import QQuickStyle

from mra import desktop_backend
from mra.desktop.__main__ import create_window
from mra.desktop.playfield import Playfield
from mra.desktop.sounds import key_events
from mra.desktop.strip import RhythmStrip
from mra.desktop.workspace import Workspace, load_chart
from mra.difficulty import offset_file_path, preview_video_path
from mra.simai_parser import parse_inote


SCORE = """&title=试听
&artist=节奏测试
&first=0.25
&wholebpm=120
&lv_4=11
&inote_4=(120){4}3,4,5,E
&lv_5=13+
&inote_5=(120){4}1,2/3,4,5,(180)6,7,1-4[4:1],E
"""


def wait_for(predicate):
    loop = QEventLoop()
    check = QTimer(interval=10)
    check.timeout.connect(lambda: loop.quit() if predicate() else None)
    check.start()
    timeout = QTimer(interval=8000, singleShot=True)
    timeout.timeout.connect(loop.quit)
    timeout.start()
    if not predicate():
        loop.exec()
    if not predicate():
        raise AssertionError("等待桌面后台任务超时")


class DesktopTests(unittest.TestCase):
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
        (self.folder / "maidata.txt").write_text(SCORE, encoding="utf-8")

    def test_qml_uses_original_audio_clock_and_no_recording(self):
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "cache.json"
        engine, win = create_window(ws)
        player = win.findChild(QObject, "player")
        strip = win.findChild(RhythmStrip, "strip")
        view = win.findChild(Playfield, "circle")
        with patch("webbrowser.open") as browser, patch.object(ws._jobs, "submit") as submit:
            ws.scan()
            wait_for(lambda: not ws.scanning)
            self.assertFalse(ws.song)
            self.assertTrue(win.property("showingLibrary"))
            win.openSong(self.folder.name)
            wait_for(lambda: not ws.scanning and not ws.loading)
            self.assertEqual(ws.errorText, "")
            self.assertEqual(ws.song["key"], self.folder.name)
            self.assertEqual(ws.song["difficulty"], 5)
            self.assertEqual(ws.song["bpmRange"], "120 – 180")
            self.assertEqual(ws.song["chartDuration"], "0:03")
            self.assertFalse(win.property("showingLibrary"))
            self.assertFalse(player.property("recorded"))
            self.assertTrue(strip.ready, strip.error)
            self.assertEqual(view.positionMs, -250)
            player.setProperty("clockMs", 2250)
            self.assertEqual(view.positionMs, 2000)
            self.assertEqual(strip.positionMs, 2000)
            self.assertEqual(strip.bpm, 180)
            player.setProperty("shift", 50)
            self.assertEqual(strip.positionMs, 1950)
            self.assertEqual(view.positionMs, 1950)
            self.assertEqual(strip.bpm, 120)
            ws.library.search("无匹配")
            self.assertEqual(ws.library.rowCount(), 0)
            ws.library.search("节奏测试")
            self.assertEqual(ws.library.keyAt(0), self.folder.name)
            ws.select(ws.selected, 5)
            ws.select(ws.selected, 4)
            wait_for(lambda: not ws.loading)
            self.assertEqual(ws.song["difficulty"], 4)
            self.assertEqual(len(view.data.notes), 3)
            browser.assert_not_called()
            submit.assert_not_called()
        self.assertFalse((self.folder / "outputs").exists())
        win.close()
        del win, engine

    def test_only_missing_tracks_use_existing_preview_and_video_offset(self):
        video = preview_video_path(self.folder, 5)
        offset = offset_file_path(self.folder, 5)
        video.parent.mkdir(parents=True)
        offset.parent.mkdir(parents=True)
        video.touch()
        offset.write_text("5.25", encoding="utf-8")
        info = load_chart(self.root, self.folder.name, 5)[0]
        self.assertFalse(info["track"])
        self.assertTrue(info["video"])
        self.assertEqual(info["offsetMs"], 5250.)

        (self.folder / "track.mp3").touch()
        with patch("mra.desktop.workspace.find_preview_video") as lookup:
            info = load_chart(self.root, self.folder.name, 5)[0]
            lookup.assert_not_called()
        self.assertTrue(info["track"])
        self.assertFalse(info["video"])
        self.assertEqual(info["offsetMs"], 250.)

    def test_charts_only_skips_recording_alignment_and_html(self):
        with patch.object(desktop_backend, "visualize_song", return_value={}) as rhythm, \
             patch.object(desktop_backend, "record_preview") as record, \
             patch.object(desktop_backend, "align_song") as align, \
             patch.object(desktop_backend, "generate_html") as html:
            path = desktop_backend.analyze(self.folder, 5, False, 1, charts_only=True)
            self.assertTrue(path.is_file())
            self.assertTrue((path.parent / "scene.json").is_file())
            rhythm.assert_called_once()
            record.assert_not_called()
            align.assert_not_called()
            html.assert_not_called()

    def test_connected_and_headless_slides_share_one_wait_per_chain(self):
        notes, _, _ = parse_inote("1?-4[4:1]-7[4:1],2!-6[4:1],E", 120)
        self.assertEqual(len(notes), 2)
        self.assertAlmostEqual(notes[0].duration_sec, 1.5)
        self.assertEqual(key_events(notes), [(0.5, "slide"), (1., "slide")])
        simultaneous, _, _ = parse_inote("1/3,2b,Chf[4:1],E", 120)
        self.assertEqual(key_events(simultaneous), [
            (0, "tap_perfect"), (0.5, "break_tap"), (1, "touch"),
            (1.5, "answer"), (1.5, "touch_hanabi"),
        ])
