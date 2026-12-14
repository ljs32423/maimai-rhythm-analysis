"""在隔离的歌曲目录和配置中测试桌面编辑，避免启动 HTTP 服务。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mra.config import save_config
from mra.desktop.editor import Editor
from mra.difficulty import meter_file_path, sweep_maidata_path


CHART = """&title=歌曲
&wholebpm=150
&first=0
&lv_5=13+
&inote_5=(150){4}1,2,3,4,5,6,E
&lv_6=14
&inote_6=(150){4}5,6,7,8,E
"""


class DesktopEditorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.song = root / "曲库 %20"
        self.song.mkdir()
        self.source = self.song / "maidata.txt"
        self.source.write_text(CHART, encoding="utf-8")
        self.editor = Editor(root)
        self.config = root / "config.json"
        env = patch.dict(os.environ, MRA_CONFIG=str(self.config))
        env.start()
        self.addCleanup(env.stop)

    def test_load_is_read_only_and_scoped_to_song_and_difficulty(self):
        self.assertEqual(self.editor.loadChart(self.song.name, 5, 0)["default"], "4/4")
        self.assertIn("&inote_5=", self.editor.loadChart(self.song.name, 5, 1)["content"])
        self.assertIn("error", self.editor.loadChart(self.song.name, 4, 0))
        self.assertIn("error", self.editor.loadChart("../bad", 5, 1))
        self.assertEqual(list(self.song.iterdir()), [self.source])

    def test_meter_validation_backup_and_sweep_reflow(self):
        name = self.song.name
        meter = meter_file_path(self.song, 5)
        data = self.editor.loadChart(name, 5, 0)
        data["sections"][0]["signature"] = "4/3"
        self.assertIn("error", self.editor.saveChart(name, 5, 0, data["revision"], data))
        self.assertFalse(meter.exists())
        data["sections"][0]["signature"] = "3/4"
        data = self.editor.saveChart(name, 5, 0, data["revision"], data)
        before = meter.read_bytes()
        self.assertIn("1,2,3,\n", self.editor.loadChart(name, 5, 1)["content"])
        data["sections"].append({"start_beat": 3, "signature": "2/4"})
        saved = self.editor.saveChart(name, 5, 0, data["revision"], data)
        self.assertEqual(saved["sections"][1]["signature"], "2/4")
        self.assertEqual(meter.with_suffix(".json.bak").read_bytes(), before)

    def test_first_edit_seeds_sweeps_without_writing_and_respects_manual_removal(self):
        self.source.write_text(CHART.replace("{4}1,2,3,4,5,6", "{24}8,1,2,,,5"), encoding="utf-8")
        name = self.song.name
        data = self.editor.loadChart(name, 5, 1)
        self.assertIn("8/S,1,2", data["content"])
        self.assertEqual(data["markers"], 1)
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        data["content"] = data["content"].replace(",,,5,", ",,,5/S,")
        saved = self.editor.saveChart(name, 5, 1, data["revision"], data)
        self.assertEqual(saved["markers"], 2)
        saved["content"] = saved["content"].replace("/S", "")
        self.editor.saveChart(name, 5, 1, saved["revision"], saved)
        self.assertEqual(self.editor.loadChart(name, 5, 1)["markers"], 0)

    def test_sweep_rejects_note_changes_and_stale_edits(self):
        name = self.song.name
        data = self.editor.loadChart(name, 5, 1)
        content = data["content"]
        self.assertNotIn("&inote_6=", content)
        data["content"] = content.replace("1,2,", "1,3,")
        self.assertIn("error", self.editor.saveChart(name, 5, 1, data["revision"], data))
        self.assertFalse(sweep_maidata_path(self.song, 5).exists())
        data["content"] = content.replace("1,2,", "1/S,2,")
        saved = self.editor.saveChart(name, 5, 1, data["revision"], data)
        self.assertEqual(saved["markers"], 1)
        data["content"] = content
        self.assertIn("error", self.editor.saveChart(name, 5, 1, data["revision"], data))
        self.assertEqual(self.editor.loadChart(name, 5, 1)["content"], saved["content"])
        self.assertFalse(sweep_maidata_path(self.song, 6).exists())
        self.assertEqual(self.source.read_text(encoding="utf-8"), CHART)

    def test_settings_preserve_other_fields_and_check_revision(self):
        save_config({"songs_root": "库", "web": {"port": 4100}, "extra": 7})
        data = self.editor.loadSettings()
        data["fps"] = "180"
        self.assertIn("error", self.editor.saveSettings(data["revision"], data))
        data["fps"] = "120"
        result = self.editor.saveSettings(data["revision"], data)
        self.assertEqual(result["fps"], 120)
        self.assertIn("error", self.editor.saveSettings(data["revision"], data))
        raw = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((raw["songs_root"], raw["web"]["port"], raw["extra"]), ("库", 4100, 7))
        self.config.write_text("invalid", encoding="utf-8")
        self.assertIn("error", self.editor.loadSettings())
        self.assertIn("error", self.editor.saveSettings(result["revision"], data))
        self.assertEqual(self.config.read_text(encoding="utf-8"), "invalid")
