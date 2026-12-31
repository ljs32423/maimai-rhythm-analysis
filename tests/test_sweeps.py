"""按拍位保存的扫键修正只在隔离曲库中测试。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mra.song_store import EditConflict

from mra.difficulty import sweep_json_path, sweep_maidata_path, sweep_source_path
from mra.simai_parser import parse_maidata
from mra.sweeps import SweepEdits, apply_sweep_marks, beat_key, sweep_revision
from mra.visualize import compute_rhythm_events
from mra.song_store import read_sweep_points, save_sweep_edits, write_sweep_points


SCORE = """&title=测试
&wholebpm=120
&lv_5=13
&inote_5=(120){24}8,1,2,,,(240){4}4/5,6,7,E
&lv_6=14
&inote_6=(120){4}1,2,3,E
"""


class SweepStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "maidata.txt"
        self.source.write_text(SCORE, encoding="utf-8")
        self.path = sweep_json_path(self.root, 5)
        self.legacy = sweep_maidata_path(self.root, 5)

    def load(self):
        events = compute_rhythm_events(parse_maidata(str(self.source)).charts[5])
        state = apply_sweep_marks(events, self.root, 5)
        return state, [beat_key(e["beat"]) for e in events if e["is_sweep_start"]]

    def legacy_text(self, text):
        self.legacy.parent.mkdir(parents=True, exist_ok=True)
        self.legacy.write_text(text.split("&lv_6")[0], encoding="utf-8")

    def test_auto_read_only_and_round_trip(self):
        state, marked = self.load()
        self.assertEqual(marked, [0])
        self.assertEqual(state.edits, SweepEdits())
        self.assertFalse((self.root / "outputs").exists())
        added = state.edits.toggled(1 / 6, state.automatic)
        edits = added.toggled(0, state.automatic)
        rev = save_sweep_edits(self.root, 5, sweep_revision(self.root, 5), edits)
        self.assertEqual(self.load()[1], [beat_key(1 / 6)])
        self.assertEqual(json.loads(self.path.read_text())["removed"], [0])
        self.assertFalse(self.legacy.exists())
        self.assertFalse(sweep_json_path(self.root, 6).exists())
        before = self.path.read_bytes()
        save_sweep_edits(self.root, 5, rev, SweepEdits("empty"))
        self.assertEqual(self.load()[1], [])
        self.assertEqual(self.path.with_suffix(".json.bak").read_bytes(), before)
        with self.assertRaises(EditConflict) as error:
            save_sweep_edits(self.root, 5, rev, added)
        self.assertEqual(error.exception.args[0], "谱面或标记已在其他窗口修改，请重新加载后再编辑")
        self.assertEqual(self.load()[1], [])
        self.assertEqual(self.source.read_text(encoding="utf-8"), SCORE)

    def test_migration_preserves_old_bytes_and_manual_toggles(self):
        self.legacy_text(SCORE.replace("4/5,6", "4/5/S,6"))
        before = self.legacy.read_bytes()
        state, marked = self.load()
        self.assertEqual(marked, [beat_key(5 / 6)])
        self.assertEqual(state.edits.added, set(marked))
        self.assertEqual(state.edits.removed, {0})
        self.assertTrue(state.created)
        self.assertEqual(self.legacy.read_bytes(), before)
        self.assertEqual(sweep_source_path(self.root, 5), self.path)
        rev = sweep_revision(self.root, 5)
        self.legacy_text(SCORE)
        self.assertEqual(rev, sweep_revision(self.root, 5))
        self.assertEqual(self.load()[1], marked)
        save_sweep_edits(self.root, 5, rev, SweepEdits())
        self.assertEqual(self.load()[1], [0])
        self.assertFalse(self.load()[0].created)

    def test_migration_keeps_intentional_empty_and_never_replaces_concurrent_edits(self):
        self.legacy_text(SCORE)
        state, marked = self.load()
        self.assertEqual((state.edits.base, marked), ("empty", []))
        self.path.unlink()

        def concurrent(path, content):
            path.write_text(SweepEdits().serialize(5), encoding="utf-8")
            return False

        with patch("mra.sweeps._publish_new_sweep_file", side_effect=concurrent):
            self.assertEqual(self.load()[1], [0])

    def test_read_only_and_stale_legacy_do_not_lose_input(self):
        self.legacy_text(SCORE)
        with patch("mra.sweeps._publish_new_sweep_file", side_effect=PermissionError("只读")):
            state, marked = self.load()
            self.assertEqual(marked, [])
            self.assertTrue(state.warnings)
            self.assertFalse(self.path.exists())
        self.legacy_text(SCORE.replace("4/5,6", "4/5/S,7"))
        before = self.legacy.read_bytes()
        state, _ = self.load()
        self.assertFalse(state.editable)
        self.assertTrue(state.warnings)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.legacy.read_bytes(), before)

    def test_external_edit_during_load_or_before_replace_is_preserved(self):
        state, _ = self.load()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(SweepEdits("empty").serialize(5), encoding="utf-8")
        loaded = sweep_revision(self.root, 5, content=SCORE, state=state)
        with self.assertRaises(EditConflict) as stale:
            save_sweep_edits(self.root, 5, loaded, SweepEdits())
        self.assertEqual(stale.exception.args[0], "谱面或标记已在其他窗口修改，请重新加载后再编辑")

        current = sweep_revision(self.root, 5)
        external = SweepEdits(added=frozenset({1 / 6})).serialize(5)

        def during_backup(path, backup):
            path.write_text(external, encoding="utf-8")

        with patch("mra.song_store.shutil.copy2", side_effect=during_backup), self.assertRaises(EditConflict) as stale:
            save_sweep_edits(self.root, 5, current, SweepEdits())
        self.assertEqual(stale.exception.args[0], "谱面或标记已在其他窗口修改，请重新加载后再编辑")
        self.assertEqual(self.path.read_text(encoding="utf-8"), external)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))

    def test_invalid_json_is_protected(self):
        self.path.parent.mkdir(parents=True)
        for bad in ({"version": 2}, {"difficulty": 6}, {"base": "other"}, {"removed": [True]},
                    {"added": [0, 0]}, {"added": [1], "removed": [1]}, {"added": [float("nan")]},
                    {"added": [float("inf")]}, {"base": "empty", "removed": [1]}):
            with self.subTest(bad=bad):
                text = json.dumps({**SweepEdits().as_dict(5), **bad})
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "sweep.json"):
                    self.load()
                self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_bpm_changes_keep_positions_and_unmatched_edits_survive_other_toggles(self):
        data = read_sweep_points(self.root, 5)
        chord = next(p for p in data["points"] if p["keys"] == "4/5")
        self.assertEqual(chord["beat"], beat_key(5 / 6))
        data["edits"]["added"] = [chord["beat"]]
        write_sweep_points(self.root, 5, data)
        self.source.write_text(SCORE.replace("120", "180"), encoding="utf-8")
        new = read_sweep_points(self.root, 5)
        self.assertNotEqual(new["points"][3]["seconds"], chord["seconds"])
        self.assertEqual(self.load()[1], [0, chord["beat"]])
        self.source.write_text(SCORE.replace("4/5,", ","), encoding="utf-8")
        data = read_sweep_points(self.root, 5)
        self.assertTrue(data["warnings"])
        data["edits"]["added"].append(data["points"][-1]["beat"])
        write_sweep_points(self.root, 5, data)
        self.assertIn(chord["beat"], self.load()[0].edits.added)
