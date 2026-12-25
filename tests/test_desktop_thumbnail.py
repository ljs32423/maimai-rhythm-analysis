"""缩略图裁切与注册生命周期，不依赖桌面会话或 Unity 进程。"""
import ctypes as ct
import os
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from mra.desktop import thumbnail
from mra.desktop.playfield import paint_corners


def bounds(rect):
    return rect.left, rect.top, rect.right, rect.bottom


class ThumbnailTests(unittest.TestCase):
    def test_playfield_keeps_judgement_ring_and_hides_corner_overlays(self):
        for side in (317, 1080):
            with self.subTest(side=side):
                image = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
                image.fill(Qt.transparent)
                with QPainter(image) as painter:
                    paint_corners(painter, QRectF(0, 0, side, side))
                for x, y in ((.02, .02), (.96, .10), (.23, .96), (.98, .98)):
                    self.assertEqual(image.pixel(int(x * side), int(y * side)), 0xff000000)
                for x, y in ((.5, .5), (.5, .01), (.99, .5), (.19, .19), (.81, .81)):
                    self.assertEqual(image.pixel(int(x * side), int(y * side)), 0)

    def test_centered_square_uses_physical_pixels(self):
        # 源为 16:9，裁去左右栏。目标为窄长区域，上下余量相差至多一像素。
        for args, expected in [
            ((0, 0, 2560, 1440), (560, 0, 2000, 1440)),
            ((620, 300, 500, 701), (620, 400, 1120, 900)),
            ((120, 40, 871, 360), (375, 40, 735, 400)),
            ((20, 30, 51, 51), (20, 30, 71, 81)),
        ]:
            with self.subTest(args=args):
                self.assertEqual(bounds(thumbnail._square(*args)), expected)

    @unittest.skipUnless(os.name == "nt", "按 Windows SDK ABI 检查结构")
    def test_packed_fields(self):
        self.assertEqual(ct.sizeof(thumbnail._Properties), 45)
        self.assertEqual(thumbnail._Properties.fVisible.offset, 37)
        self.assertEqual(thumbnail._Properties.fSourceClientAreaOnly.offset, 41)

    def test_registration_reused_until_hidden_or_source_replaced(self):
        dwm = Mock()
        size = [1920, 1080]
        updates = []
        masks = []

        def register(dst, src, handle):
            handle._obj.value = 456 if src == 99 else 123
            return 0

        def query(handle, result):
            result._obj.cx, result._obj.cy = size
            return 0

        def update(handle, props):
            p = props._obj
            if handle.value == 456:
                self.assertEqual(p.dwFlags, 0x0D)
                masks.append(bounds(p.rcDestination))
            else:
                self.assertEqual(handle.value, 123)
                updates.append((bounds(p.rcSource), bounds(p.rcDestination), p.fVisible))
            return 0

        dwm.DwmRegisterThumbnail.side_effect = register
        dwm.DwmQueryThumbnailSourceSize.side_effect = query
        dwm.DwmUpdateThumbnailProperties.side_effect = update
        with patch.object(thumbnail, "_dwm", dwm), patch.object(thumbnail, "MaskWindow") as mask:
            mask.return_value.winId.return_value = 99
            view = thumbnail.Thumbnail()
            for _ in range(3):
                view.show(1, 2, 60, 10, 980, 600)
            self.assertEqual(updates, [((420, 0, 1500, 1080), (250, 10, 850, 610), 1)])
            size[:] = 720, 720
            view.show(1, 2, 60, 10, 980, 600)
            self.assertEqual(updates[-1][0], (0, 0, 720, 720))
            view.show(1, 2, 60, 10, 980, 700)
            self.assertEqual(updates[-1][1], (200, 10, 900, 710))
            self.assertEqual(masks, [target for _, target, _ in updates])
            self.assertEqual([call.args[:2] for call in dwm.DwmRegisterThumbnail.call_args_list],
                             [(1, 2), (1, 99)])
            mask.assert_called_once()
            view.show(1, 3, 60, 10, 980, 700)
            self.assertEqual(dwm.DwmRegisterThumbnail.call_count, 4)
            self.assertEqual(dwm.DwmUnregisterThumbnail.call_count, 2)
            mask.return_value.close.assert_called_once()
            view.show(1, 3, 60, 10, 980, 0)
            view.hide()
            self.assertEqual(dwm.DwmUnregisterThumbnail.call_count, 4)
            dwm.DwmUpdateThumbnailProperties.side_effect = None
            dwm.DwmUpdateThumbnailProperties.return_value = -2147024809
            with self.assertRaisesRegex(OSError, "0x80070057"):
                view.show(1, 3, 0, 0, 100, 100)
            self.assertEqual(dwm.DwmUnregisterThumbnail.call_count, 6)
            self.assertEqual(mask.return_value.close.call_count, 3)

    def test_failed_mask_registration_releases_the_original_thumbnail(self):
        dwm = Mock()

        def register(dst, src, handle):
            if src == 99:
                return -2147024809
            handle._obj.value = 123
            return 0

        dwm.DwmRegisterThumbnail.side_effect = register
        with patch.object(thumbnail, "_dwm", dwm), patch.object(thumbnail, "MaskWindow") as mask:
            mask.return_value.winId.return_value = 99
            view = thumbnail.Thumbnail()
            with self.assertRaisesRegex(OSError, "DwmRegisterThumbnail"):
                view.show(1, 2, 0, 0, 700, 700)
            view.hide()
            dwm.DwmUnregisterThumbnail.assert_called_once()
            mask.return_value.close.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "使用 Windows EnumWindows 回调")
    def test_park_only_matches_our_own_viewer_on_negative_desktop(self):
        user = Mock()

        def enumerate_windows(callback, param):
            for hwnd in (101, 102, 103):
                if not callback(hwnd, param):
                    break

        def owner(hwnd, result):
            result._obj.value = 404 if hwnd == 101 else 22

        def name(hwnd, result, count):
            result.value = "Other" if hwnd == 102 else "UnityWndClass"

        def rect(hwnd, result):
            result._obj.left, result._obj.right = 200, 1480
            return True

        user.EnumWindows.side_effect = enumerate_windows
        user.GetWindowThreadProcessId.side_effect = owner
        user.GetClassNameW.side_effect = name
        user.GetWindowRect.side_effect = rect
        user.GetWindowLongW.return_value = 0x40000
        user.GetSystemMetrics.side_effect = {76: -2560, 77: -720}.__getitem__
        user.IsIconic.return_value = False
        with patch.object(thumbnail, "_user", user):
            self.assertEqual(thumbnail.locate_viewer(33), 0)
            user.SetWindowPos.assert_not_called()
            self.assertEqual(thumbnail.locate_viewer(22), 103)
            hwnd, _, x, y, _, _, flags = user.SetWindowPos.call_args.args
            self.assertEqual((hwnd, y), (103, -720))
            self.assertLess(x + 1280, -2560)
            self.assertEqual(flags & 0x51, 0x51)
            user.SetWindowLongW.assert_called_once_with(103, -20, 0x08000080)

    def test_unavailable_renderer(self):
        with patch.object(thumbnail, "_user", None), patch.object(thumbnail, "_dwm", None):
            self.assertEqual(thumbnail.locate_viewer(123), 0)
            view = thumbnail.Thumbnail()
            view.hide()
            with self.assertRaises(OSError):
                view.show(1, 2, 0, 0, 100, 100)
