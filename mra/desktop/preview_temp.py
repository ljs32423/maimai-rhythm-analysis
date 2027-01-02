"""只回收预览会话生成的文件，不递归清理 TEMP。"""
from __future__ import annotations

from contextlib import suppress
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import wave

from ..file_retry import retry_file_operation
from ..song_library import PROJECT_ROOT


_OWNER = ".mra-preview"
_MAGIC = b"MRA preview 1\n"
_LEGACY_AGE = 24 * 60 * 60
_MIX = "mra-preview-"
_NAMES = {
    _MIX: re.compile(r"[ab]\.wav"),
}


def _locations():
    # 单文件启动器已选好当前用户可写的缓存盘。源码和 ZIP 版优先就近存放。
    if cache := os.environ.get("MRA_CACHE_ROOT"):
        yield Path(cache) / "temp"
    elif os.name == "nt" and PROJECT_ROOT.drive.lower() != os.environ.get("SystemDrive", "C:").lower():
        yield PROJECT_ROOT / ".cache" / "preview"
    yield Path(tempfile.gettempdir())


def _regular(path: Path, *, directory=False) -> bool:
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _unused(path: Path) -> bool:
    if os.name != "nt":
        return False
    import _winapi as win

    # 共享模式为 0。预览进程还持有标记或 BASS 还在读音轨时，打开会失败。
    handle = win.CreateFile(str(path), win.GENERIC_READ, 0, win.NULL, win.OPEN_EXISTING, 0, win.NULL)
    win.CloseHandle(handle)
    return True


def _legacy_mix(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as sound:
            return (sound.getnchannels(), sound.getframerate(), sound.getsampwidth()) == (2, 48000, 2)
    except (EOFError, ValueError, wave.Error):
        return False


def _remove(folder: Path, *, ours=False):
    prefix = folder.name[:-8]
    if (prefix not in _NAMES or not re.fullmatch(r"[a-z0-9_]{8}", folder.name[-8:])
            or not _regular(folder, directory=True)):
        return
    files = {path.name: path for path in folder.iterdir()}
    if not all(_regular(p) for p in files.values()):
        return
    owner = files.pop(_OWNER, None)
    if not all(_NAMES[prefix].fullmatch(name) for name in files):
        return
    if owner:
        if not ours and not _unused(owner):
            return
        if owner.stat().st_size != len(_MAGIC) or owner.read_bytes() != _MAGIC:
            return
    else:
        # 兼容没有标记的老目录。只接受一天前的空目录或原格式的预览混音。
        cutoff = time.time() - _LEGACY_AGE
        if (prefix != _MIX or ours or folder.stat().st_mtime > cutoff or
                any(p.stat().st_mtime > cutoff or not _legacy_mix(p) for p in files.values())):
            return
    if not ours and not all(_unused(p) for p in files.values()):
        return
    for path in files.values():
        path.unlink()
    if owner:
        owner.unlink()
    folder.rmdir()


def clear_stale_previews():
    if os.name != "nt":
        return
    for root in _locations():
        with suppress(OSError):
            if not _regular(root, directory=True):
                continue
            for folder in root.glob("mra-*"):
                if folder.name[:-8] in _NAMES:
                    with suppress(OSError):
                        _remove(folder)


class PreviewDirectory:
    def __init__(self, *, prefix=_MIX):
        if prefix not in _NAMES:
            raise ValueError("未知预览目录类型")
        for root in _locations():
            try:
                root.mkdir(parents=True, exist_ok=True)
                if not _regular(root, directory=True):
                    continue
                folder = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
            except OSError:
                continue
            try:
                self._lease = (folder / _OWNER).open("xb")
                self._lease.write(_MAGIC)
                self._lease.flush()
            except OSError:
                if hasattr(self, "_lease"):
                    self._lease.close()
                    with suppress(OSError):
                        (folder / _OWNER).unlink()
                    del self._lease
                with suppress(OSError):
                    folder.rmdir()
                continue
            self.name = str(folder)
            return
        raise OSError("没有可写的预览临时目录")

    def __enter__(self):
        return self.name

    def __exit__(self, *_):
        self.cleanup()

    def discard_previous_mix(self, current: Path):
        """仅在新音轨加载成功后回收另一槽位。播放器尚未释放旧音轨时保留它。"""
        folder = Path(self.name)
        if (self._lease.closed or folder.name[:-8] != _MIX or current.parent != folder
                or not _NAMES[_MIX].fullmatch(current.name)):
            return
        previous = folder / ("b.wav" if current.name == "a.wav" else "a.wav")
        with suppress(OSError):
            if _regular(folder, directory=True) and _regular(previous) and _unused(previous):
                previous.unlink()

    def cleanup(self):
        self._lease.close()
        with suppress(OSError):
            retry_file_operation(lambda: _remove(Path(self.name), ours=True))
