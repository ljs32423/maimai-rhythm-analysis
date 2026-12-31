"""离屏验证原生节奏条的时间映射、导出兼容性和图层顺序。"""
from concurrent.futures import Future
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtQuick import QQuickWindow

from mra.desktop.strip import RhythmStrip, _Scene, _StripTile, _raster_tile
from mra.difficulty import sweep_json_path
from mra.export_player import _serialize_primitive, export_player, player_scene
from mra.sweeps import SweepEdits, beat_key
from mra.simai_parser import parse_maidata, parse_maidata_content
from mra.visualize import LABEL_AREA_H, LABEL_GAP, NOTE_AREA_H, NOTE_CY, NOTE_OUTER_DIAMETER, PX_PER_BEAT


def sample_scene():
    manifest = {
        "schema_version": 1,
        "media": {"video_offset_sec": 0.5},
        "timing": {
            "bpm_timeline": [
                {"time_sec": 0, "beat": 0, "bpm": 120},
                {"time_sec": 2, "beat": 4, "bpm": 60},
            ],
            "measure_boundaries": [0, 4, 7, 10],
            "meter_sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 4, "signature": "3/4"},
                {"start_beat": 10, "signature": "5/4"},
            ],
        },
    }
    primitives = [
        ("rect", 0, 0, 2000, 46, "#10151e", 1),
        ("line", 20, 5, 1400, 5, "#d7ebfa", 2),
        ("line", 400, 0, 400, 46, "#ffffff", 2),
        ("circle", 400, 23, 10, "#237dda", "none", 0),
        ("ring", 400, 23, 13, "#fd3700", 1, "3 2"),
    ]
    scene = {
        "schema_version": 1, "width": 2000, "height": 60,
        "px_per_beat": 100, "pad_x": 300,
        "primitives": sorted(
            [_serialize_primitive(p, i) for i, p in enumerate(primitives)],
            key=lambda p: p["x0"],
        ),
    }
    return manifest, scene


class RhythmStripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        self.item = RhythmStrip()
        self.item.setWidth(500)
        self.item.setHeight(60)

    def test_tempo_change_on_a_rounded_frame_boundary(self):
        manifest, picture = sample_scene()
        manifest["timing"]["bpm_timeline"] = [
            {"time_sec": 0, "beat": 0, "bpm": 180},
            {"time_sec": 10.666666667, "beat": 32, "bpm": 160},
            {"time_sec": 11.416666667, "beat": 34, "bpm": 140},
        ]
        scene = _Scene(manifest, picture)
        for frame, before, after in ((640, 180, 160), (685, 160, 140)):
            self.assertEqual(scene.state((frame - 1) * 1000 / 60)[1], before)
            self.assertEqual(scene.state(frame * 1000 / 60)[1], after)
            self.assertEqual(scene.tempo_pulse(frame * 1000 / 60), (-1, 0.))

    def test_tempo_pulse_replaces_previous_change_and_follows_chart_time(self):
        manifest, picture = sample_scene()
        manifest["timing"]["bpm_timeline"].extend([
            {"time_sec": 2.1, "beat": 4.1, "bpm": 60},  # 重复标记不重播
            {"time_sec": 2.3, "beat": 4.3, "bpm": 180},
        ])
        item = self.item
        item.set_scene(manifest, picture)
        for ms, expected in ((-1000, None), (0, None), (1999, None), (2000, (-1, 0)),
                             (2100, (-1, 100)), (2300, (1, 0)), (2400, (1, 100)),
                             (3099, (1, 799)), (3100, None), (2100, (-1, 100))):
            item.positionMs = ms
            self.assertEqual(item._readout.pulse, expected)
        self.assertEqual(item._readout.pulse.bounce, 1.)
        at_peak = self.render()
        self.assertGreater(at_peak.pixelColor(5, 30).blue(), at_peak.pixelColor(5, 30).red())
        item.positionMs = 2400
        accelerated = self.render()
        self.assertGreater(accelerated.pixelColor(5, 30).red(), accelerated.pixelColor(5, 30).blue())
        item.positionMs = 2100
        self.assertEqual(self.render(), at_peak)
        manifest["timing"]["bpm_timeline"] = [{"time_sec": 0, "beat": 0, "bpm": 60}]
        item.set_scene(manifest, picture)
        self.assertIsNone(item._readout.pulse)
        self.assertEqual(self.render().pixelColor(5, 30).name(), "#282828")

    def test_pulse_repaints_only_the_readout_and_leaves_the_marker_in_place(self):
        item = self.item
        item.setWidth(1250)
        item.setHeight(108)
        item.set_scene(*sample_scene())
        item.positionMs = 2000
        with patch.object(item._readout, "update") as refresh:
            item.positionMs = 2100
            refresh.assert_called_once()
            layout = item._readout.layout
            image = self.render()
            # 与同一帧不带动效的底板比较，检查白圈、光环、音符区和标注区。
            reference = QImage(image.size(), image.format())
            reference.fill(QColor("#10151e"))
            with QPainter(reference) as painter:
                layout.paint_readout(painter, item.bpm)
            y = round(layout.point.y())
            x = round(layout.marker + layout.radius)
            self.assertEqual(image.pixelColor(x - 1, y), reference.pixelColor(x - 1, y))
            self.assertGreater(image.pixelColor(x + 4, y).blue(), reference.pixelColor(x + 4, y).blue())
            self.assertEqual(image.pixelColor(layout.readout_width, y).name(), "#10151e")
            self.assertEqual(image.pixelColor(round(layout.marker), 11).name(), "#10151e")
            item.positionMs = 2300
            self.assertEqual(item._readout.pulse.bounce, 0.)
            item.positionMs = 2800
            self.assertIsNone(item._readout.pulse)
            refresh.reset_mock()
            item.positionMs = 2850
            refresh.assert_not_called()

    def render(self):
        image = QImage(int(self.item.width()), int(self.item.height()),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as painter:
            # 以和 Qt Quick 相同的层次，离屏合成预绘分段和固定读数。
            if self.item.ready:
                for tile in self.item._tiles:
                    painter.save()
                    painter.translate(self.item._content.x() + tile.x(), 0)
                    painter.setClipRect(tile.boundingRect())
                    tile.paint(painter)
                    painter.restore()
                self.item._readout.paint(painter)
        return image

    def test_sweep_recolor_matches_full_render_and_preserves_cached_scene(self):
        def paint(scene):
            image = QImage(1600, 162, QImage.Format.Format_RGB32)
            image.fill(0)
            with QPainter(image) as painter:
                scene.paint_tile(painter, 0, 1600, 162, .75, fit_labels=True)
            return bytes(image.constBits())

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "maidata.txt"
            path.write_text("&wholebpm=180\n&lv_5=13\n&inote_5=(180){16}1b,2x,3/6,(240){32}4,,,5,E\n",
                            encoding="utf-8")
            song = parse_maidata(str(path))
            base = _Scene(*player_scene(root, song, 5, live=True), lazy=True)
            initial = paint(base)
            keys = frozenset(beat_key(beat) for _, beat, _ in base.events)
            marked = base.with_sweeps(keys)
            self.assertIsNotNone(marked)
            self.assertIs(marked.spans, base.spans)
            self.assertEqual(marked.sweeps, [t * 1000 for t, _, _ in base.events])
            edits = sweep_json_path(root, 5)
            edits.parent.mkdir(parents=True)
            edits.write_text(SweepEdits("empty", keys).serialize(5), encoding="utf-8")
            rebuilt = _Scene(*player_scene(root, song, 5, live=True), lazy=True)
            self.assertNotEqual(paint(marked), initial)
            self.assertEqual(paint(marked), paint(rebuilt))
            self.assertEqual(paint(base), initial)
            reset = marked.with_sweeps(frozenset(beat_key(b) for _, b, enabled in base.events if enabled))
            self.assertEqual(paint(reset), initial)
            self.assertEqual(reset.events, base.events)

    def test_tempo_meter_boundaries_preroll_and_backward_seek(self):
        item = self.item
        item.positionMs = -1200
        item.set_scene(*sample_scene())
        self.assertTrue(item.ready, item.error)
        for ms, beat, bpm, measure, signature in (
            (-1200, 0, 120, 1, "4/4"),
            (1999, 3.998, 120, 1, "4/4"),
            (2000, 4, 60, 2, "3/4"),
            (4999, 6.999, 60, 2, "3/4"),
            (5000, 7, 60, 3, "3/4"),
            (8000, 10, 60, 4, "5/4"),
            (14000, 16, 60, 4, "5/4"),
            (500, 1, 120, 1, "4/4"),
        ):
            with self.subTest(ms=ms):
                item.positionMs = ms
                self.assertAlmostEqual(item._beat, beat)
                self.assertEqual((item.bpm, item.measure, item.signature), (bpm, measure, signature))

    def test_zoom_layer_order_and_long_line_intersection(self):
        self.item.set_scene(*sample_scene())
        # 窄屏使用 20% 判定位置。第一拍正好在判定点右边 100px。
        self.assertEqual(self.render().pixelColor(200, 23).name(), "#237dda")
        # 轨道和拍距成比例放大，圆点不能只在水平方向拉伸。
        self.item.setHeight(120)
        image = self.render()
        self.assertEqual(image.pixelColor(200, 46).name(), "#10151e")
        self.assertEqual(image.pixelColor(300, 46).name(), "#237dda")
        self.item.positionMs = 500
        self.assertEqual(self.render().pixelColor(100, 46).name(), "#237dda")
        self.item.positionMs = 4500
        # 导出器的 line.x1 是远在视口左边的起点，右端 x2 仍然可见。
        self.assertEqual(self.render().pixelColor(400, 10).name(), "#d7ebfa")

    def test_measure_and_event_navigation_uses_mixed_timing(self):
        manifest, scene = sample_scene()
        manifest["timing"]["rhythm_events"] = [(0, 0, True), (.25, .5, False), (2.2, 4.2, True)]
        manifest["timing"]["bpm_timeline"].append({"time_sec": 3, "beat": 5, "bpm": 60})
        self.item.set_scene(manifest, scene)
        for n, ms in enumerate([0., 2000., 5000., 8000.], 1):
            self.assertEqual(self.item.measureTime(n), ms)
            old = self.item.positionMs
            self.assertEqual(self.item.measureAt(ms), n)
            self.assertEqual(self.item.measureAt(ms - 1), max(1, n - 1))
            self.assertEqual(self.item.positionMs, old)
            self.item.positionMs = ms
            self.assertEqual(self.item.measure, n)
        self.assertLess(self.item.measureTime(0), 0)
        self.assertLess(self.item.measureTime(5), 0)
        self.item.positionMs = -200
        self.assertEqual(self.item.nearbyTime("sweep", 1), 0)
        self.assertEqual(self.item.nearbyTime("bpm", 1), 2000)
        self.item.positionMs = 2000
        self.assertLess(self.item.nearbyTime("bpm", 1), 0)
        self.assertEqual(self.item.nearbyTime("sweep", 1), 2200)
        self.item.positionMs = 2200.2
        self.assertEqual(self.item.nearbyTime("sweep", -1), 0)
        self.assertEqual(self.item.nearbyTime("bpm", -1), 2000)

    def test_hit_test_tracks_zoom_and_ignores_plate_or_labels(self):
        manifest, scene = sample_scene()
        manifest["timing"]["rhythm_events"] = [(0, 0, False), (.5, 1, True), (1., 2, False)]
        self.item.set_scene(manifest, scene)
        self.assertEqual(self.item.eventAt(200, 23)["seconds"], .5)
        self.assertEqual(self.item.eventAt(30, 23), {})
        self.assertEqual(self.item.eventAt(200, 54), {})
        self.item.setHeight(120)
        self.assertEqual(self.item.eventAt(200, 46), {})
        self.assertTrue(self.item.eventAt(300, 46)["marked"])
        self.item.positionMs = 500
        self.assertTrue(self.item.eventAt(100, 46)["marked"])
        self.assertEqual(self.item.eventAt(300, 46)["index"], 2)

    def test_height_alone_sets_diameter_and_sixteenths_stay_tangent(self):
        item = self.item
        for width, height, bpm, rate, zoom in (
            (1440, 810, 120, 1, 1), (1440, 810, 170, 1, 1), (1440, 810, 240, 1, 1),
            (1040, 660, 339, 2, 1), (1280, 720, 230.42, 1.5, 2), (1920, 1080, 370, .5, 1),
        ):
            with self.subTest(width=width, bpm=bpm, rate=rate, zoom=zoom):
                manifest, scene = sample_scene()
                scene["px_per_beat"] = PX_PER_BEAT
                timing = manifest["timing"]
                timing["bpm_timeline"] = [{"time_sec": 0, "beat": 0, "bpm": bpm}]
                timing["rhythm_events"] = [(0, 0, False), (15 / bpm, .25, True)]
                item.setWidth(width)
                item.setHeight(round(item.defaultHeight(height) * zoom))
                item.positionMs = 0
                item.set_scene(manifest, scene)
                layout = item._readout.layout
                self.assertTrue(all(t.zoom == layout.zoom for t in item._tiles))
                self.assertEqual(layout.zoom, 1.)
                diameter = NOTE_OUTER_DIAMETER * item.height() / scene["height"]
                self.assertAlmostEqual(diameter, PX_PER_BEAT * layout.scale_x / 4)
                self.assertGreater(layout.marker - layout.radius * layout.scale, layout.plate_width)
                y = item.height() * NOTE_CY / scene["height"]
                self.assertTrue(item.eventAt(layout.marker + diameter, y)["marked"])
                origin = item._content.x()
                item.positionMs = 15000 / bpm
                self.assertAlmostEqual(origin - item._content.x(), diameter)
                self.assertTrue(item.eventAt(layout.marker, y)["marked"])
                item.positionMs = rate * 1000
                movement = origin - item._content.x()
                self.assertAlmostEqual(movement, 4 * diameter * bpm * rate / 60)

    def test_rendered_sixteenths_touch_across_tiles_at_high_bpm(self):
        song = parse_maidata_content(
            "&title=Series\n&wholebpm=240\n&first=0\n&lv_5=13\n&inote_5=(240){16}" + "1," * 32 + "E\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            manifest, scene = player_scene(Path(tmp), song, 5, live=True)
        item = self.item
        item.setWidth(1440)
        item.setHeight(146)
        item.set_scene(manifest, scene)
        image = self.render()
        layout = item._readout.layout
        self.assertEqual(layout.zoom, 1.)
        y = round(item.height() * NOTE_CY / scene["height"])
        step = PX_PER_BEAT * layout.scale_x / 4
        self.assertAlmostEqual(step, 65.7)
        # 直接检查渲染图。相邻圆心之间的中点应落在白色外圈上，允许亚像素抗锯齿。
        visible = int((item.width() - layout.marker) / step - .5)
        self.assertGreater(visible, 15)
        for i in range(1, visible + 1):
            x = layout.marker + step * i
            self.assertEqual(item.eventAt(x, y)["index"], i)
            self.assertGreater(image.pixelColor(round(x), y).blue(), 200)
            edge = round(x + step / 2)
            pixels = [image.pixelColor(j, y) for j in (edge - 1, edge)]
            self.assertGreater(max(min(c.getRgb()[:3]) for c in pixels), 180)
        item.set_scene(manifest, _Scene(manifest, scene, lazy=True))
        self.assertEqual(image, self.render())

    def test_dense_text_bounds_match_on_live_and_serialized_scenes(self):
        song = parse_maidata_content(
            "&wholebpm=120\n&lv_5=14\n&inote_5=(120){96}7b,6,5,4,,,,,,"
            "7b,6,5,4,,,,,,7b,6,5,4,,,{128}1,2,3,4" + "," * 61 + "5,E\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            manifest, data = player_scene(Path(tmp), song, 5)
        live = _Scene(manifest, data, lazy=True)
        loaded = _Scene(manifest, json.loads(json.dumps(data)))
        self.item.setWidth(1440)
        self.item.setHeight(260)
        self.item.set_scene(manifest, live)
        image = self.render()
        self.item.set_scene(manifest, loaded)
        self.assertEqual(image, self.render())
        self.assertEqual(len(live.events), 17)
        for scene in (live, loaded):
            boxes = []
            for g in scene.visible(0, data["width"]):
                if g.kind != "text" or g.y < NOTE_AREA_H:
                    continue
                box = g.path.boundingRect().translated(g.x, g.y)
                self.assertAlmostEqual(box.center().x(), g.x)
                self.assertGreaterEqual(box.top(), NOTE_AREA_H)
                self.assertLessEqual(box.bottom(), NOTE_AREA_H + LABEL_AREA_H)
                self.assertFalse(any(box.intersects(other) for other in boxes))
                boxes.append(box)
            self.assertEqual(len(boxes), 16)

    def test_f11_134px_same_sixteenths_render_identically_across_tempos(self):
        item = self.item
        item.setWidth(1440)
        item.setHeight(134)
        reference = None
        with tempfile.TemporaryDirectory() as tmp:
            for bpm in (150, 180, 220, 256, 300, 370):
                with self.subTest(bpm=bpm):
                    song = parse_maidata_content(
                        f"&title=Size\n&wholebpm={bpm}\n&first=0\n&lv_5=14\n"
                        f"&inote_5=({bpm}){{16}}" + "1," * 64 + "E\n"
                    )
                    item.set_scene(*player_scene(Path(tmp), song, 5, live=True))
                    # 各曲均定位到第 2 小节起点。只对比轨道，排除左侧 BPM 数字。
                    item.positionMs = 4 * 60000 / bpm
                    layout = item._readout.layout
                    self.assertAlmostEqual(item._beat, 4)
                    self.assertAlmostEqual(PX_PER_BEAT * layout.scale_x / 4, 60.3)
                    notes = self.render().copy(320, 0, 1120, 134)
                    if reference is None:
                        reference = notes
                    else:
                        self.assertEqual(notes, reference)

    def test_tempo_change_keeps_one_scale_and_retimes_without_zoom_jump(self):
        manifest, scene = sample_scene()
        manifest["timing"]["bpm_timeline"][1]["bpm"] = 300
        self.item.setWidth(1440)
        self.item.setHeight(146)
        self.item.set_scene(manifest, scene)
        layout = self.item._readout.layout
        self.assertEqual(layout.zoom, 1.)
        self.item.positionMs = 1999
        before = self.item._content.x()
        self.item.positionMs = 2000
        middle = self.item._content.x()
        self.item.positionMs = 2001
        pitch = scene["px_per_beat"] * 146 / scene["height"]
        self.assertAlmostEqual(before - middle, pitch * 120 / 60000)
        self.assertAlmostEqual(middle - self.item._content.x(), pitch * 300 / 60000)
        self.assertIs(layout, self.item._readout.layout)
        self.item.positionMs = 1999
        self.assertAlmostEqual(before, self.item._content.x())
        self.assertEqual(self.item.positionMs, 1999)
        self.item.set_scene({}, {})
        self.assertIsNone(self.item._readout.layout)

    def test_live_frames_scroll_smoothly_across_tiles_and_tempo_change(self):
        item = self.item
        item.setWidth(1440)
        item.setHeight(146)
        item.set_scene(*sample_scene())
        pitch = 100 * 146 / 60
        for fps in (60, 119, 120):
            item.positionMs = 0.
            start = item._content.x()
            for frame in range(1, 6 * fps + 1):
                item.positionMs = frame * 1000 / fps
                seconds = frame / fps
                # 先是 120 BPM，2 秒后转 60 BPM。整段滚动会多次跨越纹理边界。
                beat = min(seconds, 2.) * 2 + max(0., seconds - 2.)
                self.assertAlmostEqual(start - item._content.x(), pitch * beat, places=6)

    def test_scrolling_reuses_tiles_and_does_not_repaint_the_marker(self):
        item = self.item
        item.set_scene(*sample_scene())
        tiles = tuple(item._tiles)
        initial = [tile.x() for tile in tiles]
        x = item._content.x()
        with patch.object(item._readout, "update") as refresh, \
                patch.object(type(tiles[0]), "update") as repaint:
            for ms in (8.33, 16.67, 25, 33.33):
                item.positionMs = ms
            self.assertAlmostEqual(item._content.x(), x - 6.666)
            refresh.assert_not_called()
            repaint.assert_not_called()
            item.positionMs = 1700
            repaint.assert_called_once()
            refresh.assert_not_called()
        self.assertEqual(tuple(item._tiles), tiles)
        self.assertEqual(sum(tile.x() != x for tile, x in zip(tiles, initial)), 1)
        item.positionMs = 0
        self.assertEqual([tile.x() for tile in tiles], initial)
        self.assertEqual(self.render().pixelColor(200, 23).name(), "#237dda")

    def test_prefetched_tile_matches_live_paint_at_fractional_and_double_dpi(self):
        scene = _Scene(*sample_scene(), lazy=True)
        tile = _StripTile(self.item)

        def paint(size):
            image = QImage(size, QImage.Format_RGB32)
            image.fill(QColor("#10151e"))
            with QPainter(image) as painter:
                painter.scale(size.width() / tile.width(), size.height() / tile.height())
                tile.paint(painter)
            return image

        for dpr in (1.25, 2.):
            with self.subTest(dpr=dpr):
                # 130 × 1.25 = 162.5，Qt 向上取到 163 个物理像素。
                before = scene.glyphs.copy()
                image = _raster_tile(scene, 1, 130, 1., dpr)
                self.assertEqual(scene.glyphs, before)
                self.assertEqual(image.height(), 163 if dpr == 1.25 else 260)
                tile.place(scene, 0, 130, 1.)
                tile.place(scene, 1, 130, 1., image)
                with patch.object(scene, "paint_tile", wraps=scene.paint_tile) as draw:
                    ready = paint(image.size())
                    draw.assert_not_called()
                    self.assertEqual(ready, paint(image.size()))
                    draw.assert_called_once()
                # 跨屏时不可把过期分辨率的位图放大或缩小后混入新图块。
                tile.place(scene, 0, 130, 1.)
                tile.place(scene, 1, 130, 1., image)
                with patch.object(scene, "paint_tile", wraps=scene.paint_tile) as draw:
                    paint(image.size() * 1.5)
                    draw.assert_called_once()

    def test_prefetch_consumes_only_the_next_tile_and_never_waits(self):
        window = QQuickWindow()
        item = self.item
        item.setParentItem(window.contentItem())
        item.set_scene(*sample_scene())
        item.prefetch = True
        item.positionMs = 10
        pending = item._next_tile
        image = pending.result(timeout=3)
        item.positionMs = 20
        self.assertIs(item._next_tile, pending)
        item.positionMs = 1700
        right = (item._first_tile + len(item._tiles) - 1) % len(item._tiles)
        self.assertIs(item._tiles[right]._image, image)
        self.assertIsNone(item._next_tile)

        # 工作线程尚未交付时不等结果。即使迟到的图像完成，也不能覆盖当前或后续图块。
        pending = Future()
        pending.set_running_or_notify_cancel()
        with patch.object(item._worker, "submit", return_value=pending), \
                patch.object(pending, "result", side_effect=AssertionError("等待了预绘")):
            item.positionMs = 1710
            item.positionMs = 6300
            self.assertIsNone(item._next_tile)
            pending.set_result(image)
            self.assertIsNone(item._tiles[(right + 1) % len(item._tiles)]._image)

    def test_failed_or_cancelled_prefetch_keeps_the_normal_paint_path(self):
        window = QQuickWindow()
        item = self.item
        item.setParentItem(window.contentItem())
        for cancelled in (True, False):
            pending = Future()
            if cancelled:
                pending.cancel()
            else:
                pending.set_exception(RuntimeError("预绘失败"))
            with self.subTest(cancelled=cancelled), patch.object(
                    item._worker, "submit", return_value=pending):
                item.prefetch = False
                item.positionMs = 0
                item.set_scene(*sample_scene())
                item.prefetch = True
                item.positionMs = 10
                self.assertIs(item._next_tile, pending)
                item.positionMs = 1700
                right = item._tiles[(item._first_tile - 1) % len(item._tiles)]
                self.assertIsNone(right._image)
                image = QImage(520, 60, QImage.Format_RGB32)
                with patch.object(item._scene, "paint_tile") as draw, QPainter(image) as painter:
                    right.paint(painter)
                    draw.assert_called_once()

    def test_prefetch_discards_obsolete_work_on_seek_resize_pause_and_new_song(self):
        window = QQuickWindow()
        item = self.item
        item.setParentItem(window.contentItem())
        for name, action in (
            ("seek", lambda: setattr(item, "positionMs", 550000)),
            ("resize", lambda: item.setHeight(90)),
            ("pause", lambda: setattr(item, "prefetch", False)),
            ("new song", lambda: item.set_scene(*sample_scene())),
            ("clear", lambda: item.set_scene({}, {})),
        ):
            with self.subTest(name=name), patch.object(
                    item._worker, "submit", side_effect=lambda *args: Future()) as submit:
                item.prefetch = False
                item.setHeight(60)
                item.positionMs = 0
                item.set_scene(*sample_scene())
                item.prefetch = True
                item.positionMs = 10
                queued = item._next_tile
                action()
                self.assertTrue(queued.cancelled())
                self.assertIsNot(item._next_tile, queued)
                if item._next_tile is not None:
                    self.assertIs(submit.call_args.args[1], item._scene)

    def test_tile_overlap_resize_and_large_seek(self):
        item = self.item
        item.set_scene(*sample_scene())
        item.setWidth(1536)
        image = self.render()
        # 横线跨过多个分块边界，不得出现背景色裂缝。
        # 避开 x≈358 的白色小节线与 x≈1358 的线段端点。
        self.assertEqual({image.pixelColor(i, 5).name() for i in range(400, 1300)}, {"#d7ebfa"})
        pool = tuple(item._tiles)
        item.positionMs = 550000
        self.assertEqual(tuple(item._tiles), pool)
        item.positionMs = 0
        self.assertEqual(image, self.render())
        item.setWidth(500)
        self.assertLess(len(item._tiles), len(pool))
        self.assertEqual(self.render().pixelColor(200, 23).name(), "#237dda")

    def test_indexed_scene_is_pixel_identical_and_defers_offscreen_glyphs(self):
        manifest, scene = sample_scene()
        scene["primitives"].append(_serialize_primitive(
            ("text", 1800, 18, "BPM 200", "#ffff33", 10, "bold", "normal", "start"), 5))
        self.item.set_scene(manifest, scene)
        regular = self.render()
        self.item.positionMs = 15000
        end = self.render()
        self.item.positionMs = 0
        lazy = _Scene(manifest, scene, lazy=True)
        self.item.set_scene(manifest, lazy)
        self.assertEqual(regular, self.render())
        self.assertIsInstance(lazy.glyphs[-1], dict)
        self.item.positionMs = 15000
        self.assertEqual(end, self.render())
        self.assertNotIsInstance(lazy.glyphs[-1], dict)

    def test_default_scale_pentagon_bpm_and_play_marker(self):
        item = self.item
        item.set_scene(*sample_scene())
        scale = 1.8
        self.assertEqual(item.implicitHeight(), (NOTE_AREA_H + LABEL_AREA_H + LABEL_GAP) * scale)
        item.setHeight(item.implicitHeight())
        item.setWidth(1250)
        x = round(item.width() * .168)
        y = round(NOTE_CY * scale)
        radius = round((NOTE_OUTER_DIAMETER + 2) * scale / 2)
        image = self.render()
        self.assertEqual(image.pixelColor(x + round(100 * scale), y).name(), "#237dda")
        # 判定圈只有 2px 的白色描边和 1px 的外阴影，没有贯穿的竖线。
        self.assertEqual(image.pixelColor(x, 2).name(), "#10151e")
        self.assertGreater(image.pixelColor(x + radius - 1, y).lightness(), 247)
        self.assertLess(image.pixelColor(x + radius, y).red(), 16)
        # 同一横坐标在尖端和上下边缘分别穿过白边和深色底。
        self.assertEqual(image.pixelColor(122, 54).name(), "#ffffff")
        self.assertEqual(image.pixelColor(122, 2).name(), "#10151e")
        self.assertEqual(image.pixelColor(128, 54).name(), "#282828")
        self.assertEqual(image.pixelColor(110, 54).name(), "#282828")
        # 变速时白边和判定圈不动，淡出后只有 BPM 数值发生变化。
        item.positionMs = 2000
        self.assertEqual(self.render().pixelColor(122, 54).name(), "#ffffff")
        item.positionMs = 2800
        updated = self.render()
        self.assertEqual(image.copy(0, 20, 105, 25), updated.copy(0, 20, 105, 25))
        self.assertNotEqual(image.copy(0, 45, 105, 40), updated.copy(0, 45, 105, 40))

    def test_live_scene_matches_export_without_creating_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            song = Path(tmp) / "原生 播放器"
            song.mkdir()
            maidata = song / "maidata.txt"
            maidata.write_text(
                "&title=测试\n&wholebpm=120\n&first=0\n&inote_5=(120){4}1,A1,(180)3b,4x,E\n",
                encoding="utf-8",
            )
            self.item.set_scene(*player_scene(song, parse_maidata(str(maidata)), 5, live=True))
            self.assertTrue(self.item.ready, self.item.error)
            self.assertEqual(list(song.iterdir()), [maidata])
            live_frame = self.render()
            path = export_player(song, 5)
            self.item.manifestPath = str(path)
            self.assertTrue(self.item.ready, self.item.error)
            self.assertEqual(self.render(), live_frame)
            self.assertEqual(self.item.bpm, 120)
            self.item.positionMs = 1000
            self.assertEqual(self.item.bpm, 180)
            pulse = self.render().pixelColor(0, 59)
            self.assertGreater(pulse.red(), pulse.blue())
            self.assertEqual(self.render().pixelColor(85, 59).name(), "#ffffff")
            self.item.positionMs = 1800
            self.assertEqual(self.render().pixelColor(0, 59).name(), "#282828")
            self.item.manifestPath = ""
            self.assertFalse(self.item.ready)
            self.assertEqual(self.item.error, "")
            self.assertEqual(self.item.measure, 0)
            path.write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
            self.item.manifestPath = str(path)
            self.assertFalse(self.item.ready)
            self.assertTrue(self.item.error)

    def test_invalid_scene_does_not_keep_previous_song(self):
        item = self.item
        manifest, scene = sample_scene()
        item.set_scene(manifest, scene)
        self.assertTrue(item.ready)
        scene["primitives"] = [{"order": 0, "type": "broken"}]
        item.set_scene(manifest, scene)
        self.assertFalse(item.ready)
        self.assertTrue(item.error)
        self.assertEqual(item.bpm, 0)
        self.render()
        item.set_scene(*sample_scene())
        self.assertTrue(item.ready)
        self.assertFalse(item.error)
        item.set_scene({}, {})
        self.assertFalse(item.ready)
        self.assertFalse(item.error)
