"""批量队列只模拟录制进程。使用临时曲库核对选择、进度、重复文件和终态。"""
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication

from mra.desktop.workspace import Workspace
from mra.difficulty import movie_path
from mra.movie_settings import MovieSettings
from mra.web_jobs import AnalysisJob


class BatchExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(["test", "-platform", "offscreen"])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root / "导出 #1 %20"
        self.out.mkdir()
        self.url = QUrl.fromLocalFile(str(self.out))
        self.enterContext(patch("mra.desktop.live.Thumbnail"))
        self.ws = Workspace(self.root)
        self.addCleanup(self.ws.close)
        self.q = self.ws.batch
        self.lib = self.ws.library
        self.jobs = []
        self.launch = self.enterContext(patch.object(self.ws._jobs, "submit", side_effect=self.submit))
        self.cancel = self.enterContext(patch.object(self.ws._jobs, "cancel"))
        self.handoff = Future()
        self.handoff.set_result(None)
        self.release = self.enterContext(patch.object(self.ws.live, "before_recording", return_value=self.handoff))
        songs = []
        for key, kind in [("同名曲", "标准"), ("同名曲 [DX]", "DX"), ("同名曲 [DX] [2]", "DX")]:
            (self.root / key).mkdir()
            (self.root / key / "maidata.txt").write_text("&title=同名曲", encoding="utf-8")
            songs.append({"id": key, "title": "同名曲", "chart_type": kind,
                          "difficulties": [{"id": 4, "level": "12.5"}, {"id": 5, "level": "14.5"}]})
        self.lib.replace(songs)
        self.q.selectMode(True)

    def submit(self, folder, difficulty, **options):
        job = AnalysisJob(str(len(self.jobs)), folder, difficulty, False, status="running", **options)
        self.jobs.append(job)
        return job

    def start(self, skip=True):
        self.assertTrue(self.q.start(self.url, skip))
        self.assertTrue(self.ws.exporting)
        self.q._checking.result(timeout=3)
        self.q._poll()

    def complete(self, state="completed"):
        job = self.jobs[-1]
        job.status = state
        if state == "completed":
            job.movie_path = str(self.out / job.output_name)
        if state == "failed":
            job.error = "录制失败"
        self.q._poll()

    def test_add_current_search_across_tabs_and_remove_individual_charts(self):
        self.lib.search("DX 12.5")
        self.q.addResults()
        self.q.addResults()
        self.assertEqual(self.q.count, 2)
        self.assertEqual(self.q.picked("同名曲 [DX]"), [4])
        self.q.toggle("同名曲 [DX]", 5)
        self.q.toggle("同名曲 [DX]", 6)
        self.assertEqual(self.q.picked("同名曲 [DX]"), [4, 5])
        self.lib.search("标准")
        self.q.toggle("同名曲", 0)
        self.assertEqual(self.q.picked("同名曲"), [5])
        self.assertEqual((self.q.count, self.q.songCount), (4, 3))
        self.q.remove(0)
        self.assertEqual(self.q.picked("同名曲 [DX]"), [5])
        self.q.toggle("同名曲", 0)
        self.assertEqual(self.q.songCount, 2)
        self.q.clear()
        self.assertEqual((self.q.rowCount(), self.q.songCount), (0, 0))
        self.assertFalse(self.q.start(self.url, True))

    def test_skip_then_fail_then_complete_and_retry_only_failed(self):
        self.q.addResults()
        existing = movie_path(self.root / "同名曲", 5, "同名曲", self.out)
        existing.write_bytes(b"old")
        self.start()
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.jobs[0].song_dir.name, "同名曲 [DX]")
        self.jobs[0].progress = .5
        self.q._job_started -= 10
        self.q._poll()
        self.assertEqual(self.q.state["progress"], .5)
        self.assertAlmostEqual(self.q.state["eta"], 30, delta=1)
        self.assertEqual(self.q.state["skipped"], 1)
        self.q.clear()
        self.assertEqual(self.q.count, 3)
        self.assertFalse(self.q.start(self.url, True))
        self.complete("failed")
        self.assertEqual(len(self.jobs), 2)
        self.assertEqual(self.jobs[1].song_dir.name, "同名曲 [DX] [2]")
        self.assertIn("[DX] [2]", self.jobs[1].output_name)
        self.assertTrue(self.jobs[1].keep_both)
        self.assertEqual(self.q.data(self.q.index(1), 260), "录制失败")
        self.complete()
        self.release.assert_called_once()
        self.assertFalse(self.ws.exporting)
        self.assertEqual(self.q.mode, "finished")
        self.assertEqual(self.q.state["failed"], 1)
        self.assertEqual(self.q.nextFailure(-1), 1)
        self.q.retry("failed")
        self.q._checking.result(timeout=3)
        self.q._poll()
        self.assertEqual(self.jobs[-1].song_dir, self.jobs[0].song_dir)
        self.complete()
        self.assertEqual(self.q.state["progress"], 1.)
        self.assertEqual(self.q.state["failed"], 0)
        self.assertEqual(self.q.state["completed"], 2)
        self.assertEqual(self.q.nextFailure(1), -1)
        self.assertEqual(existing.read_bytes(), b"old")
        self.assertEqual(self.ws.exportFolder(), self.url)

    def test_settings_stay_fixed_until_the_next_queue(self):
        first = MovieSettings(1920, 1080, 30, "balanced", 120, 45)
        self.ws.preferences.save_movie_settings(first)
        self.q.addResults()
        self.start()
        self.ws.preferences.save_movie_settings(MovieSettings(key_volume=0))
        self.complete()
        self.complete()
        self.complete()
        self.assertEqual([job.settings for job in self.jobs], [first] * 3)
        self.q.selectMode(True)
        self.q.addResults()
        self.start()
        self.assertEqual(self.jobs[-1].settings, MovieSettings(key_volume=0))

    def test_same_filename_is_disambiguated_and_keep_both_never_overwrites(self):
        self.lib.all_rows[1]["chart_type"] = "标准"
        self.q.addResults()
        movie_path(self.root / "同名曲", 5, "同名曲", self.out).write_bytes(b"old")
        self.start(skip=False)
        self.assertTrue(self.jobs[0].keep_both)
        self.complete()
        self.assertTrue(self.jobs[1].output_name.endswith(" (2).mp4"))
        self.assertTrue(self.jobs[1].keep_both)

    def test_each_cover_start_is_captured_when_batch_starts(self):
        self.q.toggle("同名曲", 4)
        self.q.toggle("同名曲", 5)
        self.q.toggle("同名曲 [DX]", 5)
        self.ws.preferences.set_cover_start("同名曲", 4, 0.)
        self.ws.preferences.set_cover_start("同名曲", 5, 42.125)
        self.start()
        self.ws.preferences.set_cover_start("同名曲", 5, 99.)
        self.complete()
        self.complete()
        self.complete()
        self.assertEqual([job.cover_start_seconds for job in self.jobs], [0., 42.125, None])

    def test_failed_cover_warns_without_repeating_a_successful_recording(self):
        self.q.addResults()
        self.start()
        self.jobs[-1].cover_warning = "封面被占用"
        self.complete()
        self.assertIn("封面被占用", self.q.data(self.q.index(0), 260))
        self.complete("failed")
        self.complete()
        self.assertEqual(self.q.state["completed"], 2)
        self.assertEqual(self.q.state["coverWarnings"], 1)
        self.q.retry("failed")
        self.q._checking.result(timeout=3)
        self.q._poll()
        self.complete()
        self.assertEqual(self.q.state["completed"], 3)
        self.assertEqual(self.q.state["coverWarnings"], 1)
        self.assertEqual(len(self.jobs), 4)

    def test_stop_does_not_start_next_and_resume_preserves_success(self):
        self.q.addResults()
        self.start()
        self.complete()
        self.q.cancel()
        self.assertTrue(self.q.state["stopping"])
        self.complete("cancelled")
        self.assertEqual(len(self.jobs), 2)
        self.assertEqual(self.q.state["cancelled"], 2)
        self.assertEqual(self.q.state["completed"], 1)
        self.q.retry("cancelled")
        self.q._checking.result(timeout=3)
        self.q._poll()
        self.assertEqual(self.jobs[-1].song_dir.name, "同名曲 [DX]")
        self.complete()
        self.complete()
        self.assertEqual(self.q.state["completed"], 3)
        self.assertEqual(self.q.state["cancelled"], 0)
        self.assertEqual(self.launch.call_count, 4)

    def test_all_skipped_or_cancel_before_handoff_does_not_record(self):
        self.q.toggle("同名曲", 0)
        movie_path(self.root / "同名曲", 5, "同名曲", self.out).write_bytes(b"video")
        self.start()
        self.release.assert_not_called()
        self.assertEqual(self.q.state["skipped"], 1)
        self.q.selectMode(True)
        self.q.addResults()
        self.release.return_value = Future()
        self.start()
        self.q.cancel()
        self.assertEqual(self.q.state["cancelled"], 2)
        self.assertFalse(self.q.running)
        self.launch.assert_not_called()

    def test_missing_source_or_invalid_target_is_isolated(self):
        self.q.addResults()
        (self.root / "同名曲" / "maidata.txt").unlink()
        movie_path(self.root / "同名曲 [DX]", 5, "同名曲", self.out).mkdir()
        self.start()
        self.q._poll()
        self.assertEqual(self.q.state["failed"], 2)
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.jobs[0].song_dir.name, "同名曲 [DX] [2]")
        self.complete()
        self.assertEqual(self.q.state["completed"], 1)
