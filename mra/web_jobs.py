"""为桌面应用和本地 Web 服务串行运行任务，并保存任务状态。

调用方只负责入队；唯一的工作线程启动独立的后端进程，
从其标准输出读取日志和 JSON 进度事件。共享状态由可重入锁保护，取消和
服务关闭则同时处理尚未执行的 Future 与已经启动的分析进程。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

def _now() -> str:
    """返回带 UTC 时区的 ISO 时间，用于排序任务和记录生命周期节点。"""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class AnalysisJob:
    """一首歌曲、一个难度的一次分析请求及其运行快照。

    ``progress`` 使用 0～1；``timings`` 的值为各步骤秒数。process 和 future
    只供管理器控制执行，不能序列化给前端；cancel_requested 是协作式取消
    标记，可在进程尚未创建时先行设置，供工作线程启动后再次检查。
    status 取 queued / running / completed / failed / cancelled 之一，状态
    切换都发生在持锁状态下，保证 HTTP 查询看到的是自洽的终态。
    """
    id: str
    song_dir: Path
    difficulty: int
    force: bool
    status: str = "queued"
    progress: float = 0.0
    step: str = ""
    logs: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    manifest: str | None = None
    error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)
    process: subprocess.Popen | None = field(default=None, repr=False)
    future: Future | None = field(default=None, repr=False)
    cancel_requested: bool = False
    charts_only: bool = False

    def to_dict(self) -> dict:
        """生成 HTTP/SSE 数据；复制可变容器，并仅返回最近 500 条日志。"""
        return {
            "id": self.id,
            "song": self.song_dir.name,
            "difficulty": self.difficulty,
            "force": self.force,
            "status": self.status,
            "progress": self.progress,
            "step": self.step,
            "logs": list(self.logs[-500:]),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "manifest": self.manifest,
            "error": self.error,
            "timings": dict(self.timings),
        }


class JobManager:
    """同一时间只运行一个 MajdataView 流程，并保留近期任务供前端查看。

    单工作线程避免同时处理多个资源密集的任务。max_jobs 限制历史记录数量，
    但清理时不会丢弃正在运行或排队的任务，因此任务繁忙时允许暂时超限。
    """

    def __init__(self, project_root: Path, max_jobs: int = 100) -> None:
        """固定子进程工作目录，初始化任务表、状态锁和串行执行器。"""
        self.project_root = project_root.resolve()
        self.max_jobs = max_jobs
        self._jobs: dict[str, AnalysisJob] = {}
        # 异常处理会在持锁时调用同样需要锁的 _append_log，因此必须可重入。
        self._lock = threading.RLock()
        self._shutdown = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mra-job")

    def submit(self, song_dir: Path, difficulty: int, force: bool = False,
               *, charts_only: bool = False) -> AnalysisJob:
        """立即返回新任务；后台按提交顺序处理指定歌曲、难度和强制重建选项。"""
        job = AnalysisJob(
            id=uuid.uuid4().hex,
            song_dir=song_dir.resolve(),
            difficulty=int(difficulty),
            force=bool(force),
            charts_only=charts_only,
        )
        with self._lock:
            if self._shutdown:
                raise RuntimeError("后台任务管理器已经停止")
            self._jobs[job.id] = job
            self._trim()
            job.future = self._executor.submit(self._run, job)
        return job

    def list(self) -> list[AnalysisJob]:
        """按创建时间倒序返回任务对象列表；其中对象仍由后台线程持续更新。"""
        with self._lock:
            return sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True)

    def get(self, job_id: str) -> AnalysisJob | None:
        """按 ID 查询保留中的任务；未知 ID 或已被清理的任务返回 None。"""
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> AnalysisJob | None:
        """请求取消任务：排队时取消 Future，运行时终止已发布的子进程。

        返回当前任务对象，不保证运行中任务已到达终态；工作线程会在进程
        退出后写入 cancelled。找不到 ID 时返回 None，由 HTTP 层转换为 404。
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            job.cancel_requested = True
            if job.status == "queued" and job.future and job.future.cancel():
                job.status = "cancelled"
                job.finished_at = _now()
                return job
            process = job.process
        # 终止进程可能等待数秒，必须在锁外执行，避免阻塞状态查询和日志更新。
        if process and process.poll() is None:
            self._stop_process_tree(process)
        return job

    def shutdown(self) -> None:
        """停止接收任务、取消排队任务，并等活动进程与工作线程退出。

        ThreadPoolExecutor 的线程不是守护线程；若仅关闭 Web 服务器而不停止
        分析进程，Python 会继续等待工作线程，导致控制台迟迟不能关闭。
        本方法可重复调用，首次调用通过 _shutdown 标记取得关闭责任。
        """
        processes: list[subprocess.Popen] = []
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            for job in self._jobs.values():
                if job.status in {"completed", "failed", "cancelled"}:
                    continue
                job.cancel_requested = True
                if job.status == "queued" and job.future and job.future.cancel():
                    job.status = "cancelled"
                    job.finished_at = _now()
                    continue
                process = job.process
                if process and process.poll() is None:
                    processes.append(process)

        for process in processes:
            self._stop_process_tree(process)
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _trim(self) -> None:
        """在调用方持锁时，从最旧终态任务开始删除多余历史记录。"""
        if len(self._jobs) <= self.max_jobs:
            return
        finished = sorted(
            (job for job in self._jobs.values()
             if job.status in {"completed", "failed", "cancelled"}),
            key=lambda job: job.created_at,
        )
        for job in finished[:max(0, len(self._jobs) - self.max_jobs)]:
            self._jobs.pop(job.id, None)

    def _append_log(self, job: AnalysisJob, line: str) -> None:
        """忽略空行并追加日志；超出 1000 条时批量丢弃最早的 250 条。"""
        clean = line.rstrip()
        if not clean:
            return
        with self._lock:
            job.logs.append(clean)
            if len(job.logs) > 1000:
                del job.logs[:250]

    def _apply_event(self, job: AnalysisJob, event: dict) -> None:
        """将后端 JSON 事件合并为任务快照，忽略未知事件和无效步骤耗时。

        completed 事件只记录产物路径；任务最终成功与否仍以进程退出码
        和取消标记为准，防止进度事件先到而进程随后失败时被误报完成。
        """
        kind = event.get("event")
        with self._lock:
            if kind == "progress":
                job.progress = max(0.0, min(1.0, float(event.get("value", 0))))
                job.step = str(event.get("step", job.step))
            elif kind == "step":
                job.step = str(event.get("name", job.step))
                if event.get("status") in {"completed", "failed"}:
                    try:
                        duration = float(event["duration_sec"])
                    except (KeyError, TypeError, ValueError):
                        pass
                    else:
                        job.timings[job.step] = max(0.0, duration)
            elif kind == "completed":
                job.manifest = event.get("manifest")
            elif kind == "error":
                job.error = str(event.get("message", "分析失败"))

    def _run(self, job: AnalysisJob) -> None:
        """在唯一工作线程中执行后端命令，读取输出并最终归一化任务状态。"""
        with self._lock:
            if job.cancel_requested:
                job.status = "cancelled"
                job.finished_at = _now()
                return
            job.status = "running"
            job.started_at = _now()
        # 复用当前 Python 环境；参数使用列表传入，歌曲路径无需经过 shell 解析。
        command = [sys.executable, "-X", "utf8", "-u", "-m", "mra.desktop_backend", "analyze"]
        command += [
            "--song-dir", str(job.song_dir),
            "--difficulty", str(job.difficulty),
        ]
        command.append("--json-progress")
        if job.force:
            command.append("--force")
        if job.charts_only:
            command.append("--charts-only")
        try:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            # bufsize=1 让子进程输出按文本行缓冲，便于下面逐行读取与解析 JSON 事件；
            # Windows 上单独创建进程组，使 taskkill /T 能连同子进程一起终止。
            process = subprocess.Popen(
                command,
                cwd=self.project_root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=(
                    (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
                    if os.name == "nt" else 0
                ),
            )
            with self._lock:
                job.process = process
                stop_immediately = job.cancel_requested
            # 取消可能恰好发生在 Popen 内：此时管理器尚未看到 job.process。
            # 发布进程后再检查一次标记，补上这个时序窗口中的终止动作。
            if stop_immediately and process.poll() is None:
                self._stop_process_tree(process)
            assert process.stdout is not None
            for line in process.stdout:
                self._append_log(job, line)
                # 普通文本也保留为日志；只有成功解析为对象的行才作为状态事件。
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    self._apply_event(job, event)
            return_code = process.wait()
            with self._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                elif return_code == 0:
                    job.status = "completed"
                    job.progress = 1.0
                else:
                    job.status = "failed"
                    job.error = job.error or f"处理进程退出码 {return_code}"
        except Exception as exc:
            with self._lock:
                job.status = "cancelled" if job.cancel_requested else "failed"
                job.error = str(exc)
                self._append_log(job, f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                job.process = None
                job.finished_at = _now()

    @staticmethod
    def _stop_process_tree(process: subprocess.Popen) -> None:
        """终止后台分析进程；Windows 同时杀掉其启动的子进程。

        其他平台先向当前进程发送 terminate，等待最多 10 秒后升级为 kill。
        已退出的进程无需再次发送终止信号。
        """
        if process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
