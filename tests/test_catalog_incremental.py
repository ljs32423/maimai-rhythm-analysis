"""隔离曲库和缓存，验证增量扫描实际重读了哪些歌曲。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mra.web_app import _SongCatalogIndex, _song_catalog_summary


class CatalogIncrementalTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.root = base / "曲库"
        self.root.mkdir()
        self.cache = base / "catalog.json"
        self.index = self.new_index()
        self.song("A")
        self.song("B")

    def new_index(self):
        index = _SongCatalogIndex(self.root)
        index.cache_path = self.cache
        return index

    def song(self, key, title=None):
        folder = self.root / key
        folder.mkdir(exist_ok=True)
        (folder / "maidata.txt").write_text(
            f"&title={title or key}\n&inote_5=(120){{4}}1,2,3,E\n", encoding="utf-8")

    def check_reads(self, index, expected, **options):
        with patch("mra.web_app._song_catalog_summary", wraps=_song_catalog_summary) as read:
            rows = index.get(**options)
        self.assertCountEqual([call.args[0].name for call in read.call_args_list], expected)
        return rows

    def test_recheck_after_restart_keeps_unchanged_and_recognizes_add_remove(self):
        self.index.get()
        (self.root / "A" / "maidata.txt").unlink()
        (self.root / "A").rmdir()
        self.song("C")
        rows = self.check_reads(self.new_index(), ["C"], recheck=True)
        self.assertEqual([row["id"] for row in rows], ["B", "C"])
        self.assertEqual(self.check_reads(self.new_index(), []), rows)

    def test_root_change_uses_disk_cache_for_existing_songs(self):
        self.index.get()
        previous = self.root.stat().st_mtime_ns
        self.song("C")
        os.utime(self.root, ns=(previous, previous + 2_000_000_000))
        rows = self.check_reads(self.new_index(), ["C"])
        self.assertEqual([row["id"] for row in rows], ["A", "B", "C"])

    def test_same_size_edit_with_new_mtime_invalidates_one_row(self):
        self.index.get()
        chart = self.root / "A" / "maidata.txt"
        before = chart.stat()
        self.song("A", "Z")
        self.assertEqual(before.st_size, chart.stat().st_size)
        os.utime(chart, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        rows = self.check_reads(self.index, ["A"], recheck=True)
        self.assertEqual(rows[0]["title"], "Z")

    def test_desktop_shows_cached_cards_before_background_recheck(self):
        original = self.index.get()
        self.song("A", "新曲名")
        batches = []
        rows = self.check_reads(self.new_index(), ["A"], recheck=True, on_batch=batches.append)
        self.assertEqual(batches, [original])
        self.assertEqual(rows[0]["title"], "新曲名")

    def test_chart_edit_and_cover_replacement_only_update_affected_rows(self):
        cover = self.root / "B" / "bg.png"
        cover.write_bytes(b"first")
        original = self.index.get()
        self.song("A", "修改后的曲名")
        rows = self.check_reads(self.index, ["A"], recheck=True)
        self.assertEqual(rows[0]["title"], "修改后的曲名")
        cover.write_bytes(b"different size")
        rows = self.check_reads(self.index, ["B"], recheck=True)
        self.assertNotEqual(rows[1]["cover_url"], original[1]["cover_url"])
        cover.unlink()
        rows = self.check_reads(self.index, ["B"], recheck=True)
        self.assertIsNone(rows[1]["cover_url"])

    def test_recheck_retries_transient_error_without_file_change(self):
        def fail_once(folder, **kwargs):
            if folder.name == "B":
                raise PermissionError("文件临时被占用")
            return _song_catalog_summary(folder, **kwargs)

        with patch("mra.web_app._song_catalog_summary", side_effect=fail_once):
            self.assertIn("error", self.index.get()[1])
        rows = self.check_reads(self.new_index(), ["B"], recheck=True)
        self.assertNotIn("error", rows[1])
        self.assertEqual(rows[1]["title"], "B")

    def test_refresh_forces_full_read_while_recheck_reuses_unchanged_rows(self):
        original = self.index.get()
        self.assertEqual(self.check_reads(self.index, [], recheck=True), original)
        self.assertEqual(self.check_reads(self.index, ["A", "B"], refresh=True), original)

    def test_recheck_rebuilds_legacy_cache_without_stamps_once(self):
        self.index.get()
        data = json.loads(self.cache.read_text(encoding="utf-8"))
        data.pop("stamps", None)
        self.cache.write_text(json.dumps(data), encoding="utf-8")
        self.song("A", "新曲名")
        rows = self.check_reads(self.new_index(), ["A", "B"], recheck=True)
        self.assertEqual(rows[0]["title"], "新曲名")
        self.assertEqual(self.check_reads(self.new_index(), [], recheck=True), rows)
