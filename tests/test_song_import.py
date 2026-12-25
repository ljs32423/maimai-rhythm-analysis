"""歌曲导入只在临时曲包和曲库中测试。"""
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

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
