"""离线验证预览窗口计时，不需要 Windows、Unity 或曲库文件。"""
import unittest

import numpy as np
from PySide6.QtGui import QImage

from mra.desktop.viewer_clock import ViewerClock, clock_ms


def timestamp(text):
    """构造等宽笔画，保留预览时码的窄体 1、斜线 0 和标点。"""
    pixels = np.zeros((27, 200), dtype=np.uint8)
    x = 17
    for char in text:
        if char in ":.":
            pixels[22:, x:x + 5] = 255
            if char == ":":
                pixels[11:16, x:x + 5] = 255
            x += 9
        elif char == "1":
            pixels[:5, x:x + 11] = pixels[:, x + 6:x + 11] = 255
            x += 14
        else:
            digit = pixels[:, x:x + 16]
            if char != "4":
                digit[:5] = 255
            if char not in "07":
                digit[11:16] = 255
            if char not in "47":
                digit[22:] = 255
            if char in "045689":
                digit[:11, :5] = 255
            if char not in "56":
                digit[:11, 11:] = 255
            if char in "0268":
                digit[16:, :5] = 255
            if char != "2":
                digit[16:, 11:] = 255
            if char == "0":
                np.fill_diagonal(digit[6:], 255)
            x += 19
    return QImage(pixels.data, 200, 27, 200, QImage.Format_Grayscale8).copy()


class ViewerClockTests(unittest.TestCase):
    def test_read_audio_time_in_ms(self):
        for text, ms in [("0:22.5549", 22554.9), ("1:38.0671", 98067.1),
                         ("0:00.0000", 0.), ("12:34.5678", 754567.8)]:
            with self.subTest(text=text):
                self.assertAlmostEqual(clock_ms(timestamp(text)), ms)

    def test_missing_and_malformed_clock(self):
        self.assertIsNone(clock_ms(QImage()))
        self.assertIsNone(clock_ms(timestamp("")))
        self.assertIsNone(clock_ms(timestamp("0:60.0000")))
        self.assertIsNone(clock_ms(timestamp("0.22.5549")))

    def test_bright_effect_widens_the_edge_of_the_time_display(self):
        image = timestamp("0:34.0291")
        # 左侧数字 0 本来 16 列宽。特效使右边缘在原阈值下变成第 17 列。
        pixels = np.frombuffer(image.bits(), np.uint8).reshape(27, -1)
        pixels[9:13, 33] = 170
        self.assertAlmostEqual(clock_ms(image), 34029.1)
        pixels[9:13, 33] = 255
        self.assertIsNone(clock_ms(image))

    def test_recording_tolerates_soft_glyph_edges_and_rejects_bad_time(self):
        image = timestamp("2:25.7500")
        pixels = np.frombuffer(image.bits(), np.uint8).reshape(27, -1)
        pixels[:5, 33] = 215
        pixels[9:20, 187:199] = 220
        self.assertIsNone(clock_ms(image))
        self.assertAlmostEqual(clock_ms(image, recording=True), 145750.)
        for bad in ("", "0:60.0000", "0.22.5549"):
            self.assertIsNone(clock_ms(timestamp(bad), recording=True))

    def test_no_advance_in_buffer_period_at_any_rate(self):
        for rate in (.5, 1., 1.5, 2.):
            running = ViewerClock(4000).play(1., rate)
            self.assertEqual(running.at(1.025), 4000)
            self.assertAlmostEqual(running.at(1.54), 4000 + 500 * rate)
            self.assertEqual(running.pause(1.025, None).at(2.), 4000)

    def test_invalid_or_stale_samples_keep_estimate(self):
        running = ViewerClock(18000).play(10., 1.)
        for value in (None, 0., 17999.9, 18000., 80000.):
            with self.subTest(value=value):
                self.assertAlmostEqual(running.pause(10.44, value).at(20), 18400.)
