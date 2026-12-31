"""隔离曲库和缓存，验证增量扫描实际重读了哪些歌曲。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mra.song_store import _SongCatalogIndex, _song_catalog_summary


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
        with patch("mra.song_store._song_catalog_summary", wraps=_song_catalog_summary) as read:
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

    def test_utage_slots_are_not_regular_difficulties(self):
        for key, header, slots in (
            ("A", "&genre=宴会場", [2]),
            ("B", "&genreid=107", [5, 6]),
        ):
            body = "".join(f"&inote_{n}=(120){{4}}A1,2,3,E\n" for n in slots)
            (self.root / key / "maidata.txt").write_text(f"{header}\n{body}", encoding="utf-8")
        single, buddy = self.index.get()
        self.assertEqual([single["chart_type"], buddy["chart_type"]], ["宴", "宴"])
        self.assertEqual(single["difficulties"][0]["name"], "宴谱")
        self.assertEqual([(d["id"], d["name"]) for d in buddy["difficulties"]],
                         [(5, "左侧"), (6, "右侧")])

    def test_filter_fields_survive_cache_and_update_incrementally(self):
        first = self.root / "A" / "maidata.txt"
        first.write_text(
            "&version= maimai PLUS \n&genre= 東方Project \n&versionid= 0 \n&shortid=00146\n"
            "&inote_5=(120){4}1,2,3,E\n", encoding="utf-8")
        song, missing = self.index.get()
        self.assertEqual((song["version"], song["genre"]), ("maimai PLUS", "東方Project"))
        self.assertEqual((song["version_id"], song["short_id"]), (0, 146))
        self.assertEqual((missing["version"], missing["genre"]), ("", ""))
        self.assertEqual((missing["version_id"], missing["short_id"]), (None, None))
        self.assertEqual(self.check_reads(self.new_index(), []), [song, missing])

        first.write_text(
            "&version=PRiSM\n&versionid=-1\n&shortid=12x\n&inote_5=(120){4}1,2,3,E\n",
            encoding="utf-8")
        edited, _ = self.check_reads(self.new_index(), ["A"], recheck=True)
        self.assertEqual(edited["version"], "PRiSM")
        self.assertEqual((edited["version_id"], edited["short_id"]), (None, None))

    def test_legacy_cards_without_filter_fields_are_rebuilt_before_display(self):
        self.index.get()
        data = json.loads(self.cache.read_text(encoding="utf-8"))
        data["version"] = 3
        for song in data["songs"]:
            for field in ("genre", "version", "version_id", "short_id"):
                song.pop(field)
        self.cache.write_text(json.dumps(data), encoding="utf-8")
        batches = []
        rows = self.check_reads(self.new_index(), ["A", "B"], recheck=True, on_batch=batches.append)
        self.assertEqual(batches, [])
        self.assertIn("version_id", rows[0])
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
        self.assertNotEqual(rows[1]["cover_version"], original[1]["cover_version"])
        cover.unlink()
        rows = self.check_reads(self.index, ["B"], recheck=True)
        self.assertIsNone(rows[1]["cover_version"])

    def test_recheck_retries_transient_error_without_file_change(self):
        def fail_once(folder, **kwargs):
            if folder.name == "B":
                raise PermissionError("文件临时被占用")
            return _song_catalog_summary(folder, **kwargs)

        with patch("mra.song_store._song_catalog_summary", side_effect=fail_once):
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
