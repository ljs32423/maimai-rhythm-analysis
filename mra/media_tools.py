"""查找播放器自带或系统安装的媒体工具。"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
from typing import Iterable, Sequence

from .song_library import PROJECT_ROOT


def _tool_roots() -> list[Path]:
    """按共享工具目录、项目工具目录的优先级返回去重后的绝对路径。"""
    roots = [
        PROJECT_ROOT.parent / "required-programs" / ".tools",
        PROJECT_ROOT / ".tools",
    ]
    unique: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def _versioned_candidates(root: Path, family: str, executable: str) -> Iterable[Path]:
    """按版本目录名倒序枚举可执行文件候选；这里按名称排序，不解析语义版本。"""
    base = root / family
    if not base.is_dir():
        return ()
    return (
        path / executable
        for path in sorted(base.iterdir(), reverse=True)
        if path.is_dir()
    )


def find_binary(tool: str, extra_roots: Sequence[str | Path] = ()) -> str | None:
    """定位工具：环境变量覆盖 → 附加/发行包目录 → Majdata 内置目录 → PATH。

    tool 是不带扩展名的工具名，如 ffmpeg 或 ffprobe。只检查文件存在，
    不在此执行工具；未找到返回 None，Windows 的 .exe 后缀由函数补齐。
    """
    env_name = f"MRA_{tool.upper()}"
    override = os.environ.get(env_name)
    if override and Path(override).is_file():
        return str(Path(override).resolve())

    executable = f"{tool}.exe" if os.name == "nt" else tool
    roots = [Path(root) for root in extra_roots] + _tool_roots()
    for root in roots:
        direct = root / executable
        if direct.is_file():
            return str(direct.resolve())
        for family in ("ffmpeg", "ffprobe"):
            for candidate in _versioned_candidates(root, family, executable):
                if candidate.is_file():
                    return str(candidate.resolve())
        for family in ("majdataviewx", "majdata"):
            base = root / family
            if not base.is_dir():
                continue
            for version in sorted(base.iterdir(), reverse=True):
                candidates = (
                    version / executable,
                    version / "MajdataView_Data" / "StreamingAssets" / executable,
                    version / "Majdata" / "MajdataView_Data" / "StreamingAssets" / executable,
                )
                for candidate in candidates:
                    if candidate.is_file():
                        return str(candidate.resolve())
    return shutil.which(executable) or shutil.which(tool)


def require_binary(tool: str, extra_roots: Sequence[str | Path] = ()) -> str:
    """返回必需工具路径，找不到时抛出带配置提示的 FileNotFoundError。"""
    result = find_binary(tool, extra_roots)
    if result:
        return result
    raise FileNotFoundError(f"未找到 {tool}；请使用发行包或设置 MRA_{tool.upper()}")
