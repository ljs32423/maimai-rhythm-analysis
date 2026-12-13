"""验证原生谱面预览采用的滑条几何、时间和离屏跳转。"""
import unittest

from PySide6.QtGui import QGuiApplication, QImage, QPainter

from mra.desktop.playfield import Playfield, Preview, button
from mra.simai_parser import parse_inote


def preview(text):
    notes, _, _ = parse_inote(text + ",E", 120)
    return Preview.prepare(notes)


class PlayfieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def test_slide_operators_and_fan_endpoints(self):
        for token in ("1-4", "1>4", "1<7", "1^3", "1p4", "1q6", "1pp3", "1qq7",
                      "1s5", "1z5", "1V35", "1v6", "1w5"):
            with self.subTest(token=token):
                data = preview(token + "[4:1]")
                paths, = data.slides.values()
                targets = [4, 5, 6] if token == "1w5" else [int(token[-1])]
                self.assertEqual(len(paths), len(targets))
                for path in paths:
                    self.assertGreater(path.length, 0)
                    self.assertAlmostEqual(path.start, 0.5)
                    self.assertAlmostEqual(path.end, 1)
                    self.assertLess((path.point(0) - button(1)).manhattanLength(), 0.1)
                for target in targets:
                    self.assertTrue(any((path.point(1) - button(target)).manhattanLength() < 0.1
                                        for path in paths))

    def test_branch_with_connected_slide_uses_its_own_wait_and_travel(self):
        data = preview("1-4b[4:1]*<8-5-8[0.25##0.5]")
        first, second = data.slides.values()
        self.assertEqual((first[0].start, first[0].end), (0.5, 1))
        self.assertEqual((second[0].start, second[0].end), (0.25, 0.75))
        self.assertGreater(second[0].length, first[0].length)
        self.assertEqual(data.hits, [0, 0.75, 1])

    def test_seek_back_restores_the_same_frame_and_clear_removes_notes(self):
        item = Playfield()
        item.setWidth(500)
        item.setHeight(500)

        def frame(ms):
            item.positionMs = ms
            image = QImage(500, 500, QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            with QPainter(image) as painter:
                item.paint(painter)
            return image

        empty = frame(0)
        item.set_chart(preview("1xw5b[4:1]/4h[4:2],Chf[8:1],3b/B3,7x"))
        self.assertEqual(frame(-1000), empty)
        active = frame(625)
        self.assertNotEqual(active, empty)
        self.assertNotEqual(active, frame(1500))
        self.assertEqual(active, frame(625))
        item.set_chart(None)
        self.assertEqual(frame(625), empty)
