"""QML 的本地编辑接口，和 Web 入口共用按难度检查、重排、备份与原子保存。"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from ..config import config_path, load_config, save_config
from ..difficulty import difficulty_name, meter_file_path
from ..ffmpeg_capabilities import detect_capabilities
from ..meter import MeterMap
from ..sweeps import sweep_revision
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
        revision = (sweep_revision(song, difficulty) if tab else
                    _revision(song / "maidata.txt", meter_file_path(song, difficulty)))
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
                revision = result["revision"]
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
