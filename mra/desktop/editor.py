"""QML 的本地编辑接口，和 Web 入口共用按难度检查、重排、备份与原子保存。"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from ..config import config_path, load_config, save_config
from ..difficulty import difficulty_name, meter_file_path, sweep_maidata_path
from ..ffmpeg_capabilities import detect_capabilities
from ..meter import MeterMap
from ..simai_parser import NoteType, parse_maidata_content
from ..sweep_marks import (EVENT_MATCH_TOLERANCE_SEC, extract_sweep_difficulty, mark_sweeps,
                           sweep_maidata_semantically_equal)
from ..web_app import _safe_song, read_meter, read_sweep, write_meter, write_sweep


def _revision(*paths: Path) -> str:
    """用文件内容检测外部修改。文件不存在与文件为空分开处理。"""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(str(path).encode("utf-8"))
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _error(exc: Exception) -> dict:
    return {"error": str(getattr(exc, "detail", exc)) or type(exc).__name__}


def sweep_revision(folder: Path, difficulty: int) -> str:
    return _revision(folder / "maidata.txt", sweep_maidata_path(folder, difficulty),
                     meter_file_path(folder, difficulty))


def edit_sweep_at(folder: Path, difficulty: int, revision: str, seconds: float, marked: bool):
    """在后台只改动选中的节奏点，沿用文本编辑器的校验、原子替换和备份。"""
    def check_version():
        if revision != sweep_revision(folder, difficulty):
            raise ValueError("谱面或标记已在其他窗口修改，请按 F5 重新加载后再编辑")

    check_version()
    source = extract_sweep_difficulty((folder / "maidata.txt").read_text(encoding="utf-8"), difficulty)
    data = read_sweep(folder, difficulty)
    content = data["content"]
    if data["exists"] and not sweep_maidata_semantically_equal(source, content):
        raise ValueError("人工扫键文件与当前谱面不一致，请先检查扫键文本")
    song = parse_maidata_content(content)
    updated = mark_sweeps(content, difficulty, song.bpm, [seconds], remove=marked)
    notes = parse_maidata_content(updated).charts[difficulty].notes
    has_marker = any(n.note_type == NoteType.SWEEP_MARKER and
                     abs(n.time_sec - seconds) <= EVENT_MATCH_TOLERANCE_SEC for n in notes)
    if content == updated or has_marker == marked:
        raise ValueError("无法精确定位这个扫键，请使用扫键文本编辑器")
    check_version()
    write_sweep(folder, difficulty, updated)


class Editor(QObject):
    probeFinished = Signal(str)

    def __init__(self, songs_root: Path, parent=None):
        super().__init__(parent)
        self._root = Path(songs_root).resolve()

    def _resolve(self, song_id: str, difficulty: int, tab: int) -> tuple[Path, str]:
        # 桌面传入原始文件夹名，保护名字中的字面量 %20 等字符。
        song = _safe_song(self._root, quote(song_id, safe=""))
        if tab not in (0, 1):
            raise ValueError("未知编辑类型")
        output = (meter_file_path, sweep_maidata_path)[tab](song, difficulty)
        revision = _revision(song / "maidata.txt", output)
        return song, revision

    @Slot(str, int, int, result="QVariantMap")
    def loadChart(self, song_id: str, difficulty: int, tab: int) -> dict:
        try:
            song, revision = self._resolve(song_id, difficulty, tab)
            if tab == 0:
                data = read_meter(song, difficulty)["data"]
                # 同时支持旧版逐小节 measures 和新版 sections。
                result = MeterMap.from_dict(data).to_dict(difficulty)
            else:
                result = read_sweep(song, difficulty)
            return {**result, "label": difficulty_name(difficulty), "revision": revision}
        except Exception as exc:
            return _error(exc)

    @Slot(str, int, int, str, "QVariantMap", result="QVariantMap")
    def saveChart(self, song_id: str, difficulty: int, tab: int,
                  revision: str, data: dict) -> dict:
        try:
            song, current = self._resolve(song_id, difficulty, tab)
            if current != revision:
                return {"error": "文件已被其他程序修改。请保留所需改动，关闭后重新打开。"}
            if tab == 0:
                for row in data["sections"]:
                    if not math.isfinite(float(row["start_beat"])):
                        raise ValueError("起始拍必须是有效数字")
                result = write_meter(song, difficulty, data)["data"]
            else:
                result = write_sweep(song, difficulty, data["content"])
            _, new_revision = self._resolve(song_id, difficulty, tab)
            return {**result, "label": difficulty_name(difficulty), "revision": new_revision}
        except Exception as exc:
            return _error(exc)

    @Slot(result="QVariantMap")
    def loadSettings(self) -> dict:
        try:
            path = config_path()
            revision = _revision(path)
            data, warnings = load_config(path)
            if warnings:
                return {"error": "\n".join(warnings)}
            return {**data["recording"], "encoder": data["encoder"], "revision": revision}
        except Exception as exc:
            return _error(exc)

    @Slot(str, "QVariantMap", result="QVariantMap")
    def saveSettings(self, revision: str, params: dict) -> dict:
        try:
            path = config_path()
            if _revision(path) != revision:
                return {"error": "配置文件已变更，请重新打开设置。"}
            data, warnings = load_config(path)
            if warnings:
                return {"error": "\n".join(warnings)}
            data["encoder"] = params["encoder"]
            for key in ("width", "height", "fps", "quality"):
                data["recording"][key] = params[key]
            save_config(data, path)
            return self.loadSettings()
        except Exception as exc:
            return _error(exc)

    @Slot()
    def probeEncoders(self) -> None:
        """实际试编码需要数秒，不能占用 QML 主线程。"""
        def probe():
            try:
                caps = detect_capabilities(preference="auto", refresh=True)
                available = [item.name for item in caps.encoders if item.available]
                message = "可用编码器  " + "、".join(available) if available else "没有可用的编码器"
            except Exception as exc:
                message = str(exc)
            self.probeFinished.emit(message)

        QThreadPool.globalInstance().start(probe)
