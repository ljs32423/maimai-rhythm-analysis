"""桌面成片任务的排队、进度、取消及自动录制。测试不启动 MajdataViewX。"""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np

from mra import movie_job
from mra.difficulty import find_preview_video, preview_video_path
from mra.web_jobs import JobManager


class MovieQueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.song = Path(temp.name).resolve() / "歌曲 #1"
        self.song.mkdir()
        self.manager = JobManager(Path.cwd())
        self.addCleanup(self.manager.shutdown)

    def test_movie_returns_only_the_verified_output_and_keeps_readable_logs(self):
        target = self.song / "节奏解析.mp4"
        target.write_bytes(b"movie")
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            process = popen.return_value
            process.stdout = [
                "已载入谱面\n",
                json.dumps({"event": "progress", "step": "合成画面", "value": .84}),
                json.dumps({"event": "completed", "moviePath": str(target)}),
            ]
            process.wait.return_value = 0
            job = self.manager.submit(self.song, 6, movie=True)
            job.future.result(timeout=5)
        cmd = popen.call_args.args[0]
        self.assertIn("mra.movie_job", cmd)
        self.assertEqual(cmd[cmd.index("--song-dir") + 1], str(self.song))
        self.assertEqual(cmd[cmd.index("--difficulty") + 1], "6")
        self.assertNotIn("--charts-only", cmd)
        self.assertEqual(job.status, "completed")
        self.assertEqual(job.progress, 1)
        self.assertEqual(job.step, "合成画面")
        self.assertEqual(job.logs, ["已载入谱面"])
        self.assertEqual(job.to_dict()["moviePath"], str(target))
        self.assertIsNone(job.manifest)
        self.assertFalse(Path(popen.call_args.kwargs["env"]["TMPDIR"]).exists())

    def test_missing_result_is_not_reported_as_completed(self):
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            popen.return_value.stdout = []
            popen.return_value.wait.return_value = 0
            job = self.manager.submit(self.song, 5, movie=True)
            job.future.result(timeout=5)
        self.assertEqual(job.status, "failed")
        self.assertIn("解析视频", job.error)
        self.assertIsNone(job.to_dict()["moviePath"])

    def test_cancel_kills_only_the_job_process_tree_and_discards_temporary_files(self):
        entered, stopped = threading.Event(), threading.Event()
        process = Mock()
        process.poll.return_value = None
        process.wait.return_value = 1

        def logs():
            yield json.dumps({"event": "progress", "value": .5, "step": "正在录制"})
            entered.set()
            stopped.wait(timeout=5)

        process.stdout = logs()
        with patch("mra.web_jobs.subprocess.Popen", return_value=process) as popen, \
             patch.object(self.manager, "_stop_process_tree", side_effect=lambda p: stopped.set()) as stop:
            job = self.manager.submit(self.song, 5, movie=True)
            self.assertTrue(entered.wait(timeout=5))
            work = Path(popen.call_args.kwargs["env"]["TMPDIR"])
            (work / "partial.mp4").write_bytes(b"partial")
            self.assertEqual(job.progress, .5)
            self.assertEqual(job.step, "正在录制")
            self.manager.cancel(job.id)
            job.future.result(timeout=5)
        stop.assert_called_once_with(process)
        self.assertEqual(job.status, "cancelled")
        self.assertIsNone(job.to_dict()["moviePath"])
        self.assertFalse(work.exists())

    def test_legacy_pipeline_is_unchanged(self):
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            popen.return_value.stdout = [json.dumps({"event": "completed", "manifest": "manifest.json"})]
            popen.return_value.wait.return_value = 0
            job = self.manager.submit(self.song, 5, charts_only=True)
            job.future.result(timeout=5)
        args = popen.call_args.args[0]
        self.assertIn("mra.desktop_backend", args)
        self.assertIn("--charts-only", args)
        self.assertEqual(job.to_dict()["manifest"], "manifest.json")
        self.assertNotIn("moviePath", job.to_dict())
        with self.assertRaises(ValueError):
            self.manager.submit(self.song, 5, charts_only=True, movie=True)


class MovieSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.song = Path(temp.name).resolve()
        (self.song / "maidata.txt").write_text(
            "&title=短曲\n&first=0.25\n&wholebpm=120\n&lv_5=11\n&inote_5=(120){4}1,2,3,4,E\n",
            encoding="utf-8",
        )
        (self.song / "track.mp3").write_bytes(b"original")
        (self.song / "bg.png").write_bytes(b"cover")
        self.existing = preview_video_path(self.song, 5)
        self.existing.parent.mkdir(parents=True)
        self.existing.write_bytes(b"external")
        self.progress = Mock()
        self.record = self.enterContext(patch.object(movie_job.recorder, "record_preview"))
        self.record.side_effect = self.fake_recording
        self.enterContext(patch.object(movie_job.recorder, "require_majdata_view", return_value=self.song))
        self.enterContext(patch.multiple(movie_job.recorder, RECORD_WIDTH=1280,
                                         RECORD_HEIGHT=720, RECORD_FPS=30))
        self.probe = self.enterContext(patch.object(movie_job.composer, "probe_video",
                                                    return_value=self.info()))
        self.audio = self.enterContext(patch.object(movie_job, "extract_audio_mono"))
        self.samples = np.random.default_rng(10).standard_normal(4000).astype(np.float32)
        self.audio.side_effect = self.decode_audio

    @staticmethod
    def info(fps="60000/1001", height=1080, duration=5):
        return {"streams": [{"codec_type": "video", "width": 1080, "height": height,
                             "avg_frame_rate": fps}, {"codec_type": "audio"}],
                "format": {"duration": str(duration)}}

    def decode_audio(self, path, sr):
        samples = self.samples if path.name == "track.mp3" else np.pad(self.samples, (1000, 0))
        return samples, 1000

    def fake_recording(self, home, folder, difficulty, *, keep_original, on_frame):
        self.assertTrue(keep_original)
        on_frame(60)
        self.assertIn("已录制 1 秒", self.progress.call_args.args[1])
        self.assertNotEqual(folder, self.song)
        self.assertEqual((folder / "track.mp3").read_bytes(), b"original")
        self.assertEqual((folder / "bg.png").read_bytes(), b"cover")
        self.assertEqual(movie_job.recorder.RECORD_FPS, 60)
        self.assertEqual(movie_job.recorder.RECORD_HEIGHT, 1080)
        target = preview_video_path(folder, difficulty)
        target.parent.mkdir(parents=True)
        target.write_bytes(b"fresh")
        return target

    def prepare(self, force=False):
        return movie_job.prepare_preview(self.song, 5, force, self.progress)

    def test_matching_external_preview_needs_no_recording_and_includes_first_offset(self):
        self.assertEqual(self.prepare(), (self.existing, 1.25))
        self.record.assert_not_called()

    def test_backend_sends_preview_and_offset_to_composer_and_publishes_path(self):
        movie = self.song / "成片.mp4"

        def compose(folder, difficulty, progress, *, preview_path, offset_sec):
            self.assertEqual(folder, self.song)
            self.assertEqual(difficulty, 5)
            self.assertEqual(preview_path, self.existing)
            self.assertEqual(offset_sec, 1.25)
            progress(.5, "绘制画面")
            movie.write_bytes(b"mp4")
            return movie

        with patch.object(movie_job.composer, "export_movie", side_effect=compose), \
             patch.object(movie_job, "emit") as emit, patch.dict(os.environ), \
             patch.object(movie_job, "require_binary", return_value="ffmpeg"):
            code = movie_job.main(["--song-dir", str(self.song), "--difficulty", "5"])
        self.assertEqual(code, 0)
        emit.assert_any_call("progress", value=.745, step="绘制画面")
        emit.assert_called_with("completed", moviePath=str(movie))

    def test_old_low_rate_short_or_silent_previews_are_rerecorded_without_overwriting(self):
        for info in (self.info(fps="30/1"), self.info(height=720), self.info(duration=2),
                     {"streams": [{"codec_type": "video"}]}):
            with self.subTest(info=info):
                self.probe.side_effect = [info, self.info()]
                path, offset = self.prepare()
                self.assertEqual(offset, 1.25)
                self.assertEqual(path.read_bytes(), b"fresh")
                self.assertEqual(self.existing.read_bytes(), b"external")
                self.assertEqual(find_preview_video(str(self.song), 5),
                                 self.existing.relative_to(self.song).as_posix())
                path.unlink()
        self.assertEqual(self.record.call_count, 4)

    def test_missing_preview_creates_only_private_cache_and_reuses_it_until_inputs_change(self):
        self.existing.unlink()
        path, offset = self.prepare()
        self.assertIsNone(find_preview_video(str(self.song), 5))
        self.assertEqual(self.prepare(), (path, offset))
        self.assertEqual(self.record.call_count, 1)
        score = self.song / "maidata.txt"
        score.write_text(score.read_text(encoding="utf-8").replace("1,2", "5,6"), encoding="utf-8")
        self.prepare()
        self.assertEqual(self.record.call_count, 2)

    def test_failed_forced_recording_preserves_both_external_video_and_last_good_cache(self):
        os.utime(self.existing, (1, 1))
        path, _ = self.prepare()
        self.record.side_effect = RuntimeError("录制中断")
        with self.assertRaisesRegex(RuntimeError, "录制中断"):
            self.prepare(force=True)
        self.assertEqual(path.read_bytes(), b"fresh")
        self.assertEqual(self.existing.read_bytes(), b"external")

    def test_mismatched_audio_is_never_published(self):
        self.audio.side_effect = lambda *a, **kw: (np.zeros(4000), 1000)
        with self.assertRaisesRegex(ValueError, "原曲无法匹配"):
            self.prepare()
        self.assertEqual(self.record.call_count, 1)
        self.assertEqual(self.existing.read_bytes(), b"external")
        self.assertEqual(list(self.song.rglob("*.mp4")), [self.existing])

    def test_input_errors_stop_before_recording(self):
        with self.assertRaisesRegex(ValueError, "难度"):
            movie_job.prepare_preview(self.song, 6, False, self.progress)
        (self.song / "track.mp3").unlink()
        with self.assertRaisesRegex(FileNotFoundError, "track.mp3"):
            self.prepare()
        self.record.assert_not_called()
