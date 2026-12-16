"""投稿封面无需连接播放器。用内存谱面、临时曲绘和真实 JPEG 编码验证。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage

from mra import movie_cover, movie_job
from mra.desktop.strip import _Scene
from mra.difficulty import movie_cover_paths, movie_path
from mra.export_movie import export_covers
from mra.export_player import _find_cover, player_scene
from mra.movie_strip import MovieStrip, _excerpt_seconds, cover_strip_image
from mra.rhythm_complexity import most_complex_window
from mra.simai_parser import parse_maidata


class CoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "曲名 [DX]"
        self.root.mkdir()
        self.chart = self.root / "maidata.txt"
        self.chart.write_text(
            "&title=曲名\n&wholebpm=100\n&lv_6=14+\n"
            "&inote_6=(100){1},,,,(160){8}1,2,3,4,{16}5,6,7,8,1,2,3,4,5,6,7,8,E\n",
            encoding="utf-8",
        )

    def test_cli_can_make_both_ratios_without_track_or_viewer(self):
        folder = self.root.parent / "投稿 #1"
        with patch("mra.movie_job.emit") as emit, patch("mra.export_movie.require_viewer") as viewer, \
                patch("mra.export_movie.detect_capabilities") as detect:
            code = movie_job.main(["--song-dir", str(self.root), "--difficulty", "6",
                                   "--output-dir", str(folder), "--covers-only"])
        self.assertEqual(code, 0)
        viewer.assert_not_called()
        detect.assert_not_called()
        expected = {"16x9": folder / "【maimai节奏解析】曲名 [DX] ReMASTER_封面_16x9.jpg",
                    "4x3": folder / "【maimai节奏解析】曲名 [DX] ReMASTER_封面_4x3.jpg"}
        emit.assert_called_with("completed", coverPaths={k: str(v) for k, v in expected.items()})
        self.assertCountEqual(folder.iterdir(), expected.values())
        self.assertFalse((self.root / "outputs").exists())

    def test_missing_or_unreadable_artwork_does_not_reuse_an_old_poster(self):
        first = export_covers(self.root, 6, self.root)
        self.assertIsNone(_find_cover(self.root))
        (self.root / "bg.png").write_bytes(b"bad image")
        again = export_covers(self.root, 6, self.root, keep_both=True)
        for ratio in first:
            self.assertEqual(first[ratio].read_bytes(), again[ratio].read_bytes())
            self.assertIn(" (2)_封面_", again[ratio].name)
        self.assertEqual((self.root / "bg.png").read_bytes(), b"bad image")

    def test_real_art_and_long_title_preserve_square_and_bottom_strip(self):
        source = QImage(600, 300, QImage.Format_RGB32)
        source.fill(QColor("#11bb55"))
        self.assertTrue(source.save(str(self.root / "JACKET.png")))
        self.chart.write_text(self.chart.read_text(encoding="utf-8").replace(
            "曲名", "長い曲名🎵 PARADOXXX 中文（完整版本）" * 12), encoding="utf-8")
        paths = export_covers(self.root, 6)
        for ratio in ("16x9", "4x3"):
            image = QImage(str(paths[ratio]))
            top = image.height() - image.width() // 10
            color = image.pixelColor(round(image.width() * .23), top // 2)
            self.assertGreater(color.green(), 170)
            self.assertLess(color.red(), 40)
            self.assertGreater(image.pixelColor(image.width() // 2, 1078).lightness(), 200)
            # 取音符行顶部的整段，避开可能正好落在采样点上的音符或小节线。
            dark = [image.pixelColor(x, top + 8).lightness() < 70
                    for x in range(image.width() // 4, image.width(), 16)]
            self.assertGreater(sum(dark), len(dark) * .8)

    def test_short_title_uses_more_of_the_column_on_four_three(self):
        sizes = {}
        draw = movie_cover._caption

        def record(painter, rect, lines, size):
            sizes[painter.device().width()] = size / rect.width()
            draw(painter, rect, lines, size)

        with patch.object(movie_cover, "_caption", record):
            export_covers(self.root, 6)
        self.assertGreater(sizes[1440], sizes[1920])

    def test_both_ratios_keep_the_same_wrapped_title_in_the_right_column(self):
        title = "A long song title with more than one line"
        self.chart.write_text(self.chart.read_text(encoding="utf-8").replace("曲名", title),
                              encoding="utf-8")
        captions = {}
        draw = movie_cover._caption

        def record(painter, rect, lines, size):
            # 检查落在成图上的位置，避免 4:3 又把曲名移回横跨两栏的顶部。
            area = painter.worldTransform().mapRect(rect)
            captions[painter.device().width()] = (area, lines)
            draw(painter, rect, lines, size)

        with patch.object(movie_cover, "_caption", record):
            export_covers(self.root, 6)
        self.assertEqual(set(captions), {1920, 1440})
        self.assertGreater(len(captions[1920][1]), 1)
        self.assertEqual(captions[1920][1], captions[1440][1])
        for width, (area, _) in captions.items():
            self.assertGreater(area.left(), width * .45)
            self.assertLess(area.right(), width)
            self.assertGreater(area.top(), 380)
            self.assertLess(area.bottom(), 650)

    def test_long_version_name_keeps_the_main_title_large_on_both_covers(self):
        title = "Signal (Original Soundtrack Special Extended Version) [DX]"
        self.chart.write_text(self.chart.read_text(encoding="utf-8").replace("曲名", title),
                              encoding="utf-8")
        with patch.object(movie_cover, "_caption", wraps=movie_cover._caption) as draw:
            export_covers(self.root, 6)
        self.assertEqual(draw.call_count, 4)
        for main, subtitle in (draw.call_args_list[:2], draw.call_args_list[2:]):
            self.assertEqual(main.args[2], ["Signal"])
            self.assertGreater(main.args[3], subtitle.args[3])
            self.assertLess(main.args[1].bottom(), subtitle.args[1].top())
            self.assertEqual(" ".join(subtitle.args[2]), "(Original Soundtrack Special Extended Version)")

    def test_chart_type_only_affects_filenames_for_identical_charts(self):
        standard = self.root.parent / "曲名 [标准]"
        standard.mkdir()
        (standard / "maidata.txt").write_bytes(self.chart.read_bytes())
        output = self.root.parent / "投稿"
        dx = export_covers(self.root, 6, output)
        normal = export_covers(standard, 6, output)
        for ratio in ("16x9", "4x3"):
            self.assertIn("[DX]", dx[ratio].name)
            self.assertEqual(normal[ratio].name, f"【maimai节奏解析】曲名 [SD] ReMASTER_封面_{ratio}.jpg")
            self.assertEqual(dx[ratio].read_bytes(), normal[ratio].read_bytes())

    def test_blank_title_can_use_the_artist_instead_of_a_chart_type(self):
        folder = self.root.parent / "[DX]"
        folder.mkdir()
        (folder / "maidata.txt").write_text(self.chart.read_text(encoding="utf-8").replace(
            "&title=曲名", "&title=　\n&artist=Composer"), encoding="utf-8")
        with patch.object(movie_cover, "_caption", wraps=movie_cover._caption) as draw:
            export_covers(folder, 6)
        self.assertEqual([call.args[2] for call in draw.call_args_list], [["Composer"], ["Composer"]])

    def test_covers_only_does_not_touch_video_or_existing_covers(self):
        video = movie_path(self.root, 6, "曲名", self.root)
        video.write_bytes(b"recording")
        old = movie_cover_paths(video)["4x3"]
        old.write_bytes(b"my picture")
        paths = export_covers(self.root, 6, self.root, keep_both=True)
        self.assertEqual(paths, movie_cover_paths(video.with_stem(video.stem + " (2)")))
        self.assertEqual(video.read_bytes(), b"recording")
        self.assertEqual(old.read_bytes(), b"my picture")

    def test_excerpt_uses_nonempty_passage_and_is_independent_of_playback(self):
        manifest, scene = player_scene(self.root, parse_maidata(str(self.chart)), 6, live=True)
        events = manifest["timing"]["rhythm_events"]
        when = _excerpt_seconds(events)
        self.assertIn(when, [event[0] for event in events])
        self.assertGreater(when, 9)
        first = MovieStrip(manifest, scene, 1920, 81)
        self.assertEqual(first.state(when)[1], 160)
        initial = first.frame(0.)
        image = first.cover_frame()
        self.assertEqual(first.frame(0.), initial)
        second = MovieStrip(manifest, scene, 1920, 324)
        second.frame(11.)
        self.assertEqual(image, second.cover_frame())
        self.assertNotEqual(image.pixelColor(322, 74), QColor(Qt.black))

    def test_export_scans_the_current_chart_once_for_both_ratios(self):
        # 第一颗音符恰在 2/3 秒的变速点，序列化时间轴时该时刻会向上舍入。
        self.chart.write_text("&title=变速\n&wholebpm=90\n&lv_6=14+\n"
                              "&inote_6=(90){4},(160){16}1/5,2,3,4,5,6,7,8,E\n", encoding="utf-8")
        with patch("mra.movie_strip.most_complex_window", wraps=most_complex_window) as select, \
                patch("mra.movie_strip._StripLayout.paint_readout") as readout:
            paths = export_covers(self.root, 6)
        select.assert_called_once()
        events, meters = select.call_args.args
        self.assertEqual(len(events), 8)
        self.assertEqual(meters, [(0., "4/4")])
        self.assertEqual(readout.call_args.args[-1], 160)
        self.assertEqual(set(paths), {"16x9", "4x3"})

    def test_manual_preview_matches_export_at_tempo_change_and_skips_auto_selection(self):
        self.chart.write_text("&title=变速\n&wholebpm=90\n&first=1.5\n&lv_6=14+\n"
                              "&inote_6=(90){4}8,(160){16}1/5,2,3,4,5,6,7,8,E\n", encoding="utf-8")
        manifest, scene = player_scene(self.root, parse_maidata(str(self.chart)), 6, live=True)
        strip = MovieStrip(manifest, scene, 1920, 162)
        preview = _Scene(manifest, scene, lazy=True)
        with patch("mra.movie_strip.most_complex_window") as select:
            at_change = strip.cover_frame(2 / 3)
            self.assertNotEqual(strip.cover_frame(0.), at_change)
            self.assertEqual(cover_strip_image(preview, .65), at_change)
            with patch("mra.movie_strip._StripLayout.paint_readout") as readout:
                strip.cover_frame(.65)
            self.assertEqual(readout.call_args.args[-1], 160)
            with self.assertRaises(ValueError):
                strip.cover_frame(float("nan"))
        select.assert_not_called()

    def test_static_strip_crops_neighboring_hits_without_changing_the_movie(self):
        self.chart.write_text("&title=密集\n&wholebpm=120\n&lv_6=14+\n"
                              "&inote_6=(120){32}" + "1," * 43 + "E\n", encoding="utf-8")
        manifest, scene = player_scene(self.root, parse_maidata(str(self.chart)), 6, live=True)
        strip = MovieStrip(manifest, scene, 1920, 162)
        before = strip.frame(0.)
        # 第二颗为起点，窗口前后各有一颗本来会露出一半的青色三十二分音符。
        image = strip.cover_frame(.06)
        # 与只含窗口内 41 颗音符的谱面对照。最后一颗的时值随下一音变化，只比较音符区。
        self.chart.write_text("&title=密集\n&wholebpm=120\n&lv_6=14+\n"
                              "&inote_6=(120){32}," + "1," * 41 + "E\n", encoding="utf-8")
        trimmed = player_scene(self.root, parse_maidata(str(self.chart)), 6, live=True)
        expected = MovieStrip(*trimmed, 1920, 162).cover_frame()
        self.assertEqual(image.copy(0, 0, 1920, 147), expected.copy(0, 0, 1920, 147))
        self.assertEqual(before, strip.frame(0.))

    def test_dense_notes_keep_the_same_diameter_in_both_exported_jpegs(self):
        diameters = {"16x9": [], "4x3": []}
        for division in (16, 24, 32):
            self.chart.write_text("&title=密集\n&wholebpm=120\n&lv_6=14+\n"
                                  f"&inote_6=(120){{{division}}}" + "1," * 41 + "E\n", encoding="utf-8")
            for ratio, path in export_covers(self.root, 6).items():
                image = QImage(str(path))
                # 在判定圈中心竖直测量首音的填色直径，避开横向重叠和中心的连音数字。
                x = round(image.width() * .168)
                height = image.width() // 10
                top = image.height() - height
                rows = [y for y in range(top, top + height * 3 // 4)
                        if image.pixelColor(x, y).saturation() > 140 and image.pixelColor(x, y).value() > 150]
                diameters[ratio].append(max(rows) - min(rows) + 1)
        for ratio, sizes in diameters.items():
            self.assertLessEqual(max(sizes) - min(sizes), 2, (ratio, sizes))

    def test_excerpt_prefers_varied_rhythm_over_a_uniform_run(self):
        beats = [i / 4 for i in range(24)] + [10, 10.5, 11, 11.5] + [12 + i / 4 for i in range(13)]
        self.assertGreaterEqual(_excerpt_seconds([(b * .5, b, False) for b in beats]), 5.)
        self.assertEqual(_excerpt_seconds([(16., 32., False)]), 16.)
        self.assertLessEqual(_excerpt_seconds([(i / 8, i / 8, False) for i in range(81)]), 5.)

    def test_excerpt_avoids_overlapping_bursts_when_a_readable_passage_exists(self):
        beats = [i / 4 for i in range(21)] + [10.]
        for divisions in (6, 8, 12, 16, 32):
            for _ in range(5):
                beats.append(beats[-1] + 1 / divisions)
        self.assertEqual(_excerpt_seconds([(b, b, False) for b in beats]), 0.)
