"""成片编码测试使用本地合成的短片，无需连接 MajdataViewX。"""
from __future__ import annotations

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtGui import QGuiApplication, QImage

from mra import export_movie as movie
from mra.analysis_layout import analysis_layout
from mra.desktop.strip import _StripLayout
from mra.difficulty import movie_cover_paths
from mra.export_player import player_scene
from mra.ffmpeg_capabilities import find_binary
from mra.movie_panel import MoviePanel, _title_lines
from mra.simai_parser import parse_maidata
from mra.strip_sizing import MAX_SCROLL_SPEED, READ_AHEAD_SECONDS, export_height


class ExportMovieTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "中文 #1"
        self.root.mkdir()
        (self.root / "maidata.txt").write_text(
            "&title=Test:Song / 01?\n&artist=音频\n&wholebpm=120\n&first=0.2\n"
            "&lv_6=13+\n&inote_6=(120){8}1,2,3,E\n", encoding="utf-8")
        (self.root / "track.mp3").touch()
        self.enterContext(patch.object(movie, "require_viewer", return_value=self.root))
        self.audio = self.enterContext(patch.object(movie, "prepare_audio", return_value=1.))
        self.target = movie.movie_path(self.root, 6, "Test:Song / 01?")
        self.notify = Mock()

    def test_circle_removes_corners_and_keeps_center_and_source(self):
        for side in (81, 918, 877):
            with self.subTest(side=side):
                source = np.full((side, side, 4), 255, np.uint8)
                destination = np.zeros_like(source)
                destination[:, :, 3] = 255
                mask = movie._Playfield(side)
                mask.draw(destination, source)
                self.assertEqual(destination[0, 0].tolist(), [0, 0, 0, 255])
                self.assertEqual(destination[-3, 4].tolist(), [0, 0, 0, 255])
                self.assertEqual(destination[side // 2, side // 2, 0], 255)
                self.assertTrue(np.any((destination[:, :, 0] > 0) & (destination[:, :, 0] < 255)))
                self.assertTrue(np.all(source == 255))
                mask.draw(destination, np.full_like(source, [4, 8, 12, 255]))
                self.assertEqual(destination[side // 2, side // 2].tolist(), [4, 8, 12, 255])
                self.assertTrue(np.all(destination[:, :, 3] == 255))

    def test_movie_and_preview_share_strip_speed_and_balanced_margins(self):
        path = self.root / "maidata.txt"
        path.write_text(path.read_text(encoding="utf-8").replace("{8}1,2,3", "{16}1,(360)2,3"),
                        encoding="utf-8")
        song = parse_maidata(str(path))
        manifest, scene = player_scene(self.root, song, 6, live=True)
        for zoom, height in ((.5, 81), (1, 162), (1.25, 203), (2, 324)):
            with self.subTest(zoom=zoom):
                self.assertEqual(export_height(movie.HEIGHT, zoom), height)
                layout = analysis_layout(movie.WIDTH, movie.HEIGHT, height)
                self.assertLessEqual(abs(movie.WIDTH - layout.card_x - layout.card_width - layout.left), 2)
                self.assertLess(layout.left + layout.side, layout.card_x)
                self.assertEqual(layout.side + height, movie.HEIGHT)
                strip = movie.MovieStrip(manifest, scene, movie.WIDTH, height)
                preview = _StripLayout(strip._scene, movie.WIDTH, height, playback_rate=1.)
                self.assertEqual(strip._layout.zoom, preview.zoom)
                self.assertEqual(strip._layout.radius, preview.radius)
                speed = strip._layout.scale_x * strip._scene.spacing * 360 / 60
                self.assertLessEqual(speed, MAX_SCROLL_SPEED + .0001)
                self.assertGreaterEqual((movie.WIDTH - preview.marker) / speed, READ_AHEAD_SECONDS)
                self.assertEqual(len(strip.frame(.5)), movie.WIDTH * height * 4)
        for zoom in (0, 2.1, float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "轨道高度"):
                movie.export_movie(self.root, 6, self.notify, strip_zoom=zoom)

    def test_panel_long_title_missing_art_and_dynamic_updates(self):
        title = "长曲名 🎵 PRAVARGYAZOOQA " * 8
        lines, _ = _title_lines(title, 418)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))
        data = dict(title=title, chartType="DX", difficultyName="Re:MASTER", level="14+",
                    difficulty=6, artist="歌手", designer="谱师", bpmRange="120 – 360",
                    chartDuration="12:00", genre="maimai", version="TEST")
        panel = MoviePanel(data, None, 1234, 720, 614)
        self.assertLess(panel.height, movie.HEIGHT - export_height(movie.HEIGHT, 2))

        def render(seconds, measure, signature):
            buf = panel.frame(seconds, measure, signature)
            return np.frombuffer(buf, np.uint8).reshape(panel.height, panel.width, 4).copy()

        first = render(0, 1, "4/4")
        later = render(300, 730, "7/8")
        self.assertTrue(np.array_equal(first[:panel._top], later[:panel._top]))
        self.assertFalse(np.array_equal(first[panel._top:], later[panel._top:]))
        self.assertTrue(np.array_equal(first, render(0, 1, "4/4")))
        self.assertTrue(np.array_equal(first, render(0, 1, "4/4")))

    def test_movie_name(self):
        self.assertEqual(self.target.relative_to(self.root).as_posix(),
                         "outputs/ReMASTER/movie/【maimai节奏解析】Test Song 01 [标准] ReMASTER.mp4")

    def test_chart_types_and_same_type_versions_have_distinct_names(self):
        names = {movie.movie_path(self.root / key, 5, "39").name
                 for key in ("39", "39 [DX]", "39 [DX] [2]", "39 [改版]")}
        self.assertEqual(len(names), 4)
        self.assertIn("【maimai节奏解析】39 [DX] MASTER.mp4", names)
        self.assertIn("【maimai节奏解析】39 [标准] MASTER.mp4", names)

    def test_keep_both_never_replaces_old_or_numbered_file(self):
        target = self.root / "成片.mp4"
        source = self.root / "tmp.mp4"
        target.write_bytes(b"old")
        (self.root / "成片 (2).mp4").write_bytes(b"two")
        source.write_bytes(b"new")
        actual = movie._publish_movie(source, target, True)
        self.assertEqual(actual.name, "成片 (3).mp4")
        self.assertEqual(actual.read_bytes(), b"new")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual((self.root / "成片 (2).mp4").read_bytes(), b"two")

    def export(self):
        return movie.export_movie(self.root, 6, self.notify)

    def test_custom_directory_replaces_previous_movie_only_after_verification(self):
        folder = self.root.parent / "投稿 成片 #2"
        target = movie.movie_path(self.root, 6, "Test:Song / 01?", output_dir=folder)
        self.assertEqual(target, folder / self.target.name)
        folder.mkdir()
        target.write_bytes(b"previous")
        covers = movie_cover_paths(target)
        for cover in covers.values():
            cover.write_bytes(b"previous jacket")
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="libx264")

        def verify(temp_path, frames):
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertEqual(temp_path.read_bytes(), b"new")
            for cover in covers.values():
                self.assertEqual(cover.read_bytes(), b"previous jacket")

        def encode(command, *args):
            Path(command[-1]).write_bytes(b"new")

        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "_verify", side_effect=verify) as check, \
                patch.object(movie, "_encode", side_effect=encode):
            path = movie.export_movie(self.root, 6, self.notify, output_dir=folder)
        check.assert_called_once()
        self.assertEqual(path, target)
        self.assertEqual(path.read_bytes(), b"new")
        self.assertCountEqual(folder.iterdir(), [target, *covers.values()])
        for ratio, size in (("16x9", (1920, 1080)), ("4x3", (1440, 1080))):
            self.assertTrue(covers[ratio].read_bytes().startswith(b"\xff\xd8"))
            self.assertEqual(QImage(str(covers[ratio])).size().toTuple(), size)
            self.assertLess(covers[ratio].stat().st_size, 2_000_000)
        self.assertFalse((self.root / "outputs").exists())

    def test_keep_both_reserves_one_stem_for_all_three_outputs(self):
        output = self.root.parent / "投稿"
        output.mkdir()
        target = output / "成片 #2.mp4"
        old = [movie_cover_paths(target)["4x3"], output / "成片 #2 (2).mp4",
               movie_cover_paths(output / "成片 #2 (3).mp4")["16x9"]]
        for item in old:
            item.write_bytes(b"old")
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "_verify"), \
                patch.object(movie, "_encode", side_effect=lambda cmd, *a: Path(cmd[-1]).write_bytes(b"new")):
            path = movie.export_movie(self.root, 6, self.notify, output_dir=output,
                                      output_name=target.name, keep_both=True)
        self.assertEqual(path, output / "成片 #2 (4).mp4")
        self.assertCountEqual(output.iterdir(), [*old, path, *movie_cover_paths(path).values()])
        for item in old:
            self.assertEqual(item.read_bytes(), b"old")

    def test_cover_failure_preserves_verified_movie_and_reports_warning(self):
        self.target.parent.mkdir(parents=True)
        old = movie_cover_paths(self.target)["16x9"]
        old.write_bytes(b"old cover")
        warnings = []
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "_verify"), \
                patch.object(movie, "_encode", side_effect=lambda cmd, *a: Path(cmd[-1]).write_bytes(b"new")), \
                patch.object(movie, "render_covers", side_effect=OSError("图片保存出错")):
            path = movie.export_movie(self.root, 6, self.notify, on_cover_warning=warnings.append)
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual(old.read_bytes(), b"old cover")
        self.assertEqual(len(warnings), 1)
        self.assertIn("图片保存出错", warnings[0])
        self.assertCountEqual(path.parent.iterdir(), [old, path])

    def test_incomplete_output_keeps_previous_movie_and_checks_fallback(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"previous")
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="h264_nvenc")
        source = {"streams": [{"codec_type": "video", "duration": "1"}]}
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "probe_video", return_value=source), \
                patch.object(movie, "_encode") as encode:
            with self.assertRaisesRegex(RuntimeError, "帧数"):
                self.export()
        self.assertEqual(encode.call_count, 2)
        for call, codec in zip(encode.call_args_list, ("h264_nvenc", "libx264")):
            self.assertIn(codec, call.args[0])
            self.assertEqual(call.args[4:6], (.2, 60))
            self.assertIn("pipe:0", call.args[0])
            self.assertEqual(sum(arg.endswith(".mp4") for arg in call.args[0]), 1)
        self.assertEqual(self.target.read_bytes(), b"previous")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    @unittest.skipUnless(find_binary("ffmpeg") and find_binary("ffprobe"), "需要 FFmpeg 与 ffprobe")
    def test_encodes_full_frame_with_sound_and_synced_strip(self):
        ffmpeg = find_binary("ffmpeg")

        def audio(track, notes, first, sfx, output):
            self.assertEqual((track, len(notes), first, sfx),
                             (self.root / "track.mp3", 3, .2, self.root / "SFX"))
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=660:duration=1", str(output)], check=True)
            return 1.

        def frames(folder, difficulty, count, fps, side):
            self.assertEqual((folder, difficulty, count, fps), (self.root, 6, 60, 60))
            picture = np.full((side, side, 4), [0, 0, 255, 255], np.uint8)
            for _ in range(count):
                yield picture

        self.audio.side_effect = audio
        cap = SimpleNamespace(ffmpeg=ffmpeg, selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "live_frames", side_effect=frames):
            path = self.export()
        self.assertEqual(path, self.target)
        self.assertEqual(list(self.root.rglob("*.mp4")), [path])
        self.assertCountEqual(path.parent.iterdir(), [path, *movie_cover_paths(path).values()])
        self.assertFalse(self.audio.call_args.args[-1].exists())
        movie._verify(path, 60)
        self.assertEqual(self.notify.call_args.args[0], 1)

        def pixels(region):
            return subprocess.check_output([
                ffmpeg, "-v", "error", "-i", str(path), "-vf", f"crop={region}",
                "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
            ])

        # 音频起点前节奏条静止，进入谱面后每帧都有位移。
        strip = pixels("480:144:200:936")
        length = 480 * 144 * 3
        self.assertEqual(len(strip), 60 * length)
        a, b, c = [strip[i*length:(i+1)*length] for i in (0, 8, 22)]
        self.assertGreater(sum(abs(x-y) for x, y in zip(a, c)),
                           5 * sum(abs(x-y) for x, y in zip(a, b)))
        center = pixels("8:8:594:460")
        self.assertLess(max(pixels("20:20:132:862")), 12)
        self.assertLess(max(pixels("20:20:970:14")), 12)
        self.assertGreater(min(center[0::3]), 210)
        self.assertLess(max(center[1::3]), 40)
        self.assertGreater(max(pixels("570:360:1234:198")), 160)
