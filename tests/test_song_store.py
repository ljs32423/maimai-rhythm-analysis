"""本地歌曲文件访问与原子写入。"""
import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mra.song_store import _atomic_text, _safe_song


class SongStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_atomic_text_reports_real_error_when_cleanup_fails(self):
        """写入失败时，临时文件清理失败不能掩盖真正的 os.replace 错误。"""
        # 写入失败时，临时文件清理失败不能掩盖真正的错误
        def bad_replace(*args, **kwargs):
            raise OSError("simulated replace failure")

        def bad_unlink(self, *args, **kwargs):
            raise OSError("simulated cleanup failure")

        with mock.patch("mra.song_store.os.replace", bad_replace), \
             mock.patch.object(Path, "unlink", bad_unlink):
            with self.assertRaises(OSError) as context:
                _atomic_text(self.root / "dummy.txt", "x")
        self.assertIn("replace failure", str(context.exception))

    def test_atomic_text_retries_transient_replace_lock(self):
        """对瞬时文件占用自动重试，第三次成功后写入内容。"""
        target = self.root / "retry.txt"
        real_replace = os.replace
        attempts = 0

        def flaky_replace(source, destination):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise PermissionError(errno.EACCES, "simulated file lock")
            return real_replace(source, destination)

        with mock.patch("mra.song_store.os.replace", flaky_replace):
            _atomic_text(target, "saved", backup=False)

        self.assertEqual(attempts, 3)
        self.assertEqual(target.read_text(encoding="utf-8"), "saved")

    def test_atomic_text_does_not_reuse_legacy_pid_temp_file(self):
        """写入不使用旧进程遗留的 pid 临时文件，遗留文件保持原样。"""
        target = self.root / "fresh.txt"
        legacy_temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        legacy_temp.write_text("orphaned", encoding="utf-8")

        _atomic_text(target, "saved", backup=False)

        self.assertEqual(target.read_text(encoding="utf-8"), "saved")
        self.assertEqual(legacy_temp.read_text(encoding="utf-8"), "orphaned")

    def test_song_resolution_rejects_parent_traversal(self):
        """越界歌曲路径（父目录穿越）必须被 _safe_song 以 ValueError 拒绝。"""
        with self.assertRaises(ValueError):
            _safe_song(self.root, "..")
