"""验证成片节奏条的颜色、时间映射、跨块插值和缓存。"""
import unittest
from unittest.mock import patch

from PySide6.QtGui import QGuiApplication, QImage

from mra.export_player import _serialize_primitive
from mra.movie_strip import MovieStrip


def strip(zoom=1.0):
    manifest = {
        "schema_version": 1,
        "timing": {
            "bpm_timeline": [{"time_sec": 0, "beat": 0, "bpm": 120},
                             {"time_sec": 2, "beat": 4, "bpm": 60}],
            "measure_boundaries": [0, 4],
            "meter_sections": [{"start_beat": 0, "signature": "4/4"},
                               {"start_beat": 4, "signature": "3/4"}],
        },
    }
    # 判定点位于 1250 * .168 = 210，初始滚动偏移为 0。
    primitives = [
        ("rect", 0, 0, 2400, 108, "#000000", 1),
        ("line", 0, 90, 2000, 90, "#ffffff", 2),
        ("circle", 310, 54, 14, "#237dda", "none", 0),
        ("rect", 512, 0, 1, 20, "#ff0000", 1),
        ("circle", 710, 54, 14, "#de7110", "none", 0),
    ]
    scene = {
        "schema_version": 1, "width": 2400, "height": 108, "px_per_beat": 100, "pad_x": 210,
        "primitives": [_serialize_primitive(p, i) for i, p in enumerate(primitives)],
    }
    return MovieStrip(manifest, scene, 1250, 108, zoom)


class MovieStripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def test_opaque_bgra_preroll_and_independent_frames(self):
        movie = strip()
        frame = movie.frame(-2)
        self.assertEqual(frame, movie.frame(0))
        self.assertEqual(len(frame), 1250 * 108 * 4)
        self.assertEqual(set(frame[3::4]), {255})
        start = (54 * 1250 + 310) * 4
        self.assertEqual(frame[start:start + 4], bytes.fromhex("da7d23ff"))
        self.assertNotEqual(frame, movie.frame(.5))
        self.assertEqual(frame, movie.frame(0))
        with self.assertRaises(ValueError):
            movie.frame(float("nan"))

    def test_tempo_change_and_zoom_align_notes_with_fixed_marker(self):
        movie = strip(1.5)

        def render(seconds):
            return QImage(movie.frame(seconds), 1250, 108, QImage.Format.Format_RGB32)

        self.assertEqual(movie.state(-1), (0, 120, 1, "4/4"))
        self.assertEqual(movie.state(2), (4, 60, 2, "3/4"))
        self.assertEqual(movie.state(3), (5, 60, 2, "3/4"))
        self.assertEqual(render(0).pixelColor(360, 54).name(), "#237dda")
        self.assertEqual(render(.5).pixelColor(210, 54).name(), "#237dda")
        self.assertEqual(render(3).pixelColor(210, 54).name(), "#de7110")
        self.assertNotEqual(render(1.999).copy(0, 45, 105, 40), render(2).copy(0, 45, 105, 40))

    def test_subpixel_scroll_across_tile_boundary(self):
        movie = strip()
        for shift in (0, .25, .5, .75, 1):
            # 120 BPM，每拍 100 像素，红色竖线从新块第一列向上一块运动。
            image = QImage(movie.frame(shift / 200), 1250, 108, QImage.Format.Format_RGB32)
            self.assertAlmostEqual(image.pixelColor(511, 5).red(), shift * 255, delta=1)
            self.assertAlmostEqual(image.pixelColor(512, 5).red(), (1 - shift) * 255, delta=1)
            self.assertEqual({image.pixelColor(x, 90).name() for x in range(250, 1250)}, {"#ffffff"})

    def test_bounded_cache_reuses_visible_tiles_and_readout(self):
        movie = strip()
        frame = movie.frame(0)
        with patch.object(movie, "_tile", wraps=movie._tile) as tile, \
                patch.object(movie._layout, "paint_readout", wraps=movie._layout.paint_readout) as plate:
            for i in range(1, 61):
                movie.frame(i / 60)
            tile.assert_not_called()
            plate.assert_not_called()
            movie.frame(2)
            plate.assert_called_once()
            tile.assert_called_once()
        movie.frame(750)
        self.assertLessEqual(len(movie._tiles), 4)
        self.assertEqual(frame, movie.frame(0))
