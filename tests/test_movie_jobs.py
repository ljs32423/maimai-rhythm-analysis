"""桌面成片任务的排队、进度、取消及自动录制。测试不启动 MajdataViewX。"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mra import movie_job
from mra import export_movie as composer
from mra.difficulty import movie_cover_paths
from mra.movie_capture import _regulate_playback, _resample, live_frames
from mra.movie_settings import MovieSettings
from mra.web_jobs import JobManager


class MovieQueueTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.song = Path(temp.name).resolve() / "歌曲 #1"
        self.song.mkdir()
        self.output = self.song.parent / "视频 投稿 #2"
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
        self.assertNotIn("--output-dir", cmd)
        self.assertNotIn("--cover-start-seconds", cmd)
        self.assertNotIn("--charts-only", cmd)
        for flag in ("--width", "--height", "--fps", "--quality", "--strip-height", "--key-volume"):
            self.assertNotIn(flag, cmd)
        self.assertEqual(job.status, "completed")
        self.assertEqual(job.progress, 1)
        self.assertEqual(job.step, "合成画面")
        self.assertEqual(job.logs, ["已载入谱面"])
        self.assertEqual(job.to_dict()["moviePath"], str(target))
        self.assertIsNone(job.manifest)
        self.assertFalse(Path(popen.call_args.kwargs["env"]["TMPDIR"]).exists())

    def test_selected_directory_is_passed_to_worker_and_used_for_temporary_files(self):
        self.output.mkdir()
        target = self.output / "解析视频.mp4"
        target.write_bytes(b"movie")
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            popen.return_value.stdout = [json.dumps({"event": "completed", "moviePath": str(target)})]
            popen.return_value.wait.return_value = 0
            job = self.manager.submit(self.song, 5, movie=True, output_dir=self.output, strip_zoom=1.625,
                                      screen_name="External display", cover_start_seconds=0.)
            job.future.result(timeout=5)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--output-dir") + 1], str(self.output))
        self.assertEqual(cmd[cmd.index("--strip-zoom") + 1], "1.625")
        self.assertEqual(cmd[cmd.index("--screen-name") + 1], "External display")
        self.assertEqual(float(cmd[cmd.index("--cover-start-seconds") + 1]), 0.)
        work = Path(popen.call_args.kwargs["env"]["TMPDIR"])
        self.assertEqual(work.parent, self.output)
        self.assertEqual(job.to_dict()["moviePath"], str(target))
        self.assertEqual(list(self.output.iterdir()), [target])
        self.assertFalse((self.song / "outputs").exists())

    def test_worker_round_trip_preserves_custom_settings_and_zero_key_volume(self):
        target = self.song / "解析视频.mp4"
        target.write_bytes(b"movie")
        settings = MovieSettings(width=1920, height=1080, fps=30, quality="maximum",
                                 strip_height=120, key_volume=0)
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            popen.return_value.stdout = [json.dumps({"event": "completed", "moviePath": str(target)})]
            popen.return_value.wait.return_value = 0
            job = self.manager.submit(self.song, 5, movie=True, settings=settings, strip_zoom=1.5)
            job.future.result(timeout=5)
        self.assertEqual(job.status, "completed")
        self.assertEqual(job.settings, settings)
        cmd = popen.call_args.args[0]
        with patch.object(movie_job, "export_movie", return_value=target) as export, \
                patch.object(movie_job, "emit"):
            code = movie_job.main(cmd[cmd.index("mra.movie_job") + 1:])
        self.assertEqual(code, 0)
        self.assertEqual(export.call_args.kwargs["settings"], settings)
        self.assertEqual(export.call_args.kwargs["strip_zoom"], 1.5)

    def test_only_report_verified_covers_for_the_published_movie(self):
        self.output.mkdir()
        target = self.output / "解析视频 (2).mp4"
        target.write_bytes(b"movie")
        images = movie_cover_paths(target)
        for path in images.values():
            path.write_bytes(b"image")
        paths = {key: str(path) for key, path in images.items()}
        with patch("mra.web_jobs.subprocess.Popen") as popen:
            popen.return_value.wait.return_value = 0
            for missing in (False, True):
                if missing:
                    images["4x3"].unlink()
                popen.return_value.stdout = [
                    json.dumps({"event": "completed", "moviePath": str(target), "coverPaths": paths})]
                job = self.manager.submit(self.song, 5, movie=True, output_dir=self.output)
                job.future.result(timeout=5)
                data = job.to_dict()
                self.assertEqual(data["status"], "completed")
                self.assertEqual(data["coverPaths"], {"16x9": paths["16x9"]} if missing else paths)
                self.assertEqual(bool(data["coverWarning"]), missing)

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
            job = self.manager.submit(self.song, 5, movie=True, output_dir=self.output)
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
        self.assertEqual(job.to_dict()["coverPaths"], {})
        self.assertFalse(work.exists())
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertFalse((self.song / "outputs").exists())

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
        with self.assertRaises(ValueError):
            self.manager.submit(self.song, 5, output_dir=self.output)
        with self.assertRaises(ValueError):
            self.manager.submit(self.song, 5, cover_start_seconds=0.)
        with self.assertRaises(ValueError):
            self.manager.submit(self.song, 5, settings=MovieSettings(fps=30))
        with self.assertRaises(ValueError):
            self.manager.submit(self.song, 5, movie=True, settings={"fps": 30})
        with self.assertRaisesRegex(ValueError, "封面起点"):
            self.manager.submit(self.song, 5, movie=True, cover_start_seconds=float("nan"))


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

    def test_backend_always_uses_live_export_even_if_a_cache_exists(self):
        cached = self.song / "outputs/MASTER/.movie-cache/preview.mp4"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"old")
        movie = self.song / "成片.mp4"

        def direct(folder, difficulty, progress, output_dir, on_cover_warning):
            self.assertEqual((folder, difficulty), (self.song, 5))
            self.assertIsNone(output_dir)
            progress(.5, "正在录制解析界面")
            movie.write_bytes(b"mp4")
            return movie

        with patch.object(movie_job, "export_movie", side_effect=direct), \
             patch.object(movie_job, "emit") as emit, \
             patch("mra.render_preview.record_preview") as record:
            code = movie_job.main(["--song-dir", str(self.song), "--difficulty", "5"])
        self.assertEqual(code, 0)
        record.assert_not_called()
        self.assertEqual(cached.read_bytes(), b"old")
        emit.assert_any_call("progress", value=.5, step="正在录制解析界面")
        emit.assert_called_with("completed", moviePath=str(movie),
                                coverPaths={k: str(v) for k, v in movie_cover_paths(movie).items()})

    def test_backend_passes_selected_directory_to_exporter(self):
        output = self.song / "投稿 #2"
        movie = output / "成片.mp4"
        with patch.object(movie_job, "export_movie", return_value=movie) as export, \
             patch.object(movie_job, "emit") as emit:
            code = movie_job.main(["--song-dir", str(self.song), "--difficulty", "5",
                                   "--output-dir", str(output), "--strip-zoom", "1.625",
                                   "--screen-name", "External display", "--cover-start-seconds", "0.375"])
        self.assertEqual(code, 0)
        self.assertEqual(export.call_args.kwargs["output_dir"], output)
        self.assertEqual(export.call_args.kwargs["strip_zoom"], 1.625)
        self.assertEqual(export.call_args.kwargs["screen_name"], "External display")
        self.assertEqual(export.call_args.kwargs["cover_start_seconds"], .375)
        emit.assert_called_once_with("completed", moviePath=str(movie),
                                     coverPaths={k: str(v) for k, v in movie_cover_paths(movie).items()})

    def test_covers_only_keeps_a_zero_start(self):
        with patch.object(movie_job, "export_covers", return_value={}) as export, \
                patch.object(movie_job, "emit"):
            code = movie_job.main(["--song-dir", str(self.song), "--difficulty", "5",
                                   "--covers-only", "--cover-start-seconds", "0"])
        self.assertEqual(code, 0)
        export.assert_called_once_with(self.song, 5, None, cover_start_seconds=0.)

    def test_invalid_movie_options_are_rejected_before_recording(self):
        base = ["--song-dir", str(self.song), "--difficulty", "5"]
        for args in (["--width", "1920"], ["--fps", "0"], ["--quality", "unknown"],
                     ["--key-volume", "201"], ["--strip-height", "-1"], ["--covers-only", "--fps", "30"]):
            with self.subTest(args=args), patch.object(movie_job, "export_movie") as record, \
                    patch.object(movie_job, "export_covers") as covers, patch.object(movie_job, "emit") as emit:
                self.assertEqual(movie_job.main(base + args), 1)
                record.assert_not_called()
                covers.assert_not_called()
                self.assertEqual(emit.call_args.args[0], "error")
                self.assertEqual(emit.call_args.kwargs["error_type"], "ValueError")

    def test_warning_does_not_report_old_cover_as_a_new_one(self):
        movie = self.song / "成片.mp4"
        movie_cover_paths(movie)["16x9"].write_bytes(b"previous")

        def direct(*args, on_cover_warning, **kwargs):
            on_cover_warning("图片被占用")
            return movie

        with patch.object(movie_job, "export_movie", side_effect=direct), \
                patch.object(movie_job, "emit") as emit:
            code = movie_job.main(["--song-dir", str(self.song), "--difficulty", "5"])
        self.assertEqual(code, 0)
        emit.assert_called_once_with("completed", moviePath=str(movie), coverWarning="图片被占用")

    def test_nearest_source_frame_uses_audio_time_and_rejects_stalls(self):
        frames = iter([(0., 0), (.015, 1), (.024, 2), (.051, 3), (.067, 4)])
        self.assertEqual(list(_resample(frames, 5, 60)), [0, 1, 2, 3, 4])
        with self.assertRaisesRegex(RuntimeError, "缺少连续画面"):
            list(_resample(iter([(0., 1), (1., 2)]), 50, 60))

    def test_stalled_encoder_pauses_viewer_even_while_no_frames_are_consumed(self):
        viewer, pending, stop = Mock(), Mock(), threading.Event()
        playing, paused = threading.Event(), threading.Event()
        pending.qsize.return_value = 0
        viewer.resume.side_effect = playing.set
        viewer.pause.side_effect = paused.set
        thread = threading.Thread(target=_regulate_playback, args=(viewer, pending, stop))
        thread.start()
        try:
            self.assertTrue(playing.wait(2))
            playing.clear()
            pending.qsize.return_value = 12
            self.assertTrue(paused.wait(2))
            self.assertFalse(playing.is_set())
            pending.qsize.return_value = 2
            self.assertTrue(playing.wait(2))
        finally:
            stop.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        viewer.pause.assert_called_once()
        self.assertEqual(viewer.resume.call_count, 2)

    def test_early_stop_closes_only_the_muted_preview(self):
        with patch("mra.movie_capture.ViewerSession") as factory, \
             patch("mra.movie_capture._samples") as samples:
            viewer = factory.return_value
            viewer.start.return_value = 123
            samples.return_value = (item for item in [(0., "start"), (1., "end")])
            frames = live_frames(self.song, 5, 60, 60)
            self.assertEqual(next(frames), "start")
            frames.close()
            samples.assert_called_once_with(viewer, 123)
            self.assertEqual(viewer.play.call_args.args[:4], (self.song, 5, 0., 1.))
            self.assertEqual(viewer.play.call_args.args[-2:], (0., False))
            viewer.close.assert_called_once()
        self.assertFalse(list(self.song.rglob("*.mp4")))

    def test_input_errors_stop_before_recording(self):
        with patch.object(composer, "live_frames") as capture:
            with self.assertRaisesRegex(ValueError, "难度"):
                composer.export_movie(self.song, 6, Mock())
            (self.song / "track.mp3").unlink()
            with self.assertRaisesRegex(FileNotFoundError, "track.mp3"):
                composer.export_movie(self.song, 5, Mock())
            capture.assert_not_called()
