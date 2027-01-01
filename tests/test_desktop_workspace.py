"""桌面入口与曲库联动的离屏回归测试。所有可写路径均放在临时目录。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QEventLoop, QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlExpression
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle

from mra.desktop.__main__ import create_window
from mra.desktop.preferences import Preferences
from mra.desktop.strip import RhythmStrip
from mra.desktop.workspace import Workspace, load_chart
from mra.difficulty import offset_file_path, preview_video_path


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
    check.stop()
    timeout.stop()
    check.timeout.disconnect()
    timeout.timeout.disconnect()
    if not predicate():
        raise AssertionError("等待桌面后台任务超时")


class DesktopTests(unittest.TestCase):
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
        (self.folder / "maidata.txt").write_text(SCORE, encoding="utf-8")

    def test_qml_chart_without_media_still_has_timing_and_strip(self):
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "cache.json"
        engine, win = create_window(ws)
        player = win.findChild(QObject, "player")
        strip = win.findChild(RhythmStrip, "strip")
        with patch("mra.jobs.JobManager.submit") as submit:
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
            self.assertFalse(player.property("hasMedia"))
            self.assertTrue(strip.ready, strip.error)
            self.assertEqual(strip.positionMs, -250)
            player.setProperty("clockMs", 2250)
            self.assertEqual(strip.positionMs, 2000)
            self.assertEqual(strip.bpm, 180)
            player.setProperty("shift", 50)
            self.assertEqual(strip.positionMs, 1950)
            self.assertEqual(strip.bpm, 120)
            ws.library.search("无匹配")
            self.assertEqual(ws.library.rowCount(), 0)
            ws.library.search("节奏测试")
            self.assertEqual(ws.library.keyAt(0), self.folder.name)
            ws.select(ws.selected, 5)
            ws.select(ws.selected, 4)
            wait_for(lambda: not ws.loading)
            self.assertEqual(ws.song["difficulty"], 4)
            self.assertEqual(ws.song["bpmRange"], "120")
            self.assertTrue(strip.ready, strip.error)
            self.assertEqual(strip.positionMs, -250)
            submit.assert_not_called()
        self.assertFalse((self.folder / "outputs").exists())
        win.close()
        del win, engine

    def test_library_shows_and_searches_both_versions_without_changing_song_keys(self):
        for folder, short_id in [(self.folder, 146), (self.root / "另一个版本", 10146)]:
            folder.mkdir(exist_ok=True)
            title = "39 [DX]" if short_id > 10000 else "39"
            (folder / "maidata.txt").write_text(
                f"&shortid={short_id}\n" + SCORE.replace("试听", title), encoding="utf-8")
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "index.json"
        engine, win = create_window(ws)
        win.show()
        grid = win.findChild(QQuickItem, "library")

        def labels(item):
            if item.objectName() == "chartTypeLabel" and item.isVisible():
                yield item.property("text")
            for child in item.childItems():
                yield from labels(child)

        ws.scan()
        wait_for(lambda: not ws.scanning and sorted(labels(grid)) == ["DX", "标准"])
        for query, expected in [("39 dx", "另一个版本"), ("39 标准", self.folder.name)]:
            ws.library.search(query)
            self.assertEqual(ws.library.rowCount(), 1)
            self.assertEqual(ws.library.keyAt(0), expected)
        ws.library.search("39")
        self.assertEqual(ws.library.rowCount(), 2)
        self.assertEqual(ws.library.alternatives(self.folder.name), [{"key": "另一个版本", "type": "DX"}])
        ws.library.search("DX 39 MASTER 13+")
        self.assertEqual([r["id"] for r in ws.library.rows], ["另一个版本"])
        win.openSong("另一个版本")
        wait_for(lambda: not ws.loading)
        self.assertEqual(ws.song["chartType"], "DX")
        win.findChild(QQuickItem, "switchVersion").clicked.emit()
        wait_for(lambda: not ws.loading)
        self.assertEqual(ws.song["chartType"], "标准")
        self.assertEqual(ws.song["difficulty"], 5)
        win.close()
        del win, engine

    def test_filter_by_matching_chart_and_bpm(self):
        (self.folder / "maidata.txt").write_text(
            SCORE.replace("13+", "14.5") + "&inote_6=(120){4}1,2,E\n&lv_6=14.8\n", encoding="utf-8")
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        ws.scan()
        wait_for(lambda: not ws.scanning)
        ws.library.search("14.5 试听 MASTER")
        self.assertEqual(ws.library.rowCount(), 1)
        ws.library.search("MASTER 14.50")
        self.assertEqual(ws.library.rowCount(), 1)
        ws.library.search("MASTER 14.8")
        self.assertEqual(ws.library.rowCount(), 0)
        ws.library.search("")
        ws.library.setFilters(dict(difficulty=6, levelMin="14.7", bpmMin="120", bpmMax="125"))
        self.assertEqual(ws.library.matchedDifficulty(self.folder.name), 6)
        self.assertEqual(ws.library.rowCount(), 1)
        ws.library.setFilters(dict(difficulty=5, levelMin="14.7"))
        self.assertEqual(ws.library.rowCount(), 0)
        ws.library.setFilters(dict(bpmMax="119"))
        self.assertEqual(ws.library.rowCount(), 0)

    def test_card_reuses_cover_name_and_version_from_index_without_reading_disk(self):
        cover = self.folder / "BG.PNG"
        cover.write_bytes(b"first")
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "catalog.json"
        ws.library.replace(ws.catalog.get(recheck=True))
        with patch("mra.song_store.song_files", side_effect=AssertionError("界面线程不应读取歌曲目录")):
            source = ws.library.data(ws.library.index(0), 260)
        self.assertEqual(Path(QUrl(source).toLocalFile()), cover)
        self.assertIn("?v=", source)
        cover.write_bytes(b"second")
        ws.library.replace(ws.catalog.get(recheck=True))
        self.assertNotEqual(ws.library.data(ws.library.index(0), 260), source)
        cover.unlink()
        ws.library.replace(ws.catalog.get(recheck=True))
        self.assertEqual(ws.library.data(ws.library.index(0), 260), "")

    def test_invalid_display_preferences_fall_back_without_changing_playback(self):
        path = Preferences(self.root).path
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text('{"uiScale":0, "fontScale":"140", "playback":{"zoom":1.5}}', encoding="utf-8")
        prefs = Preferences(self.root)
        self.assertEqual((prefs.uiScale, prefs.fontScale), (100, 100))
        self.assertEqual(prefs.initialPlayback["zoom"], 1.5)
        prefs.uiScale = 1000
        prefs.fontScale = -10
        self.assertEqual((prefs.uiFactor, prefs.fontFactor), (1, 1))

    def test_personal_history_and_playback_survive_restart_in_same_library_only(self):
        ws = Workspace(self.root)
        engine, win = create_window(ws)
        player = win.findChild(QObject, "player")
        for name, value in (("speed", 6.5), ("rate", .8), ("zoom", 1.3), ("viewerKeys", False)):
            player.setProperty(name, value)
        win.findChild(QQuickItem, "volume").setProperty("value", .4)
        self.assertTrue(ws.preferences.glass)
        ws.preferences.glass = False
        ws.preferences.cardSize = 2
        ws.preferences.uiScale = 150
        ws.preferences.fontScale = 90
        ws.preferences.focusMode = True
        preset = {"type": ["DX"], "difficulty": [5], "levelMin": "14.0", "levelMax": "14.9"}
        ws.preferences.savePreset("紫谱", preset)
        key = self.folder.name
        ws.preferences.toggleFavorite(key)
        ws.preferences.recordPlay(key)
        ws.preferences.record_import([key])
        ws.preferences.toggleBookmark(key, 5, 2)
        win.close()
        ws.close()
        del win, engine
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        engine, win = create_window(ws)
        player = win.findChild(QObject, "player")
        for name, value in (("speed", 6.5), ("rate", .8), ("zoom", 1.3), ("viewerKeys", False)):
            self.assertEqual(player.property(name), value)
        self.assertAlmostEqual(win.findChild(QQuickItem, "volume").property("value"), .4)
        self.assertFalse(ws.preferences.glass)
        self.assertEqual(ws.preferences.cardSize, 2)
        self.assertEqual((ws.preferences.uiScale, ws.preferences.fontScale), (150, 90))
        self.assertTrue(player.property("focusMode"))
        self.assertEqual(ws.preferences.preset("紫谱"), preset)
        self.assertFalse(win.property("glassEnabled"))
        self.assertEqual(ws.preferences.bookmarks(key, 5), [2])
        self.assertEqual(ws.preferences.bookmarks(key, 4), [])
        ws.scan()
        wait_for(lambda: not ws.scanning)
        for collection in ("played", "imports", "favorites"):
            ws.library.showCollection(collection)
            self.assertEqual(ws.library.keyAt(0), key)
        ws.preferences.toggleFavorite(key)
        self.assertEqual(ws.library.rowCount(), 0)
        other = Workspace(self.root / "另一曲库")
        self.addCleanup(other.close)
        self.assertTrue(other.preferences.glass)
        self.assertEqual(other.preferences.cardSize, 1)
        self.assertEqual((other.preferences.uiScale, other.preferences.fontScale), (100, 100))
        self.assertFalse(other.preferences.focusMode)
        self.assertEqual(other.preferences.presetNames, [])
        self.assertEqual(other.preferences.played, [])
        self.assertEqual(other.preferences.bookmarks(key, 5), [])
        win.close()
        del win, engine

    def test_import_refreshes_library_clears_search_and_keeps_new_song_visible(self):
        source = self.folder
        (source / "track.mp3").write_bytes(b"original audio")
        root = self.root / "曲库"
        old = root / "A"
        old.mkdir(parents=True)
        (old / "maidata.txt").write_text(SCORE.replace("试听", "旧曲"), encoding="utf-8")
        ws = Workspace(root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "index.json"
        engine, win = create_window(ws)
        win.show()
        grid = win.findChild(QQuickItem, "library")
        ws.scan()
        wait_for(lambda: not ws.scanning and grid.property("count") == 1)
        header = grid.property("headerItem")
        button = header.findChild(QQuickItem, "importSongsButton")
        search = header.findChild(QQuickItem, "search")
        self.assertTrue(button.isEnabled())
        search.setProperty("text", "旧曲")
        done, notices = [], []
        ws.imported.connect(done.append)
        ws.notice.connect(notices.append)
        selected = QUrl.fromLocalFile(str(source))

        def open_picker(window=win):
            button.clicked.emit()
            self.assertTrue(window.property("blocked"))
            window.findChild(QQuickItem, "chooseImportFolder").clicked.emit()
            return next(dialog for dialog in window.findChildren(QObject, "importFolderDialog")
                        if dialog.property("visible"))

        open_picker().reject()
        self.assertFalse(win.property("blocked"))
        self.assertFalse(ws.importing)
        self.assertEqual(search.property("text"), "旧曲")
        picker = open_picker()
        picker.setProperty("selectedFolder", selected)
        picker.accept()
        self.assertFalse(win.property("blocked"))
        self.assertTrue(ws.importing)
        self.assertFalse(button.isEnabled())
        ws.importSongs(selected)
        ws.scan(True)
        self.assertFalse(ws.scanning)
        wait_for(lambda: not ws.importing)
        self.assertTrue(button.isEnabled())
        self.assertEqual(done, [source.name], notices)
        self.assertEqual(search.property("text"), "")
        self.assertEqual(ws.library.rowCount(), 2)
        self.assertEqual(ws.library.keyAt(0), source.name)
        self.assertTrue(win.property("showingLibrary"))
        self.assertFalse(ws.song)
        ws.importSongs(selected)
        wait_for(lambda: not ws.importing)
        self.assertEqual(done, [source.name])
        self.assertIn("重复", notices[-1])
        self.assertEqual(ws.library.rowCount(), 2)
        win.close()
        del win, engine

    def test_import_selects_multiple_archives_in_one_dialog(self):
        urls = []
        for name in ("单曲.zip", "另一首.adx"):
            path = self.root / name
            with ZipFile(path, "w") as pack:
                pack.writestr("maidata.txt", SCORE.replace("试听", path.stem))
                pack.writestr("track.mp3", b"audio")
            urls.append(QUrl.fromLocalFile(str(path)))
        root = self.root / "曲库"
        root.mkdir()
        ws = Workspace(root)
        self.addCleanup(ws.close)
        ws.catalog.cache_path = self.root / "index.json"
        engine, win = create_window(ws)
        win.show()
        ws.scan()
        wait_for(lambda: not ws.scanning)
        header = win.findChild(QQuickItem, "library").property("headerItem")
        notices = []
        ws.notice.connect(notices.append)

        def open_files(window=win):
            header.findChild(QQuickItem, "importSongsButton").clicked.emit()
            window.findChild(QQuickItem, "chooseImportFiles").clicked.emit()
            self.assertTrue(window.property("blocked"))
            return next(d for d in window.findChildren(QObject, "importFilesDialog") if d.property("visible"))

        open_files().reject()
        self.assertFalse(win.property("blocked"))
        self.assertFalse(ws.importing)
        picker = open_files()
        engine.rootContext().setContextProperty("testUrls", urls)
        expr = QQmlExpression(engine.rootContext(), picker, "currentFiles = [testUrls[0], testUrls[1]]")
        expr.evaluate()
        self.assertFalse(expr.hasError(), expr.error().toString())
        self.assertEqual(picker.property("selectedFiles"), urls)
        # 离屏对话框的 accept() 会从空的文件视图重读选区，直接触发确认信号。
        picker.accepted.emit()
        self.assertFalse(win.property("blocked"))
        wait_for(lambda: not ws.importing)
        self.assertEqual(ws.library.rowCount(), 2, notices)
        self.assertEqual({ws.library.keyAt(i) for i in range(2)}, {"单曲", "另一首"})
        self.assertIn("已导入 2 首", notices[-1])
        win.close()
        del win, engine

    def test_import_rejects_empty_and_nonlocal_urls(self):
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        notices = []
        ws.notice.connect(notices.append)
        for url in (QUrl(), QUrl("https://example.com/songs")):
            ws.importSongs(url)
            self.assertFalse(ws.importing)
        self.assertEqual(len(notices), 2)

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

    def test_failed_load_clears_previous_chart_and_strip(self):
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        scenes = []
        ws.sceneReady.connect(lambda manifest, scene: scenes.append((manifest, scene)))
        ws.select(self.folder.name, 5)
        wait_for(lambda: not ws.loading)
        self.assertTrue(ws.song)
        self.assertTrue(all(scenes[-1]))
        ws.select("不存在的曲目", 5)
        wait_for(lambda: not ws.loading)
        self.assertTrue(ws.errorText)
        self.assertFalse(ws.song)
        self.assertEqual(scenes[-1], ({}, {}))

    def test_recent_chart_cache_invalidates_when_meter_changes(self):
        from mra.difficulty import meter_file_path

        (self.folder / "track.mp3").write_bytes(b"audio")
        ws = Workspace(self.root)
        self.addCleanup(ws.close)
        for _ in range(2):
            ws.select(self.folder.name, 5)
            wait_for(lambda: not ws.loading)
        self.assertEqual(ws._cached_chart.cache_info().hits, 1)
        path = meter_file_path(self.folder, 5)
        path.parent.mkdir(parents=True)
        path.write_text('{"default":"2/4","sections":[{"start_beat":0,"signature":"2/4"}]}',
                        encoding="utf-8")
        ws.select(self.folder.name, 5)
        wait_for(lambda: not ws.loading)
        self.assertEqual(ws._cached_chart.cache_info().misses, 2)
        self.assertGreater(ws.song["measureCount"], 2)
