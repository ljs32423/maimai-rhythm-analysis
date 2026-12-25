"""在临时工程内检查桌面播放器的首次准备与离线运行。"""
import hashlib
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from mra import majdata_runtime as runtime


class MajdataRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "工程 #1"
        self.tools = self.root / ".tools"
        self.home = self.tools / runtime.VIEWER
        payload = BytesIO()
        with ZipFile(payload, "w") as archive:
            for name in runtime.REQUIRED:
                archive.writestr(name, b"ok")
            archive.writestr("MajdataEdit-Neo.exe", b"editor")
            archive.writestr("Avalonia.dll", b"editor library")
        self.payload = payload.getvalue()
        self.enterContext(patch.object(runtime, "ROOT", self.root))
        self.enterContext(patch.object(runtime, "SHA256", hashlib.sha256(self.payload).hexdigest()))
        self.fetch = self.enterContext(patch("urllib.request.urlopen", return_value=BytesIO(self.payload)))

    def test_first_run_keeps_only_player_and_next_run_is_offline(self):
        steps = []
        home = runtime.prepare_source(self.tools, steps.append)
        self.assertEqual(home, self.home)
        self.assertTrue(any("下载" in text for text in steps))
        self.assertEqual(steps[-1], "")
        self.assertFalse((home / "MajdataEdit-Neo.exe").exists())
        self.assertFalse((home / "Avalonia.dll").exists())
        self.assertEqual(runtime.prepare_source(self.tools), home)
        self.fetch.assert_called_once()
        self.assertEqual(list(home.parent.iterdir()), [home])

    def test_offline_zip_and_existing_editor_are_preserved(self):
        cache = self.tools / "downloads" / f"MajdataViewX-{runtime.VERSION}.zip"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(self.payload)
        original = runtime.prepare_source(self.tools, lambda _: None, offline=True)
        editor = original / "MajdataEdit-Neo.exe"
        editor.write_bytes(b"keep")
        isolated = runtime.prepare_source(self.tools, lambda _: None, offline=True)
        self.assertNotEqual(original, isolated)
        self.assertFalse((isolated / editor.name).exists())
        self.assertEqual(editor.read_bytes(), b"keep")
        self.assertEqual(cache.read_bytes(), self.payload)
        self.fetch.assert_not_called()

    def test_bad_download_or_cancellation_leaves_no_partial_viewer(self):
        with self.assertRaises(FileNotFoundError):
            runtime.prepare_source(self.tools, offline=True)
        self.fetch.assert_not_called()
        self.fetch.return_value = BytesIO(b"corrupt")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            runtime.prepare_source(self.tools, lambda _: None)
        self.assertFalse(list(self.home.parent.iterdir()))

        self.fetch.return_value = BytesIO(self.payload)

        def cancel():
            if self.fetch.call_count == 2:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            runtime.prepare_source(self.tools, lambda _: None, cancel)
        self.assertFalse(list(self.home.parent.iterdir()))

    @unittest.skipUnless(os.name == "nt", "Windows 桌面运行环境")
    def test_bundle_uses_its_own_viewer_even_with_environment_override(self):
        source = runtime.prepare_source(self.tools, lambda _: None)
        bundle = self.root.parent / "required-programs" / ".tools" / runtime.VIEWER
        bundle.parent.mkdir(parents=True)
        runtime._copy_player(source, bundle)
        self.fetch.reset_mock()
        with patch.dict(os.environ, {"MAJDATA_HOME": str(source)}):
            self.assertEqual(runtime.require_viewer(), bundle)
            (bundle / "SFX" / "tap_perfect.wav").unlink()
            with self.assertRaisesRegex(FileNotFoundError, "tap_perfect.wav"):
                runtime.require_viewer()
        self.fetch.assert_not_called()
