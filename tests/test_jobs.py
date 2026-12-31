"""验证后台任务的进度、取消竞争、重复关闭与任务退出行为。"""

import threading
import unittest
from pathlib import Path
from unittest import mock

from mra.jobs import AnalysisJob, JobManager


class JobManagerShutdownTests(unittest.TestCase):
    """通过模拟进程和显式线程同步，重现正常运行中不易稳定触发的关闭边界。"""

    def test_completed_step_duration_is_exposed_in_job_payload(self):
        """completed 步骤的 duration_sec 应记录进 timings，并在 to_dict 载荷中可见。"""
        manager = JobManager(Path.cwd())
        job = AnalysisJob("timed", Path.cwd(), 5, False)

        manager._apply_event(job, {
            "event": "step",
            "name": "rhythm",
            "status": "completed",
            "duration_sec": 1.234567,
        })

        self.assertEqual(job.timings, {"rhythm": 1.234567})
        self.assertEqual(job.to_dict()["timings"], {"rhythm": 1.234567})
        manager.shutdown()

    def test_shutdown_cancels_pending_work_and_stops_active_process(self):
        """shutdown 取消排队任务、终止运行中的进程树，且幂等：重复调用只关一次执行器。"""
        # 同时覆盖尚可取消的排队 Future 和必须终止进程树的运行任务。
        manager = JobManager(Path.cwd())
        queued = AnalysisJob("queued", Path.cwd(), 5, False)
        queued.status = "queued"
        queued.future = mock.Mock()
        queued.future.cancel.return_value = True

        running = AnalysisJob("running", Path.cwd(), 5, False)
        running.status = "running"
        running.future = mock.Mock()
        running.future.cancel.return_value = False
        running.process = mock.Mock()
        running.process.poll.return_value = None

        manager._jobs = {queued.id: queued, running.id: running}
        with mock.patch.object(manager, "_stop_process_tree") as stop_process, \
             mock.patch.object(manager._executor, "shutdown") as shutdown_executor:
            manager.shutdown()
            manager.shutdown()

        self.assertTrue(queued.cancel_requested)
        self.assertEqual(queued.status, "cancelled")
        self.assertIsNotNone(queued.finished_at)
        self.assertTrue(running.cancel_requested)
        stop_process.assert_called_once_with(running.process)
        shutdown_executor.assert_called_once_with(wait=True, cancel_futures=True)

    def test_submit_is_rejected_after_shutdown(self):
        """管理器关闭后继续 submit 应抛出已停止的 RuntimeError。"""
        manager = JobManager(Path.cwd())
        manager.shutdown()

        with self.assertRaisesRegex(RuntimeError, "已经停止"):
            manager.submit(Path.cwd(), 5)

    def test_cancel_stops_process_that_was_still_starting(self):
        """Popen 尚未返回进程句柄时取消也不丢失：等待句柄返回后仍停进程树并置为 cancelled。"""
        # 将 Popen 卡在返回进程句柄之前，验证这一窗口内的取消请求不会丢失。
        manager = JobManager(Path.cwd())
        popen_entered = threading.Event()
        allow_popen_to_return = threading.Event()
        process = mock.Mock()
        process.stdout = []
        process.poll.return_value = None
        process.wait.return_value = 0

        def delayed_popen(*_args, **_kwargs):
            popen_entered.set()
            self.assertTrue(allow_popen_to_return.wait(timeout=2))
            return process

        with mock.patch("mra.jobs.subprocess.Popen", delayed_popen), \
             mock.patch.object(manager, "_stop_process_tree") as stop_process:
            job = manager.submit(Path.cwd(), 5)
            self.assertTrue(popen_entered.wait(timeout=2))
            manager.cancel(job.id)
            allow_popen_to_return.set()
            job.future.result(timeout=2)

        self.assertEqual(job.status, "cancelled")
        stop_process.assert_called_once_with(process)
        manager.shutdown()
