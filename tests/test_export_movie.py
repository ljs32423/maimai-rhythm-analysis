"""成片编码测试使用本地合成的短片，无需连接 MajdataViewX。"""
from __future__ import annotations

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtGui import QGuiApplication

from mra import export_movie as movie
from mra.ffmpeg_capabilities import find_binary
from mra.render_preview import _recorded_frames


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
        self.preview = self.root / "preview.mp4"
        self.target = movie.movie_path(self.root, 6, "Test:Song / 01?")
        self.notify = Mock()

    def test_movie_name_and_recording_report(self):
        self.assertEqual(self.target.relative_to(self.root).as_posix(),
                         "outputs/ReMASTER/movie/【maimai节奏解析】Test Song 01 ReMASTER.mp4")
        self.assertEqual(_recorded_frames(self.root), 0)
        (self.root / "ffmpeg-demo.log").write_bytes(
            b"x" * 50000 + b"\nframe= 199 fps=60\n[libx264 @ 123] frame=219 QP=19.0\nframe=2")
        self.assertEqual(_recorded_frames(self.root), 219)

    def export(self):
        return movie.export_movie(self.root, 6, self.notify, preview_path=self.preview, offset_sec=.2)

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
            self.assertEqual(call.args[3:5], (.2, 60))
        self.assertEqual(self.target.read_bytes(), b"previous")

    @unittest.skipUnless(find_binary("ffmpeg") and find_binary("ffprobe"), "需要 FFmpeg 与 ffprobe")
    def test_encodes_full_frame_with_sound_and_synced_strip(self):
        ffmpeg = find_binary("ffmpeg")
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x180:r=60:d=1",
            "-f", "lavfi", "-i", "sine=frequency=660:duration=1", "-c:v", "libx264",
            "-c:a", "aac", str(self.preview),
        ], check=True, capture_output=True)
        cap = SimpleNamespace(ffmpeg=ffmpeg, selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap):
            path = self.export()
        self.assertEqual(path, self.target)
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
