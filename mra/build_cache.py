"""按歌曲和难度保存增量构建记录，以输入指纹和输出内容判断是否可复用。

小文件使用完整 SHA-256；大媒体使用大小、修改时间和首尾采样降低扫描开销。
缓存仅描述已有产物，不负责生成产物；记录损坏或版本不兼容时按未命中处理。

职责划分：sha256_file / file_fingerprint / media_fingerprint /
fingerprint_digest 负责计算各类输入与输出指纹；BuildCache 负责把
“输入指纹 + 输出内容指纹”持久化到 outputs/<难度>/.build-cache.json
（位置由 difficulty 模块的 difficulty_output_dir 决定），供本包各构建流程
（如 visualize.process_song、align_audio 等）按难度与产物类别查询复用。
关键约定：内容判断一律基于内容而非修改时间；update 只登记已实际生成且
完整的输出集合；matches 要求记录与磁盘现状完全一致才算命中。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

from .difficulty import difficulty_output_dir


# 缓存结构或指纹语义改变时递增，使旧记录自动失效。
BUILD_CACHE_VERSION = 2
# 大媒体“首尾采样”每端读取的字节数（1 MiB），见 media_fingerprint。
_MEDIA_SAMPLE_BYTES = 1024 * 1024


def sha256_file(path: str | Path) -> str | None:
    """分块计算文件摘要；路径不是普通文件时返回 None，避免一次读入全部内容。"""
    source = Path(path)
    if not source.is_file():
        return None
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        # 逐 1 MiB 分块更新摘要，避免把整个文件一次读入内存。
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_fingerprint(path: str | Path) -> dict[str, Any]:
    """为谱面、配置或生成结果计算完整内容指纹；不以修改时间代替内容判断。"""
    source = Path(path)
    if not source.is_file():
        return {"exists": False}
    stat = source.stat()
    return {
        "exists": True,
        "size": stat.st_size,
        "sha256": sha256_file(source),
    }


def media_fingerprint(path: str | Path | None) -> dict[str, Any]:
    """用元数据和首尾各 1 MiB 的摘要快速识别大媒体文件。

    首尾采样可发现保留时间戳但采样区域已改变的替换文件；它不是完整性校验，
    无法识别大小、时间戳、首尾均相同且只有中间内容变化的情况。
    None 或文件不存在时统一返回缺失标记，便于纳入同一输入指纹。
    """
    if path is None:
        return {"exists": False}
    source = Path(path)
    if not source.is_file():
        return {"exists": False}
    stat = source.stat()
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        # 先读头部 1 MiB 入摘要；只有文件大于采样长度时才补读尾部。
        head = stream.read(_MEDIA_SAMPLE_BYTES)
        digest.update(head)
        if stat.st_size > _MEDIA_SAMPLE_BYTES:
            # 定位到“末尾 1 MiB 的起点”。大小介于 1~2 MiB 时首尾会部分重叠，
            # 但结果仍确定（同一文件重复计算一致），故无需特判。
            stream.seek(max(0, stat.st_size - _MEDIA_SAMPLE_BYTES))
            digest.update(stream.read(_MEDIA_SAMPLE_BYTES))
    return {
        "exists": True,
        "name": source.name,
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sample_sha256": digest.hexdigest(),
    }


def fingerprint_digest(payload: Any) -> str:
    """对可 JSON 序列化的输入描述求摘要，固定键顺序和分隔符以保证结果稳定。"""
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class BuildCache:
    """管理单个难度的构建记录；update 暂存变更，save 再原子替换磁盘文件。"""

    def __init__(self, song_dir: str | Path, difficulty: int) -> None:
        """定位 outputs/<难度>/.build-cache.json，加载失败时从空缓存开始。"""
        self.song_dir = Path(song_dir).resolve()
        self.difficulty = int(difficulty)
        self.path = difficulty_output_dir(self.song_dir, self.difficulty) / ".build-cache.json"
        # _data 为内存中的缓存记录；_dirty 标记存在尚未 save() 落盘的变更。
        self._data = self._load()
        self._dirty = False

    def _load(self) -> dict[str, Any]:
        """仅接受当前版本及预期字典结构，避免旧记录影响本次构建。"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            data = {}
        if (
            not isinstance(data, dict)
            or data.get("version") != BUILD_CACHE_VERSION
            or not isinstance(data.get("artifacts"), dict)
        ):
            return {"version": BUILD_CACHE_VERSION, "artifacts": {}}
        return data

    def matches(
        self,
        artifact: str,
        fingerprint: str,
        outputs: Iterable[str | Path],
    ) -> bool:
        """输入指纹及所有输出的路径、顺序和完整内容均一致时才返回 True。

        即使输入没变，产物被删除、手动修改或截断，也必须重新生成。
        """
        paths = [Path(output) for output in outputs]
        if not paths or not all(path.is_file() for path in paths):
            return False
        entry = self._data["artifacts"].get(artifact)
        if not isinstance(entry, dict) or entry.get("fingerprint") != fingerprint:
            return False
        recorded_outputs = entry.get("outputs")
        if not isinstance(recorded_outputs, list) or len(recorded_outputs) != len(paths):
            return False
        for path, recorded in zip(paths, recorded_outputs):
            if not isinstance(recorded, dict):
                return False
            if recorded.get("path") != self._display_path(path):
                return False
            if recorded.get("content") != file_fingerprint(path):
                return False
        return True

    def update(
        self,
        artifact: str,
        fingerprint: str,
        outputs: Iterable[str | Path],
    ) -> None:
        """为已经生成的完整输出集合登记指纹；输出缺失时不写入成功记录。"""
        paths = [Path(output) for output in outputs]
        if not paths or not all(path.is_file() for path in paths):
            return
        self._data["artifacts"][artifact] = {
            "fingerprint": fingerprint,
            "outputs": [
                {
                    "path": self._display_path(path),
                    "content": file_fingerprint(path),
                }
                for path in paths
            ],
        }
        self._dirty = True

    def _display_path(self, path: Path) -> str:
        """当前歌曲目录内的产物记录相对路径，整曲移动后仍可比较；目录外保留绝对路径。"""
        try:
            return path.resolve().relative_to(self.song_dir).as_posix()
        except ValueError:
            return str(path.resolve())

    def save(self) -> None:
        """有变更时将完整 JSON 写入同目录临时文件，再一次替换正式缓存。"""
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(self._data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                # 先把用户态与系统缓冲写出，再替换文件，降低中断留下半份 JSON 的风险。
                os.fsync(stream.fileno())
            # 同目录原子替换：读者要么看到旧缓存，要么看到完整的新缓存。
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        self._dirty = False
