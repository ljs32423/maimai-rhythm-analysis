"""成片编码测试使用本地合成的短片，无需连接 MajdataViewX。"""
from __future__ import annotations

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle

from mra import export_movie as movie
from mra.analysis_layout import analysis_layout
from mra.desktop.preferences import profile_path
from mra.desktop.recording import recording_screen, recording_window
from mra.desktop.strip import _StripLayout
from mra.desktop.workspace import load_chart
from mra.difficulty import movie_cover_paths
from mra.export_player import player_scene
from mra.ffmpeg_capabilities import find_binary
from mra.movie_audio import prepare_audio
from mra.movie_panel import _title_lines
from mra.movie_settings import MovieSettings
from mra.simai_parser import parse_maidata
from mra.strip_sizing import export_height


class ExportMovieTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])
        QQuickStyle.setStyle("Basic")

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "中文 #1"
        self.root.mkdir()
        (self.root / "maidata.txt").write_text(
            "&title=Test:Song / 01?\n&artist=音频\n&wholebpm=120\n&first=0.2\n"
            "&lv_6=13+\n&inote_6=(120){8}1,2,3,E\n", encoding="utf-8")
        with wave.open(str(self.root / "track.mp3"), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", ""))
            audio.writeframes(bytes(16000))
        self.enterContext(patch.object(movie, "require_viewer", return_value=self.root))
        self.render_disc = self.enterContext(patch.object(movie, "render_disc", return_value=self.root / "temp.mp4"))
        self.audio = self.enterContext(patch.object(movie, "prepare_audio", return_value=1.))
        self.target = movie.movie_path(self.root, 6, "Test:Song / 01?")
        self.notify = Mock()

    def test_recorder_writes_whole_window_unmodified_in_audio_time(self):
        import io

        source = [object(), object()]
        first, second = (QImage(13, 11, QImage.Format_RGB32) for _ in range(2))
        first.fill(0xFFFF0000)
        second.fill(0xFF0000FF)
        recorder = Mock()
        recorder.frame.side_effect = [first, second]
        out = io.BytesIO()
        movie._write_frames(out, source, recorder, 2, self.notify)
        self.assertEqual(out.getvalue(), bytes(first.constBits()) + bytes(second.constBits()))
        self.assertEqual([c.args for c in recorder.frame.call_args_list],
                         [(source[0], 0), (source[1], 1000 / 60)])
        cmd = movie._command("ffmpeg", "libx264", "mix.wav", "out.mp4", 1., (2880, 1620))
        self.assertEqual(cmd[cmd.index("-video_size") + 1], "2880x1620")
        self.assertNotIn("-filter_complex", cmd)
        self.assertEqual(cmd[cmd.index("-vf") + 1], "scale=out_color_matrix=bt709")

    def test_capture_uses_selected_frame_rate_and_quality_for_each_encoder(self):
        settings = MovieSettings(fps=120, quality="maximum")
        for codec, quality_flag in (("h264_nvenc", "-cq:v"), ("libx264", "-crf")):
            cmd = movie._command("ffmpeg", codec, "mix.wav", "out.mp4", 1., (2880, 1620), settings)
            self.assertEqual(cmd[cmd.index("-framerate") + 1], "120")
            self.assertEqual(cmd[cmd.index("-g") + 1], "240")
            self.assertEqual(cmd[cmd.index(quality_flag) + 1], "15")
        recorder, source = Mock(), iter(())
        with patch("mra.desktop.window_capture.available", return_value=True), \
                patch("mra.desktop.window_capture.WindowCapture") as capture, \
                patch.object(movie.subprocess, "Popen") as popen:
            proc = popen.return_value
            proc.wait.return_value = 0
            movie._encode(cmd, source, recorder, 120, self.notify, settings.fps)
            capture.assert_called_once_with(recorder, 120, 120, self.notify)
            capture.return_value.record.assert_called_once_with(source, proc.stdin.__enter__.return_value)

    def test_f11_height_uses_logical_screen_and_respects_small_window_limit(self):
        self.assertEqual(export_height(810, 120 / 131), 134)
        self.assertEqual(export_height(810, 120 / 131) * 2, 268)
        self.assertEqual(export_height(720, 2), 200)

    def test_grab_keeps_the_player_controls_and_does_not_change_practice_preferences(self):
        with self.assertRaisesRegex(RuntimeError, "显示器"):
            recording_screen("absent-display-for-test")
        profile = profile_path(self.root.parent)
        profile.parent.mkdir(parents=True, exist_ok=True)
        contents = '{"playback":{"rate":0.75,"speed":8.5,"zoom":1.5},"played":["previous"]}'
        profile.write_text(contents, encoding="utf-8")
        # 只有同时存在两个难度时，播放器才显示切换难度的箭头。
        with (self.root / "maidata.txt").open("a", encoding="utf-8") as f:
            f.write("&lv_5=13\n&inote_5=(120){4}3,2,1,E\n")
        chart = load_chart(self.root.parent, self.root.name, 6)
        with recording_window(self.root.parent, chart, 120 / 131, recording_screen()) as r:
            self.assertTrue(r.player.property("immersive"))
            self.assertEqual(r.player.property("rate"), 1.)
            self.assertEqual(r.player.property("speed"), 8.5)
            self.assertEqual(r.player.property("shift"), 0)
            self.assertTrue(r.player.property("playing"))
            for name in ("play", "rewind", "bookmark", "seek", "difficultyArrow"):
                item = r.window.findChild(QQuickItem, name)
                self.assertTrue(item and item.isVisible() and item.opacity() == 1, name)
            self.assertEqual(r.strip.height(), export_height(r.window.height(), 120 / 131))
            image = r.frame(np.full((256, 256, 4), 255, np.uint8), 500.)
            self.assertEqual(r.strip.positionMs, 300.)
            self.assertEqual(image.size().toTuple(), r.size)
            with self.assertRaisesRegex(ValueError, "BGRA"):
                r.frame(np.zeros((32, 32, 3), np.uint8), 500.)
        self.assertEqual(profile.read_text(encoding="utf-8"), contents)

    def test_cover_and_preview_share_strip_speed_and_balanced_margins(self):
        path = self.root / "maidata.txt"
        path.write_text(path.read_text(encoding="utf-8").replace("{8}1,2,3", "{16}1,(360)2,3"),
                        encoding="utf-8")
        song = parse_maidata(str(path))
        manifest, scene = player_scene(self.root, song, 6, live=True)
        for zoom, height in ((.5, 81), (1, 162), (1.25, 203), (2, 324)):
            with self.subTest(zoom=zoom):
                self.assertEqual(export_height(movie.COVER_HEIGHT, zoom), height)
                layout = analysis_layout(movie.COVER_WIDTH, movie.COVER_HEIGHT, height)
                self.assertLessEqual(abs(movie.COVER_WIDTH - layout.card_x - layout.card_width - layout.left), 2)
                self.assertLess(layout.left + layout.side, layout.card_x)
                self.assertEqual(layout.side + height, movie.COVER_HEIGHT)
                strip = movie.MovieStrip(manifest, scene, movie.COVER_WIDTH, height)
                preview = _StripLayout(strip._scene, movie.COVER_WIDTH, height)
                self.assertEqual(strip._layout.zoom, preview.zoom)
                self.assertEqual(preview.zoom, 1.)
                self.assertEqual(strip._layout.radius, preview.radius)
                speed = strip._layout.scale_x * strip._scene.spacing * 360 / 60
                self.assertAlmostEqual(speed, height * 1.8 * 360 / 60)
                self.assertEqual(len(strip.frame(.5)), movie.COVER_WIDTH * height * 4)
        for zoom in (0, 2.1, float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "轨道高度"):
                movie.export_movie(self.root, 6, self.notify, strip_zoom=zoom)

    def test_cover_long_title(self):
        title = "长曲名 🎵 PRAVARGYAZOOQA " * 8
        lines, _ = _title_lines(title, 418)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))

    def test_movie_name(self):
        self.assertEqual(self.target.relative_to(self.root).as_posix(),
                         "outputs/ReMASTER/movie/【maimai节奏解析】Test Song 01 [SD] ReMASTER.mp4")

    def test_standard_chart_tag_is_not_duplicated(self):
        for title in ("39 [标准]", "39 [SD]"):
            target = movie.movie_path(self.root / f"{title} [2]", 5, title, kind="标准")
            self.assertEqual(target.name, "【maimai节奏解析】39 [SD] [2] MASTER.mp4")

    def test_chart_types_and_same_type_versions_have_distinct_names(self):
        names = {movie.movie_path(self.root / key, 5, "39").name
                 for key in ("39", "39 [DX]", "39 [DX] [2]", "39 [改版]")}
        self.assertEqual(len(names), 4)
        self.assertIn("【maimai节奏解析】39 [DX] MASTER.mp4", names)
        self.assertIn("【maimai节奏解析】39 [SD] MASTER.mp4", names)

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

    def test_manual_cover_excerpt_matches_standalone_export_for_both_sizes(self):
        automatic = movie.export_covers(self.root, 6, self.root.parent / "自动")
        manual = movie.export_covers(self.root, 6, self.root.parent / "手选", cover_start_seconds=.25)
        cap = SimpleNamespace(ffmpeg="ffmpeg", selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "_verify"), \
                patch.object(movie, "_encode", side_effect=lambda cmd, *a: Path(cmd[-1]).write_bytes(b"movie")):
            path = movie.export_movie(self.root, 6, self.notify, cover_start_seconds=.25)
        for ratio, image in movie_cover_paths(path).items():
            self.assertEqual(image.read_bytes(), manual[ratio].read_bytes(), ratio)
            self.assertNotEqual(image.read_bytes(), automatic[ratio].read_bytes(), ratio)

    def test_nonfinite_cover_start_fails_before_recording_or_publishing(self):
        for seconds in (float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "封面起点"):
                movie.export_movie(self.root, 6, self.notify, cover_start_seconds=seconds)
            with self.assertRaisesRegex(ValueError, "封面起点"):
                movie.export_covers(self.root, 6, cover_start_seconds=seconds)
        self.audio.assert_not_called()
        self.assertFalse((self.root / "outputs").exists())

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

        def verify(temp_path, frames, size, fps):
            self.assertEqual(fps, 60)
            self.assertEqual(size, self.app.primaryScreen().size().toTuple())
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
        self.render_disc.assert_called_once()
        self.assertIsNot(encode.call_args_list[0].args[1], encode.call_args_list[1].args[1])
        for call, codec in zip(encode.call_args_list, ("h264_nvenc", "libx264")):
            self.assertIn(codec, call.args[0])
            self.assertEqual(call.args[3], 60)
            self.assertIn("pipe:0", call.args[0])
            self.assertEqual(sum(arg.endswith(".mp4") for arg in call.args[0]), 1)
        self.assertEqual(self.target.read_bytes(), b"previous")
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    @unittest.skipUnless(find_binary("ffmpeg") and find_binary("ffprobe"), "需要 FFmpeg 与 ffprobe")
    def test_uncommon_frame_rate_keeps_flashes_and_audio_clicks_aligned(self):
        from scipy.io import wavfile

        ffmpeg = find_binary("ffmpeg")
        fps, rate = 119, 48000
        count = 5 * fps + 3
        flashes = [fps // 2, 3 * fps + 1, 4 * fps + 3]
        images = np.zeros((count, 16, 16, 4), np.uint8)
        images[flashes] = 255
        samples = np.zeros((round(count * rate / fps), 2), np.int16)
        for i in flashes:
            samples[round(i * rate / fps)] = 16000
        audio, output = self.root / "mix.wav", self.root / "out.mp4"
        wavfile.write(audio, rate, samples)
        command = movie._command(ffmpeg, "libx264", audio, output, count / fps, (16, 16), MovieSettings(fps=fps))
        subprocess.run(command, input=images.tobytes(), check=True)
        movie._verify(output, count, (16, 16), fps)
        read = [ffmpeg, "-v", "error", "-i", str(output)]
        video = subprocess.check_output([*read, "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])
        pcm = subprocess.check_output([*read, "-f", "f32le", "pipe:1"])
        frames = np.frombuffer(video, np.uint8).reshape(-1, 16, 16)
        clicks = np.abs(np.frombuffer(pcm, "<f4").reshape(-1, 2)[:, 0])
        np.testing.assert_array_equal(np.flatnonzero(frames[:, 1, 1] > 150), flashes)
        for i in flashes:
            at = round(i * rate / fps)
            peak = np.argmax(clicks[at - 2048:at + 2048]) - 2048
            self.assertLessEqual(abs(peak), 1)

        # 两轨时长相等，但音轨晚 40 ms 时仍应拒绝发布。
        metadata = movie.probe_video(output)
        next(s for s in metadata["streams"] if s["codec_type"] == "audio")["start_time"] = "0.040"
        with patch.object(movie, "probe_video", return_value=metadata), \
                self.assertRaisesRegex(movie._EncodingError, "起始时间"):
            movie._verify(output, count, (16, 16), fps)

    @unittest.skipUnless(find_binary("ffmpeg") and find_binary("ffprobe"), "需要 FFmpeg 与 ffprobe")
    def test_custom_export_fits_full_window_and_uses_selected_timing_strip_and_audio(self):
        from mra.desktop.recording import PlayerRecorder

        settings = MovieSettings(width=640, height=360, fps=30, quality="balanced", strip_height=120,
                                 key_volume=0)
        self.audio.side_effect = prepare_audio  # 测试目录没有键音素材，静音时只应读取原曲。
        times = []
        original = PlayerRecorder.frame

        def frame(recorder, pixels, ms):
            self.assertEqual(recorder.strip.height(), 120)
            times.append(ms)
            return original(recorder, pixels, ms)

        def frames(folder, difficulty, count, fps):
            self.assertEqual((folder, difficulty, count, fps), (self.root, 6, 30, 30))
            picture = np.full((128, 128, 4), [0, 0, 255, 255], np.uint8)
            for _ in range(count):
                yield picture

        cap = SimpleNamespace(ffmpeg=find_binary("ffmpeg"), selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch("mra.desktop.window_capture.available", return_value=False), \
                patch.object(PlayerRecorder, "frame", frame):
            path = movie.export_movie(self.root, 6, self.notify, strip_zoom=1.5,
                                      frame_source=frames, settings=settings)
        self.assertEqual(times, [i * 1000 / 30 for i in range(30)])
        self.render_disc.assert_not_called()
        self.assertEqual(self.audio.call_args.kwargs["key_volume"], 0)
        movie._verify(path, 30, (640, 360), 30)
        with self.assertRaises(movie._EncodingError):
            movie._verify(path, 30, (640, 360), 60)
        # 正方形的离屏窗口居中，黑边补齐左右，控件和节奏条完整保留。
        raw = subprocess.check_output([cap.ffmpeg, "-v", "error", "-i", str(path), "-frames:v", "1",
                                       "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"])
        image = np.frombuffer(raw, np.uint8).reshape(360, 640, 3)
        if self.app.primaryScreen().size().width() == self.app.primaryScreen().size().height():
            self.assertLess(image[:, :130].max(), 12)
            self.assertLess(image[:, -130:].max(), 12)
        self.assertGreater(image[:, 140:500].max(), 160)
        for ratio, size in (("16x9", (1920, 1080)), ("4x3", (1440, 1080))):
            self.assertEqual(QImage(str(movie_cover_paths(path)[ratio])).size().toTuple(), size)

    @unittest.skipUnless(find_binary("ffmpeg") and find_binary("ffprobe"), "需要 FFmpeg 与 ffprobe")
    def test_encodes_full_frame_with_sound_and_synced_strip(self):
        ffmpeg = find_binary("ffmpeg")

        def audio(track, notes, first, sfx, output, *, key_volume):
            self.assertEqual(key_volume, 100)
            self.assertEqual((track, len(notes), first, sfx),
                             (self.root / "track.mp3", 3, .2, self.root / "SFX"))
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=660:duration=1", str(output)], check=True)
            return 1.

        def frames(path, count, fps):
            side = 256
            self.assertEqual((path, count, fps), (self.render_disc.return_value, 60, 60))
            picture = np.full((side, side, 4), [0, 0, 255, 255], np.uint8)
            for _ in range(count):
                yield picture

        self.audio.side_effect = audio
        cap = SimpleNamespace(ffmpeg=ffmpeg, selected="libx264")
        with patch.object(movie, "detect_capabilities", return_value=cap), \
                patch.object(movie, "disc_frames", side_effect=frames):
            path = self.export()
        self.assertEqual(self.render_disc.call_args.args, (self.root, 6, 60, 60))
        self.assertEqual(self.render_disc.call_args.kwargs["tap_speed"], 7.5)
        self.assertFalse(self.render_disc.call_args.kwargs["work"].exists())
        values = [call.args[0] for call in self.notify.call_args_list]
        self.assertEqual(values, sorted(values))
        self.assertEqual(path, self.target)
        self.assertEqual(list(self.root.rglob("*.mp4")), [path])
        self.assertCountEqual(path.parent.iterdir(), [path, *movie_cover_paths(path).values()])
        self.assertFalse(self.audio.call_args.args[-1].exists())
        width, height = self.app.primaryScreen().size().toTuple()
        movie._verify(path, 60, (width, height))
        self.assertEqual(self.notify.call_args.args[0], 1)

        def pixels(region):
            return subprocess.check_output([
                ffmpeg, "-v", "error", "-i", str(path), "-vf", f"crop={region}",
                "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
            ])

        # 音频起点前节奏条静止，进入谱面后每帧都有位移。
        track_height = export_height(height, 1.)
        layout = analysis_layout(width, height, track_height)
        strip = pixels(f"{width}:100:0:{height-track_height}")
        length = width * 100 * 3
        self.assertEqual(len(strip), 60 * length)
        a, b, c = [strip[i*length:(i+1)*length] for i in (0, 8, 22)]
        self.assertGreater(sum(abs(x-y) for x, y in zip(a, c)),
                           5 * sum(abs(x-y) for x, y in zip(a, b)))
        # 直接在编码后的成片搜索每一帧的水平位移，避开固定的 BPM 和判定圈。
        images = np.frombuffer(strip, np.uint8).reshape(60, 100, width, 3)
        expected = track_height * 1.8 * 120 / (60 * 60)
        margin = round(2 * expected) + 4
        for i in range(12, 30):
            prev = images[i, :, width // 4:]
            curr = images[i + 1, :, width // 4:-margin]
            scores = cv2.matchTemplate(prev, curr, cv2.TM_CCOEFF_NORMED)
            self.assertAlmostEqual(int(scores.argmax()), expected, delta=1.1)
        middle = layout.side // 2
        center = pixels(f"8:8:{layout.left + middle}:{middle}")
        self.assertLess(max(pixels(f"12:12:{layout.left}:0")), 12)
        self.assertLess(max(pixels(f"12:12:{layout.left + layout.side - 14}:0")), 12)
        self.assertGreater(min(center[0::3]), 210)
        self.assertLess(max(center[1::3]), 40)
        self.assertGreater(max(pixels(f"300:360:{layout.card_x}:120")), 160)
