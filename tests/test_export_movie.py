"""成片编码测试使用本地合成的短片，无需连接 MajdataViewX。"""
from __future__ import annotations

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6.QtGui import QGuiApplication

from mra import export_movie as movie
from mra.ffmpeg_capabilities import find_binary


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
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="libx264")

        def verify(temp_path, frames):
            self.assertEqual(target.read_bytes(), b"previous")
            self.assertEqual(temp_path.read_bytes(), b"new")

        def encode(command, *args):
            Path(command[-1]).write_bytes(b"new")

        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "_verify", side_effect=verify) as check, \
                patch.object(movie, "_encode", side_effect=encode):
            path = movie.export_movie(self.root, 6, self.notify, output_dir=folder)
        check.assert_called_once()
        self.assertEqual(path, target)
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual(list(folder.iterdir()), [target])
        self.assertFalse((self.root / "outputs").exists())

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
        self.assertGreater(min(center[0::3]), 210)
        self.assertLess(max(center[1::3]), 40)
        self.assertGreater(max(pixels("570:360:1234:198")), 160)
