"""歌曲导入只在临时曲包和曲库中测试。"""
from io import BytesIO
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from mra.desktop.song_import import import_songs


SCORE = b"&title=39\n&wholebpm=120\n&lv_5=13\n&inote_5=(120){4}1,2,3,4,E\n"


class SongImportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "下载的曲包"
        self.root = self.base / "曲库"
        self.root.mkdir()

    def song(self, name, score=SCORE, audio=b"audio"):
        folder = self.source / name
        folder.mkdir(parents=True)
        if score is not None:
            (folder / "maidata.txt").write_bytes(score)
        if audio is not None:
            (folder / "track.mp3").write_bytes(audio)
        return folder

    def test_single_song_copies_assets_and_edits_but_skips_generated_media(self):
        folder = self.song("歌曲 %20 #1")
        extras = ("bg.png", "pv.mp4", "outputs/MASTER/meter/meter.json",
                  "outputs/MASTER/sweep/maidata_sweep.txt", "outputs/MASTER/sweep/sweep.json")
        generated = "outputs/MASTER/video/preview.mp4"
        for name in (*extras, generated):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())

        result = import_songs(folder, self.root)
        self.assertEqual(len(result.added), 1)
        target = self.root / result.added[0]
        for name in ("maidata.txt", "track.mp3", *extras):
            self.assertEqual((target / name).read_bytes(), (folder / name).read_bytes())
        self.assertFalse((target / generated).exists())
        self.assertTrue((folder / generated).is_file())

    def test_nested_pack_keeps_standard_and_dx_with_identical_folder_names(self):
        standard, dx = b"&shortid=146\n" + SCORE, b"&shortid=10146\n" + SCORE
        self.song("分类/标准/39", standard)
        self.song("分类/DX/39", dx)
        result = import_songs(self.source, self.root)
        self.assertEqual(len(result.added), 2)
        self.assertEqual({(self.root / key / "maidata.txt").read_bytes()
                          for key in result.added}, {standard, dx})
        again = import_songs(self.source, self.root)
        self.assertEqual(again.added, [])
        self.assertEqual(again.duplicates, 2)

    def test_renamed_duplicates_skipped_within_batch_and_against_library(self):
        self.song("A")
        self.song("B")
        first = import_songs(self.source, self.root)
        self.assertEqual(len(first.added), 1)
        self.assertEqual(first.duplicates, 1)
        second = import_songs(self.song("C"), self.root)
        self.assertEqual(second.added, [])
        self.assertEqual(second.duplicates, 1)

    def test_different_audio_with_same_chart_preserves_existing_song(self):
        original = self.root / "39"
        original.mkdir()
        (original / "maidata.txt").write_bytes(SCORE)
        (original / "track.mp3").write_bytes(b"first")
        result = import_songs(self.song("39", audio=b"other"), self.root)
        self.assertEqual(len(result.added), 1)
        self.assertEqual((original / "track.mp3").read_bytes(), b"first")
        self.assertEqual((self.root / result.added[0] / "track.mp3").read_bytes(), b"other")

    def test_incomplete_songs_and_empty_chart_do_not_block_valid_songs(self):
        self.song("缺谱面", score=None)
        self.song("缺原曲", audio=None)
        self.song("空谱面", score=b"&title=Empty\n&inote_5=(120){4}E\n")
        self.song("完整")
        result = import_songs(self.source, self.root)
        self.assertEqual(result.invalid, 3)
        self.assertEqual(len(result.added), 1)
        self.assertEqual([p.name for p in self.root.iterdir()], result.added)

    def test_selecting_library_does_not_copy_itself(self):
        import_songs(self.song("39"), self.root)
        result = import_songs(self.root, self.root)
        self.assertEqual(result.added, [])
        self.assertTrue(result.message)

    def test_selecting_ancestor_skips_library_subtree(self):
        self.song("39").rename(self.root / "39")
        self.song("新曲", audio=b"new")
        result = import_songs(self.base, self.root)
        self.assertEqual(len(result.added), 1)
        self.assertEqual(result.duplicates, 0)

    def test_partial_copy_failure_leaves_no_incomplete_folder(self):
        folder = self.song("39")

        def fail_on_audio(src, dst):
            if src.name == "track.mp3":
                raise OSError("模拟磁盘空间不足")
            return copyfile(src, dst)

        with patch("mra.desktop.song_import.shutil.copyfile", side_effect=fail_on_audio):
            result = import_songs(folder, self.root)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.added, [])
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual((folder / "maidata.txt").read_bytes(), SCORE)
        self.assertEqual((folder / "track.mp3").read_bytes(), b"audio")

    @staticmethod
    def pack(entries):
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as pack:
            for name, data in entries.items():
                pack.writestr(name, data)
        return buffer.getvalue()

    def test_folder_mixes_parent_child_archives_and_duplicates(self):
        self.song("父曲")
        child = self.song("父曲/子曲", audio=b"child")
        (child / "合集.ZIP").write_bytes(self.pack({
            "maidata.txt": SCORE, "track.mp3": b"zip",
            "多层/曲目/maidata.txt": SCORE, "多层/曲目/track.mp3": b"more",
            "重复/maidata.txt": SCORE, "重复/track.mp3": b"audio",
        }))
        (self.source / "单曲.AdX").write_bytes(self.pack({
            "MAIDATA.TXT": SCORE, "TRACK.MP3": b"adx",
        }))
        result = import_songs(self.source, self.root)
        self.assertEqual(set(result.added), {"父曲", "子曲", "合集", "曲目", "单曲"}, result.message)
        self.assertEqual(result.duplicates, 1)
        self.assertEqual(result.failed + result.invalid, 0)
        self.assertEqual(import_songs(self.source, self.root).duplicates, 6)
        self.assertTrue((child / "合集.ZIP").exists())

    def test_adx_keeps_edits_and_nested_zip_ignores_unsafe_and_generated_entries(self):
        path = self.base / "合集.adx"
        edits = ["outputs/MASTER/meter/meter.json", "outputs/MASTER/sweep/sweep.json"]
        path.write_bytes(self.pack({
            "曲/maidata.txt": SCORE, "曲/track.mp3": b"one", "曲/bg.png": b"png",
            "曲/pv.mp4": b"video", "曲/outputs/MASTER/video/preview.mp4": b"preview",
            **{"曲/" + key: b"{}" for key in edits},
            "曲/子包.zip": self.pack({r"DX\曲\maidata.txt": SCORE, r"DX\曲\track.mp3": b"two"}),
            "../越界/maidata.txt": SCORE, "../越界/track.mp3": b"bad",
            "/绝对路径/maidata.txt": SCORE, "/绝对路径/track.mp3": b"bad",
            "__MACOSX/曲/maidata.txt": SCORE, "__MACOSX/曲/track.mp3": b"bad",
        }))
        result = import_songs(path, self.root)
        self.assertEqual(result.added, ["曲", "曲 [2]"], result.message)
        self.assertFalse((self.base / "越界").exists())
        self.assertEqual({p.relative_to(self.root / "曲").as_posix()
                          for p in (self.root / "曲").rglob("*") if p.is_file()},
                         {"maidata.txt", "track.mp3", "bg.png", "pv.mp4", *edits})
        self.assertEqual((self.root / "曲 [2]" / "track.mp3").read_bytes(), b"two")

    def test_broken_archive_and_missing_files_do_not_block_remaining_songs(self):
        bad = self.base / "损坏.zip"
        bad.write_bytes(b"broken")
        good = self.base / "正常.adx"
        good.write_bytes(self.pack({
            "缺少音频/maidata.txt": SCORE, "缺少谱面/track.mp3": b"audio",
            "无效/maidata.txt": b"empty", "无效/track.mp3": b"audio",
            "正常/maidata.txt": SCORE, "正常/track.mp3": b"audio",
        }))
        result = import_songs([bad, good], self.root)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.invalid, 3)
        self.assertEqual(result.added, ["正常"])
        self.assertEqual(list(self.root.iterdir()), [self.root / "正常"])

    def test_cancel_archive_does_not_leave_partial_files(self):
        path = self.base / "取消.zip"
        path.write_bytes(self.pack({"maidata.txt": SCORE, "track.mp3": b"audio"}))
        result = import_songs(path, self.root, cancelled=lambda: any(self.root.rglob("maidata.txt")))
        self.assertFalse(result.added)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_member_does_not_block_siblings_or_leave_partial_folder(self):
        path = self.base / "合集.zip"
        with ZipFile(path, "w") as pack:
            pack.writestr("错误/maidata.txt", SCORE)
            pack.writestr("错误/track.mp3", b"bad-audio")
            pack.writestr("正常/maidata.txt", SCORE)
            pack.writestr("正常/track.mp3", b"other")
        path.write_bytes(path.read_bytes().replace(b"bad-audio", b"bad-check"))
        result = import_songs(path, self.root)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.added, ["正常"])
        self.assertEqual(list(self.root.iterdir()), [self.root / "正常"])

    def test_equal_size_and_hash_do_not_merge_distinct_charts(self):
        self.song("曲目甲")
        self.song("曲目乙", SCORE.replace(b"title=39", b"title=40"))
        with patch("mra.desktop.song_import.hash", return_value=0):
            result = import_songs(self.source, self.root)
            self.assertEqual(len(result.added), 2)
            self.assertEqual(import_songs(self.source, self.root).duplicates, 2)
