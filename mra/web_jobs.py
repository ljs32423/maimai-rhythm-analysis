"""为桌面应用和本地 Web 服务串行运行分析、成片导出，并保存任务状态。

调用方只负责入队；唯一的工作线程启动独立的后端进程，
从其标准输出读取日志和 JSON 进度事件。共享状态由可重入锁保护，取消和
服务关闭则同时处理尚未执行的 Future 与已经启动的分析进程。
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .difficulty import difficulty_output_dir, movie_cover_paths
from .movie_settings import MovieSettings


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
    movie: bool = False
    movie_path: str | None = None
    cover_paths: dict[str, str] = field(default_factory=dict)
    cover_warning: str = ""
    output_dir: Path | None = None
    output_name: str | None = None
    keep_both: bool = False
    strip_zoom: float = 1.
    screen_name: str = ""
    cover_start_seconds: float | None = None
    settings: MovieSettings = MovieSettings()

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
            **({"moviePath": self.movie_path if self.status == "completed" else None,
                "coverPaths": dict(self.cover_paths) if self.status == "completed" else {},
                "coverWarning": self.cover_warning if self.status == "completed" else ""}
               if self.movie else {}),
            "error": self.error,
            "timings": dict(self.timings),
        }


class JobManager:
    """同一时间只运行一个 MajdataView 流程，并保留近期任务供前端查看。

    单工作线程避免多个录制流程争用桌面播放器。max_jobs 限制历史记录数量，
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
               *, charts_only: bool = False, movie: bool = False,
               output_dir: Path | None = None, output_name: str | None = None,
               keep_both: bool = False, strip_zoom: float = 1., screen_name: str = "",
               cover_start_seconds: float | None = None, settings: MovieSettings = MovieSettings()) -> AnalysisJob:
        """立即返回新任务；后台按提交顺序处理指定歌曲、难度和强制重建选项。"""
        if charts_only and movie:
            raise ValueError("不能同时请求仅节奏图和视频成片")
        if not isinstance(settings, MovieSettings):
            raise ValueError("视频导出设置无效")
        if not movie and (output_dir is not None or output_name is not None or keep_both or strip_zoom != 1
                          or screen_name or cover_start_seconds is not None or settings != MovieSettings()):
            raise ValueError("只有视频导出可以指定保存目录和录制、封面选项")
        if cover_start_seconds is not None and not math.isfinite(cover_start_seconds):
            raise ValueError("封面起点必须是有限的谱面秒数")
        job = AnalysisJob(
            id=uuid.uuid4().hex,
            song_dir=song_dir.resolve(),
            difficulty=int(difficulty),
            force=bool(force),
            charts_only=charts_only,
            movie=movie,
            output_dir=Path(output_dir).resolve() if output_dir is not None else None,
            output_name=output_name,
            keep_both=keep_both,
            strip_zoom=strip_zoom,
            screen_name=screen_name,
            cover_start_seconds=cover_start_seconds,
            settings=settings,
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
                if job.movie:
                    job.movie_path = event.get("moviePath")
                    job.cover_paths = event.get("coverPaths") or {}
                    job.cover_warning = event.get("coverWarning") or ""
                else:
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
        # 便携包忽略部分 PYTHON* 变量，显式指定视频子进程的日志编码与缓冲。
        command = ([sys.executable, "-X", "utf8", "-u", "-m", "mra.movie_job"]
                   if job.movie else [sys.executable, "-m", "mra.desktop_backend", "analyze"])
        command += [
            "--song-dir", str(job.song_dir),
            "--difficulty", str(job.difficulty),
        ]
        if not job.movie:
            command.append("--json-progress")
        elif job.output_dir is not None:
            command += ["--output-dir", str(job.output_dir)]
        if job.output_name:
            command += ["--output-name", job.output_name]
        if job.strip_zoom != 1:
            command += ["--strip-zoom", str(job.strip_zoom)]
        if job.screen_name:
            command += ["--screen-name", job.screen_name]
        if job.movie:
            defaults = MovieSettings()
            for name in ("width", "height", "fps", "quality", "strip_height", "key_volume"):
                value = getattr(job.settings, name)
                if value != getattr(defaults, name):
                    command += ["--" + name.replace("_", "-"), str(value)]
        if job.cover_start_seconds is not None:
            command += ["--cover-start-seconds", str(job.cover_start_seconds)]
        if job.keep_both:
            command.append("--keep-both")
        if job.force:
            command.append("--force")
        if job.charts_only:
            command.append("--charts-only")
        work = None
        try:
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            if job.movie:
                # 取消会直接终止进程树。由父进程持有临时目录，保证录制中途取消也能回收文件。
                if not job.song_dir.is_dir():
                    raise FileNotFoundError(f"找不到歌曲目录 {job.song_dir}")
                output = job.output_dir or difficulty_output_dir(job.song_dir, job.difficulty)
                output.mkdir(parents=True, exist_ok=True)
                work = tempfile.TemporaryDirectory(dir=output, prefix=".movie-", ignore_cleanup_errors=True)
                env.update(TMP=work.name, TEMP=work.name, TMPDIR=work.name)
            # bufsize=1 让子进程输出按文本行缓冲，便于下面逐行读取与解析 JSON 事件；
            # Windows 上单独创建进程组，使 taskkill /T 能连同录制/编码子进程一起终止。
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
                # 成片逐帧进度单独更新，避免淹没可读日志。
                if not (job.movie and line.startswith('{"event":')):
                    self._append_log(job, line)
                # 普通文本也保留为日志；只有成功解析为对象的行才作为状态事件。
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    self._apply_event(job, event)
            return_code = process.wait()
            if work is not None:
                work.cleanup()
                work = None
            if job.movie and not job.cancel_requested and return_code == 0:
                path = Path(job.movie_path or "")
                if (not path.is_absolute() or path.suffix.lower() != ".mp4"
                        or (job.output_dir is not None and path.parent != job.output_dir)
                        or not path.is_file() or not path.stat().st_size):
                    raise RuntimeError("未找到已导出的解析视频")
                if job.cover_paths:
                    expected = movie_cover_paths(path)
                    try:
                        job.cover_paths = {ratio: str(p) for ratio, p in expected.items()
                                           if job.cover_paths.get(ratio) == str(p)
                                           and p.is_file() and p.stat().st_size}
                    except OSError:
                        job.cover_paths = {}
                    if len(job.cover_paths) != len(expected):
                        job.cover_warning = "未找到完整的投稿封面，请检查导出目录"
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
            if work is not None:
                work.cleanup()
            with self._lock:
                if job.status != "completed":
                    job.movie_path = None
                    job.cover_paths = {}
                    job.cover_warning = ""
                job.process = None
                job.finished_at = _now()

    @staticmethod
    def _stop_process_tree(process: subprocess.Popen) -> None:
        """终止后台分析进程；Windows 同时杀掉其启动的录制/编码子进程。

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
