"""曲库多选与串行录制。一轮队列只移交一次实时预览，始终只提交当前一项。"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.parse import quote

from PySide6.QtCore import QAbstractListModel, QModelIndex, Property, QTimer, QUrl, Signal, Slot

from ..difficulty import default_target_difficulties, difficulty_name, movie_path
from ..web_app import _safe_song


@dataclass
class _Entry:
    key: str
    title: str
    kind: str
    difficulty: int
    level: str
    name: str = ""
    status: str = "waiting"
    detail: str = ""
    cover_warning: bool = False
    cover_start_seconds: float | None = None
    chart_label: str = ""


def _check_targets(directory, entries, skip_existing, stop):
    """在后台检查大曲库的导出目录。同批同名的谱面也应各有一个目标。"""
    used = set()
    results = []
    for row, item in enumerate(entries):
        if stop.is_set():
            break
        base = movie_path(item.key, item.difficulty, item.title, directory, kind=item.kind)
        target, suffix = base, 2
        while target.name.casefold() in used:
            target = base.with_name(f"{base.stem} ({suffix}).mp4")
            suffix += 1
        used.add(target.name.casefold())
        if item.status != "waiting":
            continue
        status, detail = "waiting", ""
        try:
            if target.is_dir():
                status, detail = "failed", f"已有同名文件夹 {target.name}"
            elif skip_existing and target.is_file():
                status, detail = "skipped", target.name
        except OSError as exc:
            status, detail = "failed", str(exc)
        results.append((row, target.name, status, detail))
    return results


class BatchExport(QAbstractListModel):
    roles = {257: b"trackName", 258: b"chartLabel", 259: b"taskStatus", 260: b"detail", 261: b"coverWarning"}
    selectionChanged = Signal()
    modeChanged = Signal()
    progressChanged = Signal()

    def __init__(self, workspace):
        super().__init__(workspace)
        self._desk = workspace
        self._items: list[_Entry] = []
        self._picks: dict[str, set[int]] = {}
        self._mode = "idle"
        self._state = {}
        self._directory = None
        self._timer = QTimer(self, interval=240)
        self._timer.timeout.connect(self._poll)
        self._stop = Event()
        self._job = self._checking = self._handoff = None

    mode = Property(str, lambda self: self._mode, notify=modeChanged)
    running = Property(bool, lambda self: self._mode == "running", notify=modeChanged)
    count = Property(int, lambda self: len(self._items), notify=selectionChanged)
    songCount = Property(int, lambda self: len(self._picks), notify=selectionChanged)
    state = Property("QVariantMap", lambda self: self._state, notify=progressChanged)

    def roleNames(self):
        return self.roles

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._items)

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        item = self._items[index.row()]
        if role == 257:
            return item.title
        if role == 258:
            return f"{item.kind}   {item.chart_label or difficulty_name(item.difficulty)}  {item.level}"
        if role == 259:
            return item.status
        if role == 260:
            return item.detail
        if role == 261:
            return item.cover_warning

    @Slot(bool)
    def selectMode(self, enabled):
        if self.running or self._desk.exporting:
            return
        self._mode = "selecting" if enabled else "idle"
        self.clear()
        self._state = {}
        self.progressChanged.emit()
        self.modeChanged.emit()

    @Slot()
    def clear(self):
        if self._mode not in ("idle", "selecting"):
            return
        self.beginResetModel()
        self._items.clear()
        self._picks.clear()
        self.endResetModel()
        self.selectionChanged.emit()

    @Slot(str, result="QVariantList")
    def picked(self, key):
        return sorted(self._picks.get(key, ()))

    @Slot(int, result=int)
    def nextFailure(self, after):
        for step in range(1, self.count + 1):
            row = (after + step) % self.count
            if self._items[row].status == "failed":
                return row
        return -1

    def _entry(self, song, number=0):
        key = song["id"]
        charts = {c["id"]: c for c in song.get("difficulties", [])}
        if not charts:
            return None
        n = number or self._desk.library.matchedDifficulty(key) or default_target_difficulties(charts)[0]
        if n in charts:
            return _Entry(key, song.get("title") or key, song.get("chart_type", ""), n,
                          charts[n].get("level", ""), chart_label=charts[n].get("name", ""))

    def _append(self, entries):
        if not entries:
            return
        self.beginInsertRows(QModelIndex(), self.count, self.count + len(entries) - 1)
        for item in entries:
            self._items.append(item)
            self._picks.setdefault(item.key, set()).add(item.difficulty)
        self.endInsertRows()
        self.selectionChanged.emit()

    @Slot(str, int)
    def toggle(self, key, number):
        if self._mode != "selecting":
            return
        song = self._desk.library.by_key.get(key)
        item = self._entry(song, number) if song else None
        if item is None:
            return
        if item.difficulty in self._picks.get(key, ()):
            row = next(i for i, e in enumerate(self._items) if (e.key, e.difficulty) == (key, item.difficulty))
            self.remove(row)
        else:
            self._append([item])

    @Slot()
    def addResults(self):
        if self._mode == "selecting":
            self._append([e for song in self._desk.library.rows if (e := self._entry(song))
                          and e.difficulty not in self._picks.get(e.key, ())])

    @Slot(int)
    def remove(self, row):
        if self._mode != "selecting" or not 0 <= row < self.count:
            return
        self.beginRemoveRows(QModelIndex(), row, row)
        item = self._items.pop(row)
        self._picks[item.key].remove(item.difficulty)
        if not self._picks[item.key]:
            del self._picks[item.key]
        self.endRemoveRows()
        self.selectionChanged.emit()

    @Slot(QUrl, bool, result=bool)
    def start(self, folder, skip_existing):
        if self._mode != "selecting" or not folder.isLocalFile():
            return False
        return self._begin(Path(folder.toLocalFile()), skip_existing, "waiting")

    @Slot(str)
    def retry(self, status):
        if self._mode == "finished" and status in ("failed", "cancelled"):
            self._begin(self._directory, self._skip, status)

    def _begin(self, directory, skip_existing, status):
        if (self._desk.exporting or self._desk.savingSweep or self._desk._closed
                or not any(i.status == status for i in self._items)):
            return False
        if not directory.is_absolute() or not directory.is_dir():
            self._desk.notice.emit("导出目录不可用，请重新选择")
            return False
        try:
            self._movie_options = self._desk.movie_options()
        except ValueError as exc:
            self._desk.notice.emit(str(exc))
            return False
        self._mode = "running"
        self._directory, self._skip = directory, skip_existing
        self._desk.last_export_dir = directory
        self._stop = Event()
        self._pending = deque()
        self._started = monotonic()
        self._recorded, self._seconds, self._row = 0, 0., -1
        self._job = self._handoff = None
        self._counts = Counter()
        for item in self._items:
            if item.status == status:
                item.status, item.detail = "waiting", ""
                item.cover_start_seconds = self._desk.preferences.cover_start(item.key, item.difficulty)
            self._counts[item.status] += 1
            if item.cover_warning:
                self._counts["coverWarnings"] += 1
        self.dataChanged.emit(self.index(0), self.index(self.count - 1), [259, 260])
        # 取消后可以立即重选。检查线程只读本轮快照，避免与下一轮共享可变的状态。
        entries = [replace(item) for item in self._items]
        self._checking = self._desk._pool.submit(_check_targets, directory, entries,
                                                 skip_existing, self._stop)
        self._update("正在检查导出目录…")
        self.modeChanged.emit()
        self._timer.start()
        return True

    def _set(self, row, status, detail=""):
        item = self._items[row]
        self._counts[item.status] -= 1
        self._counts[status] += 1
        item.status, item.detail = status, detail
        self.dataChanged.emit(self.index(row), self.index(row), [259, 260, 261])

    def _update(self, step="", fraction=0.):
        now = monotonic()
        remaining = self._counts["running"] + self._counts["waiting"]
        done = self.count - remaining
        processed = self._recorded + fraction
        eta = -1
        # 排除跳过和快速失败的耗时，避免把缺音轨等秒退任务当成一首歌的时长。
        if processed >= .05 and remaining and not self._stop.is_set():
            elapsed = self._seconds + (now - self._job_started if self._job else 0.)
            eta = round(elapsed * (remaining - fraction) / processed)
        state = {k: self._counts[k] for k in ("completed", "failed", "skipped", "cancelled", "coverWarnings")}
        state.update(outputDir=str(self._directory), stopping=self._stop.is_set(),
                     elapsed=int(now - self._started), eta=eta, done=done, step=step,
                     current=self._row, currentProgress=fraction, progress=(done + fraction) / self.count)
        if state != self._state:
            self._state = state
            self.progressChanged.emit()

    def _poll(self):
        if not self.running or self._desk._closed:
            return
        if self._job is not None:
            job = self._job.to_dict()
            status = job["status"]
            if status in ("running", "queued"):
                self._update(job["step"] or "正在准备录制…", job["progress"])
                return
            detail = ""
            if status == "completed":
                detail = Path(job.get("moviePath") or self._items[self._row].name).name
                if job.get("coverWarning"):
                    self._items[self._row].cover_warning = True
                    self._counts["coverWarnings"] += 1
                    detail = f'{job["coverWarning"]} · {detail}'
                self._recorded += 1
                self._seconds += monotonic() - self._job_started
            elif status == "failed":
                detail = job.get("error") or "\n".join(job.get("logs", [])[-3:]) or "录制失败"
            self._set(self._row, status, detail)
            self._job = None
        if self._stop.is_set():
            self._finish("cancelled")
            return
        try:
            if self._checking is not None:
                if not self._checking.done():
                    return
                for row, name, status, detail in self._checking.result():
                    self._items[row].name = name
                    if status == "waiting":
                        self._pending.append(row)
                    else:
                        self._set(row, status, detail)
                self._checking = None
                if self._pending:
                    self._handoff = self._desk.live.before_recording()
                    self._update("正在准备录制…")
            if self._handoff is not None:
                if not self._handoff.done():
                    return
                self._handoff.result()
                self._handoff = None
        except Exception as exc:
            self._finish("failed", str(exc))
            return
        if not self._pending:
            self._finish()
            return
        self._row = self._pending.popleft()
        item = self._items[self._row]
        try:
            folder = _safe_song(self._desk.root, quote(item.key, safe=""))
            target = self._directory / item.name
            if self._skip and target.is_file():
                self._set(self._row, "skipped", item.name)
            else:
                self._job_started = monotonic()
                self._job = self._desk._jobs.submit(folder, item.difficulty, movie=True,
                                                    output_dir=self._directory, output_name=item.name,
                                                    keep_both=True, cover_start_seconds=item.cover_start_seconds,
                                                    **self._movie_options)
                self._set(self._row, "running")
        except Exception as exc:
            self._set(self._row, "failed", str(getattr(exc, "detail", exc)))
        self._update("正在准备录制…")
        if self._job is None:
            QTimer.singleShot(0, self, self._poll)

    @Slot()
    def cancel(self):
        if not self.running or self._stop.is_set():
            return
        self._stop.set()
        if self._job is not None:
            self._desk._pool.submit(self._desk._jobs.cancel, self._job.id)
        self._poll()

    def _finish(self, status=None, error=""):
        self._timer.stop()
        if status:
            for item in self._items:
                if item.status == "waiting":
                    item.status, item.detail = status, error
            self._counts[status] += self._counts["waiting"]
            self._counts["waiting"] = 0
            self.dataChanged.emit(self.index(0), self.index(self.count - 1), [259, 260])
        self._pending.clear()
        self._job = self._handoff = self._checking = None
        self._row = -1
        self._mode = "finished"
        self._update()
        self.modeChanged.emit()
        c = self._counts
        warning = f" · {c['coverWarnings']} 项封面异常" if c["coverWarnings"] else ""
        self._desk.notice.emit(f"批量导出结束 · 成功 {c['completed']} · 跳过 {c['skipped']} · "
                               f"失败 {c['failed']} · 取消 {c['cancelled']}{warning}")

    def close(self):
        self._stop.set()
        self._timer.stop()
