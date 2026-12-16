"""曲库、异步切谱与后台导出。桌面进程不启动 HTTP 服务。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from time import monotonic
from urllib.parse import quote

from PySide6.QtCore import QObject, Property, QStandardPaths, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from ..analysis_layout import DIFFICULTY_COLORS, analysis_layout, chart_details
from ..difficulty import (DIFFICULTY_NAMES, default_target_difficulties, difficulty_name,
                          find_preview_video, meter_file_path, movie_cover_paths, movie_path,
                          sweep_json_path, sweep_source_path)
from ..movie_settings import MovieSettings
from ..simai_parser import parse_maidata_content
from ..song_library import PROJECT_ROOT
from ..strip_sizing import export_height
from ..sweeps import SweepEdits, marker_hash, sweep_revision
from ..web_app import _SongCatalogIndex, _cover_path, _safe_song, save_sweep_edits
from ..web_jobs import JobManager
from .batch import BatchExport
from .library import Library, file_url
from .live import LiveViewer
from .preferences import Preferences
from .song_import import import_songs
from .strip import _Scene


def load_chart(root: Path, key: str, requested: int):
    """在工作线程准备曲目信息、播放时间轴和节奏条场景。"""
    from ..export_player import _read_offset, player_scene

    folder = _safe_song(root, quote(key, safe=""))
    content = (folder / "maidata.txt").read_text(encoding="utf-8-sig")
    song = parse_maidata_content(content)
    charts = {n: c for n, c in song.charts.items() if c.notes}
    if not charts:
        raise ValueError("这首歌没有可显示的谱面")
    difficulty = requested if requested in charts else default_target_difficulties(charts)[0]
    # 只有缺少原曲的旧曲包才回退到预览视频及其时间偏移。
    track = folder / "track.mp3"
    has_track = track.is_file()
    video = None if has_track else find_preview_video(str(folder), difficulty)
    offset = _read_offset(folder, difficulty)[0] if video else song.first_offset
    details = chart_details(folder, content, song, difficulty)
    info = {
        **details,
        "key": key, "cover": file_url(_cover_path(folder)),
        "charts": [{"number": n, "name": difficulty_name(n, details["chartType"], charts), "level": c.level}
                   for n, c in sorted(charts.items())],
        "track": file_url(track) if has_track else "",
        "video": file_url(folder / video) if video else "",
        "offsetMs": offset * 1000,
    }
    try:
        manifest, scene = player_scene(folder, song, difficulty, live=True)
        manifest["sweep_revision"] = sweep_revision(
            folder, difficulty, content=content, state=manifest["sweep_state"],
        )
        info["measureCount"] = len(manifest["timing"]["measure_boundaries"])
    except (ValueError, TypeError, LookupError, OSError, ArithmeticError) as exc:
        # 允许用户打开编辑器修复拍号/扫键文件，圆形谱面与原曲仍然可用。
        info["stripError"] = str(exc)
        manifest, scene = {}, {}
    return info, manifest, scene


def _chart_stamp(folder: Path, requested: int):
    """切回最近谱面时仍检查源谱、封面、原曲及对应难度的人工文件。"""
    paths = [folder / "maidata.txt", folder / "track.mp3", _cover_path(folder)]
    if (folder / "outputs").is_dir():
        for n in ([requested] if requested else DIFFICULTY_NAMES):
            paths.extend((meter_file_path(folder, n), sweep_source_path(folder, n)))
    signature = []
    for path in paths:
        if path:
            try:
                stat = path.stat()
                signature.append((path, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                pass
    return tuple(signature)


def _prepare_chart(root, key, difficulty, stamp):
    info, manifest, scene = load_chart(root, key, difficulty)
    if scene:
        scene = _Scene(manifest, scene, lazy=True)
    return info, manifest, scene


def _cover_urls(paths):
    return {ratio: file_url(Path(path)) for ratio, path in paths.items()}


class Workspace(QObject):
    stateChanged = Signal()
    songChanged = Signal()
    jobChanged = Signal()
    coverJobChanged = Signal()
    coverStartChanged = Signal()
    _coversReady = Signal(object, str)
    notice = Signal(str)
    importChanged = Signal()
    imported = Signal(str)
    _importProgress = Signal(str)
    _importReady = Signal(object, object, str)
    overwriteRequested = Signal(QUrl, str)
    _catalogReady = Signal(object, bool, str)
    _chartReady = Signal(int, object, str)
    _sweepReady = Signal(int, object, str)
    savingSweepChanged = Signal()
    sweepInfoChanged = Signal()
    sceneReady = Signal(object, object)

    def __init__(self, root: Path, parent=None, *, recording=False):
        super().__init__(parent)
        self.root = root.resolve()
        self._recording = recording
        self.screen = QGuiApplication.primaryScreen()
        self.preferences = Preferences(self.root, self)
        self.preferences.warning.connect(self.notice)
        self.library = Library(self.root, self, preferences=self.preferences)
        self.live = LiveViewer(self.root, self)
        self.live.warning.connect(self.notice)
        self.catalog = _SongCatalogIndex(self.root)
        self._cached_chart = lru_cache(maxsize=4)(_prepare_chart)
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="desktop")
        self._jobs = JobManager(PROJECT_ROOT)
        self._job = self._pending = self._handoff = None
        self._snapshot, self._cover_job, self._song = {}, {}, {}
        self.last_export_dir = None
        self.batch = BatchExport(self)
        self.batch.modeChanged.connect(self.jobChanged)
        self._key = self._error = ""
        self._import_status = ""
        self._scanning = self._loading = self._closed = False
        self._revision = 0
        self._saving_sweep = False
        self._manifest = {}
        self._scene = None
        self._undo: list[SweepEdits] = []
        self._redo: list[SweepEdits] = []
        self._timer = QTimer(self, interval=240)
        self._timer.timeout.connect(self._poll)
        self._catalogReady.connect(self._catalog)
        self._chartReady.connect(self._chart)
        self._sweepReady.connect(self._finish_sweep)
        self._coversReady.connect(self._finish_covers)
        self._importProgress.connect(self._set_import_status)
        self._importReady.connect(self._finish_import)

    recording = Property(bool, lambda self: self._recording, constant=True)
    scanning = Property(bool, lambda self: self._scanning, notify=stateChanged)
    importing = Property(bool, lambda self: bool(self._import_status), notify=importChanged)
    importStatus = Property(str, lambda self: self._import_status, notify=importChanged)
    loading = Property(bool, lambda self: self._loading, notify=stateChanged)
    savingSweep = Property(bool, lambda self: self._saving_sweep, notify=savingSweepChanged)
    errorText = Property(str, lambda self: self._error, notify=stateChanged)
    selected = Property(str, lambda self: self._key, notify=stateChanged)
    song = Property("QVariantMap", lambda self: self._song, notify=songChanged)
    job = Property("QVariantMap", lambda self: self._snapshot, notify=jobChanged)
    coverJob = Property("QVariantMap", lambda self: self._cover_job, notify=coverJobChanged)
    exporting = Property(bool, lambda self: self.batch.running or self._snapshot.get("status") in ("queued", "running"),
                         notify=jobChanged)

    difficultyColors = Property("QVariantList", lambda self: list(DIFFICULTY_COLORS), constant=True)

    def set_screen(self, screen):
        self.screen = screen

    def recording_screen_name(self):
        return self.screen.name() if self.screen else ""

    @Slot(result="QVariantMap")
    def exportScreen(self):
        screen = self.screen or QGuiApplication.primaryScreen()
        size, scale = screen.size(), screen.devicePixelRatio()
        height = size.height()
        return dict(width=round(size.width() * scale), height=round(height * scale), scale=scale,
                    minimum=export_height(height, .5), maximum=export_height(height, 2.),
                    strip=export_height(height, self.preferences.initialPlayback["zoom"]))

    @Slot("QVariantMap", result=str)
    def saveMovieSettings(self, data):
        try:
            # QML 的 Number() 可能通过 QVariantMap 传入双精度值，不能直接截断小数。
            settings = MovieSettings(**{k: int(v) if isinstance(v, float) and v.is_integer() else v
                                        for k, v in data.items()})
            settings.zoom_for((self.screen or QGuiApplication.primaryScreen()).size().height(),
                              self.preferences.initialPlayback["zoom"])
            self.preferences.save_movie_settings(settings)
        except (ValueError, OSError) as exc:
            return str(exc)
        except TypeError:
            return "请检查导出参数"
        return ""

    def movie_options(self):
        """每次开始单曲或队列时只读取一次设置，避免录制中途被修改。"""
        settings = self.preferences.movie_settings
        height = (self.screen or QGuiApplication.primaryScreen()).size().height()
        zoom = settings.zoom_for(height, self.preferences.initialPlayback["zoom"])
        options = dict(strip_zoom=zoom, screen_name=self.recording_screen_name())
        if settings != MovieSettings():
            options["settings"] = settings
        return options

    @Slot(float, float, float, result="QVariantMap")
    def analysisLayout(self, width, height, strip_height):
        return asdict(analysis_layout(width, height, strip_height))

    @Slot(str)
    def _set_import_status(self, text):
        self._import_status = text
        self.importChanged.emit()

    @Slot(QUrl)
    def importSongs(self, folder):
        if self._closed or self._scanning or self.importing:
            return
        source = Path(folder.toLocalFile())
        if not folder.isLocalFile() or not source.is_absolute():
            self.notice.emit("请选择本机的歌曲文件夹或曲包目录")
            return
        self._set_import_status("正在查找歌曲…")

        def run():
            result = rows = None
            try:
                result = import_songs(source, self.root, self._importProgress.emit,
                                      cancelled=lambda: self._closed)
                if result.added and not self._closed:
                    self._importProgress.emit("正在更新曲库…")
                    rows = self.catalog.get(recheck=True)
            except Exception as exc:
                self._importReady.emit(result, None, str(exc))
            else:
                self._importReady.emit(result, rows, "")
        self._pool.submit(run)

    @Slot(object, object, str)
    def _finish_import(self, result, rows, error):
        if self._closed:
            return
        self._set_import_status("")
        if error:
            prefix = "歌曲已复制，刷新曲库失败" if result and result.added else "导入失败"
            self.notice.emit(f"{prefix}：{error}")
            return
        if rows is not None:
            # 仅本次在列表顶部显示新歌，保留索引本身的排序。
            added = set(result.added)
            self.preferences.record_import(result.added)
            self.library.covers.clear()
            self._catalog(sorted(rows, key=lambda row: row["id"] not in added), True, "")
            self.imported.emit(result.added[0])
        self.notice.emit(result.message)

    @Slot(bool)
    def scan(self, refresh=False):
        if self._closed or self._scanning or self.importing:
            return
        self._scanning = True
        if refresh:
            self._cached_chart.cache_clear()
        self.library.covers.clear()
        self.stateChanged.emit()

        def batch(rows):
            if self._closed:
                raise InterruptedError()
            self._catalogReady.emit(rows, False, "")

        def scan():
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                rows = self.catalog.get(refresh=refresh, recheck=not refresh,
                                        on_batch=batch if not refresh else None)
                self._catalogReady.emit(rows, True, "")
            except Exception as exc:
                self._catalogReady.emit([], True, str(exc))
        self._pool.submit(scan)

    @Slot(object, bool, str)
    def _catalog(self, rows, done, error):
        if self._closed:
            return
        self._scanning = not done
        if error:
            self._error = error
            self.notice.emit(error)
        else:
            if not self._key:
                self._error = ""
            self.library.replace(rows)
            # 曲库首页不预选歌曲，用户打开卡片后才加载音轨、启动预览。
            if done and (not rows or self._key and not any(r["id"] == self._key for r in rows)):
                self._revision += 1
                self._key = self._error = ""
                self._loading = False
                self._set_song({}, {}, {})
            elif done and self._key and not self._loading and self._error:
                self.select(self._key, 0)
        self.stateChanged.emit()

    @Slot(str, int)
    def select(self, key, difficulty):
        if not key:
            return
        if self._pending:
            self._pending.cancel()
        self._revision += 1
        revision = self._revision
        self._key, self._loading, self._error = key, True, ""
        self.stateChanged.emit()

        def load():
            try:
                folder = _safe_song(self.root, quote(key, safe=""))
                if (folder / "track.mp3").is_file():
                    result = self._cached_chart(self.root, key, difficulty, _chart_stamp(folder, difficulty))
                else:
                    # 旧预览视频及其偏移文件有多种兼容路径，始终重新查找。
                    result = _prepare_chart(self.root, key, difficulty, None)
                self._chartReady.emit(revision, result, "")
            except Exception as exc:
                self._chartReady.emit(revision, None, str(getattr(exc, "detail", exc)))
        self._pending = self._pool.submit(load)

    @Slot(int, object, str)
    def _chart(self, revision, result, error):
        if self._closed or revision != self._revision:
            return
        self._loading, self._error = False, error
        self._set_song(*(result or ({}, {}, {})))
        self.stateChanged.emit()

    def _set_song(self, info, manifest, scene):
        self._song = info
        self._manifest = manifest
        self._scene = scene
        self._undo.clear()
        self._redo.clear()
        self.sceneReady.emit(manifest, scene)
        self.songChanged.emit()
        self.coverStartChanged.emit()
        self.sweepInfoChanged.emit()
        state = manifest.get("sweep_state")
        if state and state.warnings:
            self.notice.emit(state.warnings[0])

    @Property("QVariantMap", notify=sweepInfoChanged)
    def sweepInfo(self):
        state = self._manifest.get("sweep_state")
        if state is None:
            return {"editable": False, "count": 0, "autoCount": 0, "isAuto": True,
                    "canUndo": False, "canRedo": False}
        return {"editable": state.editable, "count": sum(int(e[2]) for e in self._manifest["timing"]["rhythm_events"]),
                "autoCount": len(state.automatic), "isAuto": state.edits == SweepEdits(),
                "canUndo": bool(self._undo), "canRedo": bool(self._redo)}

    @Slot(int)
    def toggleSweep(self, index):
        self._change_sweeps("toggle", index)

    @Slot(str)
    def changeSweeps(self, action):
        self._change_sweeps(action)

    def _change_sweeps(self, action, index=-1):
        state = self._manifest.get("sweep_state")
        if (not state or not self._song or self._loading or self._closed or self._saving_sweep
                or self.exporting or self.live.playing):
            return
        if not state.editable:
            self.notice.emit("旧扫键标记与原谱不一致，请先检查 maidata_sweep.txt")
            return
        previous = state.edits
        if action == "toggle":
            events = self._manifest["timing"]["rhythm_events"]
            if not 0 <= index < len(events):
                return
            _, beat, marked = events[index]
            edits = previous.toggled(beat, state.automatic)
            text = "已取消扫键标记" if marked else "已标为扫键起点"
        elif action == "undo" and self._undo:
            edits, text = self._undo[-1], "已撤销扫键修改"
        elif action == "redo" and self._redo:
            edits, text = self._redo[-1], "已重做扫键修改"
        elif action == "clear":
            edits, text = SweepEdits("empty"), "已清空扫键标记，可按 Ctrl+Z 撤销"
        elif action == "auto":
            edits, text = SweepEdits(), "已恢复自动识别，可按 Ctrl+Z 撤销"
        else:
            return
        if edits == previous:
            return
        revision = self._revision
        manifest, scene = self._manifest, self._scene
        expected = manifest["sweep_revision"]
        key, difficulty = self._song["key"], self._song["difficulty"]
        self._saving_sweep = True
        self.savingSweepChanged.emit()

        def edit():
            try:
                folder = _safe_song(self.root, quote(key, safe=""))
                saved = save_sweep_edits(folder, difficulty, expected, edits)
                updated = scene.with_sweeps(edits.marked(state.automatic))
                if updated is None:
                    # 未知布局或旧版场景缺少完整外环索引时，仍能通过重新分析显示正确结果。
                    info, current, updated = _prepare_chart(self.root, key, difficulty, None)
                    if current.get("sweep_revision") != saved:
                        raise ValueError(info.get("stripError") or "谱面已变更，请按 F5 重新加载")
                else:
                    new_state = replace(state, path=sweep_json_path(folder, difficulty), edits=edits,
                                        marker_hash=marker_hash(edits.serialize(difficulty)), created=False)
                    current = {**manifest, "sweep_state": new_state, "sweep_revision": saved,
                               "timing": {**manifest["timing"], "rhythm_events": updated.events}}
                self._sweepReady.emit(revision, (current, updated, action, previous), text)
            except Exception as exc:
                self._sweepReady.emit(revision, None, str(getattr(exc, "detail", exc)))
        self._pool.submit(edit)

    @Slot(int, object, str)
    def _finish_sweep(self, revision, result, text):
        if self._closed:
            return
        if result:
            self._cached_chart.cache_clear()
        if result and revision == self._revision:
            # 保存和重建都成功才移动历史指针。切谱后返回的旧任务不更新当前界面。
            manifest, scene, action, previous = result
            if action == "undo":
                self._undo.pop()
                self._redo.append(previous)
            else:
                if action == "redo":
                    self._redo.pop()
                else:
                    self._redo.clear()
                self._undo.append(previous)
                del self._undo[:-100]
            self._manifest = manifest
            self._scene = scene
            self.sceneReady.emit(manifest, scene)
            self.sweepInfoChanged.emit()
        self._saving_sweep = False
        self.savingSweepChanged.emit()
        if revision == self._revision:
            self.notice.emit(text)

    @Slot()
    def reload(self):
        if self._song:
            self._cached_chart.cache_clear()
            self.select(self._song["key"], self._song["difficulty"])

    @Slot(result=QUrl)
    def exportFolder(self):
        movies = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)
        for directory in (self.last_export_dir, movies):
            if directory and Path(directory).is_dir():
                return QUrl.fromLocalFile(str(directory))
        return QUrl.fromLocalFile(str(Path.home()))

    @Property("QVariant", notify=coverStartChanged)
    def coverStart(self):
        if self._song:
            return self.preferences.cover_start(self._song["key"], self._song["difficulty"])
        return None

    @Slot(int, result=bool)
    def setCoverStart(self, index):
        """从当前谱面取精确落键时间，-1 表示恢复自动选段。"""
        if (self._closed or self._loading or self._saving_sweep or self.exporting
                or not self._song or self._recording):
            return False
        events = self._manifest.get("timing", {}).get("rhythm_events", ())
        if not -1 <= index < len(events):
            return False
        seconds = events[index][0] if index >= 0 else None
        self.preferences.set_cover_start(self._song["key"], self._song["difficulty"], seconds)
        self.coverStartChanged.emit()
        return True

    @Slot(QUrl, result=bool)
    def exportCovers(self, folder: QUrl):
        """后台补封面。保留上次成片的查看入口，也无需让出播放器。"""
        if (self._closed or self.exporting or self._loading or self._saving_sweep or not self._song
                or self._cover_job.get("status") == "running"):
            return False
        directory = Path(folder.toLocalFile())
        if not directory.is_absolute() or not directory.is_dir():
            self.notice.emit("封面保存目录不可用，请重新选择")
            return False
        key, difficulty = self._song["key"], self._song["difficulty"]
        start = self.coverStart
        self.last_export_dir = directory
        self._cover_job = {name: self._song[name] for name in ("title", "cover", "difficultyName", "chartType")}
        self._cover_job.update(status="running", outputDir=str(directory), song=key, difficulty=difficulty)
        self.coverJobChanged.emit()

        def run():
            try:
                from ..export_movie import export_covers
                source = _safe_song(self.root, quote(key, safe=""))
                paths = export_covers(source, difficulty, directory, keep_both=True, cover_start_seconds=start)
            except Exception as exc:
                self._coversReady.emit({}, str(exc))
            else:
                self._coversReady.emit({key: str(path) for key, path in paths.items()}, "")

        self._pool.submit(run)
        return True

    @Slot(object, str)
    def _finish_covers(self, paths, error):
        if self._closed:
            return
        self._cover_job.update(status="failed" if error else "completed", error=error,
                               coverPaths=paths, coverUrls=_cover_urls(paths))
        self.coverJobChanged.emit()
        self.notice.emit(f'{self._cover_job["title"]} · ' + ("封面导出失败" if error else "已导出两张封面"))

    @Slot(QUrl, bool, result=bool)
    @Slot(QUrl, bool, bool, result=bool)
    def export(self, folder: QUrl, overwrite: bool, keep_both: bool = False):
        if self._closed or self.exporting or self._loading or self._saving_sweep or not self._song:
            return False
        directory = Path(folder.toLocalFile())
        if not directory.is_absolute() or not directory.is_dir():
            self.notice.emit("导出目录不可用，请重新选择")
            return False
        target = movie_path(self.root / self._song["key"], self._song["difficulty"],
                            self._song["title"], output_dir=directory, kind=self._song["chartType"])
        outputs = (target, *movie_cover_paths(target).values())
        if any(path.is_dir() for path in outputs) and not keep_both:
            self.notice.emit("目录中已有同名文件夹，请选择其他导出目录")
            return False
        existing = next((path for path in outputs if path.exists()), None)
        if existing and not overwrite and not keep_both:
            self.overwriteRequested.emit(folder, str(existing))
            return False
        try:
            self._movie_options = self.movie_options()
        except ValueError as exc:
            self.notice.emit(str(exc))
            return False
        # 后台导出期间可以切歌，所有参数以点击时的谱面为准。
        self.last_export_dir = directory
        self._job = None
        self._started = monotonic()
        self._snapshot = {k: self._song[k] for k in ("title", "cover", "difficulty", "difficultyName", "chartType")}
        zoom = self._movie_options["strip_zoom"]
        settings = self.preferences.movie_settings
        display = self.exportScreen()
        size = settings.output_size((display["width"], display["height"]))
        height = (self.screen or QGuiApplication.primaryScreen()).size().height()
        self._snapshot.update(song=self._song["key"], outputDir=str(directory),
                              coverStart=self.coverStart,
                              fps=settings.fps, videoSize=f"{size[0]} × {size[1]}", keyVolume=settings.key_volume,
                              stripZoom=zoom, stripHeight=export_height(height, zoom),
                              outputName=target.name, keepBoth=not overwrite,
                              status="queued", step="正在准备录制解析界面")
        self.jobChanged.emit()
        self._handoff = self.live.before_recording()
        self._timer.start()
        self._poll()
        return True

    def _poll(self):
        if self._job is None:
            if not self._handoff.done():
                return
            try:
                self._handoff.result()
                folder = _safe_song(self.root, quote(self._snapshot["song"], safe=""))
                self._job = self._jobs.submit(folder, self._snapshot["difficulty"], movie=True,
                                              output_dir=Path(self._snapshot["outputDir"]),
                                              output_name=self._snapshot["outputName"],
                                              keep_both=self._snapshot["keepBoth"],
                                              cover_start_seconds=self._snapshot["coverStart"], **self._movie_options)
            except Exception as exc:
                self._timer.stop()
                self._snapshot.update(status="failed", error=str(exc))
                self.jobChanged.emit()
                return
        snapshot = self._job.to_dict()
        for key in ("title", "cover", "difficultyName", "chartType", "outputDir", "outputName",
                    "keepBoth", "stripZoom", "stripHeight", "coverStart", "fps", "videoSize", "keyVolume"):
            snapshot[key] = self._snapshot[key]
        snapshot["elapsed"] = int(monotonic() - self._started)
        snapshot["stopping"] = self._snapshot.get("stopping", False)
        snapshot["logs"] = snapshot["logs"][-80:]
        snapshot["coverUrls"] = _cover_urls(snapshot.get("coverPaths", {}))
        if snapshot == self._snapshot:
            return
        self._snapshot = snapshot
        if not self.exporting:
            self._timer.stop()
        self.jobChanged.emit()
        if snapshot["status"] == "completed":
            result = ("视频已导出，请检查封面" if snapshot.get("coverWarning") else
                      "视频和两张封面已导出" if snapshot["coverUrls"] else "节奏解析视频已导出")
            self.notice.emit(f'{snapshot["title"]} · {result}')
        elif snapshot["status"] == "failed":
            self.notice.emit("视频导出失败，请查看详情")

    @Slot()
    def cancel(self):
        if self.batch.running or not self.exporting or self._snapshot.get("stopping"):
            return
        if self._job is None:
            self._timer.stop()
            self._snapshot.update(status="cancelled")
        else:
            self._snapshot.update(stopping=True)
            self._pool.submit(self._jobs.cancel, self._job.id)
        self.jobChanged.emit()

    @Slot()
    def openMovie(self):
        if self._snapshot.get("status") != "completed":
            return
        path = Path(self._snapshot.get("moviePath") or "")
        if not path.is_file() or path.suffix.lower() != ".mp4":
            self.notice.emit("未找到导出的视频，请重新导出")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.notice.emit("无法播放视频，请打开输出目录")

    @Slot(str)
    @Slot(str, bool)
    def openCover(self, ratio, covers_only=False):
        job = self._cover_job if covers_only else self._snapshot
        if job.get("status") != "completed":
            return
        path = Path(job.get("coverPaths", {}).get(ratio, ""))
        if not path.is_file() or path.suffix.lower() != ".jpg":
            self.notice.emit("未找到这张封面，请检查导出目录")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.notice.emit("无法打开封面，请打开导出目录")

    @Slot(str)
    def openFolder(self, which):
        path = self.root
        if which == "output" and self._snapshot.get("moviePath"):
            path = Path(self._snapshot["moviePath"]).parent
        elif which == "covers" and self._cover_job.get("outputDir"):
            path = Path(self._cover_job["outputDir"])
        elif which == "batch" and self.batch.state.get("outputDir"):
            path = Path(self.batch.state["outputDir"])
        elif which == "song" and self._song:
            path = self.root / self._song["key"]
        if not path.is_dir() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.notice.emit("无法打开目录")

    @Slot()
    def close(self):
        if not self._closed:
            self._closed = True
            self.preferences.flush()
            self._timer.stop()
            self.batch.close()
            self.live.close()
            self._jobs.shutdown()
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._cached_chart.cache_clear()
