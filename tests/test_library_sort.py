"""曲库筛选、卡片排序和打开谱面使用同一份结果。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mra.desktop.library import Library


def song(key, *levels, **fields):
    charts = [dict(id=n, level=level) for n, level in enumerate(levels, 5)]
    return dict(id=key, difficulties=charts, **fields)


class LibrarySortTests(unittest.TestCase):
    def setUp(self):
        self.library = Library(Path(self.enterContext(TemporaryDirectory())))

    def keys(self):
        return [self.library.keyAt(i) for i in range(self.library.rowCount())]

    def test_version_and_genre_combine_with_search_and_merge_genre_aliases(self):
        lib = self.library
        lib.replace([
            song("a", version="PRiSM", genre="POPSアニメ", chart_type="DX"),
            song("b", version="PRiSM", genre="POPS＆アニメ", chart_type="标准"),
            song("c", version="PRiSM PLUS", genre="POPS＆アニメ", chart_type="DX"),
            song("d", version="PRiSM", genre="maimai", chart_type="DX"),
        ])
        self.assertCountEqual(lib.genreOptions, ["maimai", "POPS＆アニメ"])
        lib.setFilters(dict(version="PRiSM", genre="POPS＆アニメ"))
        self.assertEqual(self.keys(), ["a", "b"])
        lib.search("DX")
        self.assertEqual(self.keys(), ["a"])
        lib.setFilters({})
        self.assertEqual(self.keys(), ["a", "c", "d"])
        lib.search("POPS&アニメ")
        self.assertEqual(self.keys(), ["a", "b", "c"])

    def test_numbered_versions_then_named_versions_then_missing(self):
        lib = self.library
        lib.replace([
            song("unknown"), song("pack10", version="Pack 10"), song("late", version="CiRCLE"),
            song("first", version="maimai", version_id=0), song("pack2", version="Pack 2"),
            song("middle", version_id=9), song("late2", version="CiRCLE", version_id=25),
        ])
        self.assertEqual(lib.versionOptions,
                         ["CiRCLE", "版本 #9", "maimai", "Pack 10", "Pack 2", "未标注版本"])
        lib.setSort("version", False)
        self.assertEqual(self.keys(), ["first", "middle", "late", "late2", "pack2", "pack10", "unknown"])
        lib.setSort("version", True)
        self.assertEqual(self.keys(), ["late", "late2", "middle", "first", "pack10", "pack2", "unknown"])
        lib.setFilters(dict(version="未标注版本", genre="未分类"))
        self.assertEqual(self.keys(), ["unknown"])

    def test_multiple_choices_match_any_in_each_group_and_intersect_with_search(self):
        lib = self.library
        lib.replace([
            song("a", "13.8", "14.7", version="PRiSM", genre="POPSアニメ", chart_type="DX"),
            song("b", "14.4", version="PRiSM PLUS", genre="maimai", chart_type="标准"),
            song("c", "14.6", version="PRiSM PLUS", genre="maimai", chart_type="宴"),
            song("d", "14.4", version="CiRCLE", genre="maimai", chart_type="DX"),
            song("e", "14.4", version="PRiSM", genre="東方Project", chart_type="DX"),
        ])
        filters = dict(version=["PRiSM", "PRiSM PLUS"], genre=["POPS＆アニメ", "maimai"],
                       type=["标准", "DX"])
        lib.setFilters(filters)
        self.assertEqual(self.keys(), ["a", "b"])
        lib.search("DX")
        self.assertEqual(self.keys(), ["a"])
        lib.search("宴")
        self.assertEqual(self.keys(), [])
        lib.search("")
        lib.setFilters(dict(filters, type=["DX", "宴"], difficulty=[5, 6]))
        self.assertEqual(self.keys(), ["a"])
        lib.setFilters(dict(version=[], genre=[], type=[], difficulty=[]))
        self.assertEqual(self.keys(), ["a", "b", "c", "d", "e"])

    def test_multiple_difficulties_keep_sort_and_open_on_the_matching_chart(self):
        lib = self.library
        lib.replace([song("a", "13.8", "14.7", "15.0"), song("b", "14.4"), song("c", "12", "13", "15")])
        lib.setFilters(dict(difficulty=[5, 6]))
        self.assertEqual(lib.matchedDifficulty("a"), 5)
        lib.setSort("level", True)
        self.assertEqual(self.keys(), ["a", "b", "c"])
        self.assertEqual(lib.matchedDifficulty("a"), 6)
        lib.setFilters(dict(difficulty=[5, 6], levelMin="14"))
        self.assertEqual(self.keys(), ["a", "b"])
        lib.search("MASTER")
        self.assertEqual(self.keys(), ["b"])
        lib.search("Re:MASTER 14.70")
        self.assertEqual(self.keys(), ["a"])
        self.assertEqual(lib.matchedDifficulty("a"), 6)
        lib.search("UTOPIA")
        self.assertEqual(self.keys(), [])

    def test_level_sort_uses_highest_matching_chart_for_order_and_open(self):
        lib = self.library
        lib.replace([song("a", "13.9", "14.8"), song("b", "14"), song("c", "13+"), song("d", "?")])
        lib.setSort("level", False)
        self.assertEqual(self.keys(), ["c", "b", "a", "d"])
        self.assertEqual(lib.matchedDifficulty("a"), 6)
        lib.setFilters(dict(difficulty=5))
        self.assertEqual(self.keys(), ["a", "c", "b", "d"])
        self.assertEqual(lib.matchedDifficulty("a"), 5)
        lib.setSort("level", True)
        self.assertEqual(self.keys(), ["b", "c", "a", "d"])
        lib.setFilters(dict(levelMax="14"))
        self.assertEqual(self.keys(), ["b", "a"])
        self.assertEqual(lib.matchedDifficulty("a"), 5)
        lib.setFilters({})
        lib.setSort("", False)
        self.assertEqual(lib.matchedDifficulty("a"), 0)

    def test_numeric_and_natural_sort_keep_missing_values_last(self):
        lib = self.library
        lib.replace([song("missing", bpm=0), song("a", title="Track 10", bpm="99", short_id=100),
                     song("b", title="ＴＲＡＣＫ 2", bpm=150, short_id=9), song("bad", bpm="NaN")])
        for field, first, second in [("title", "b", "a"), ("short_id", "b", "a"), ("bpm", "a", "b")]:
            with self.subTest(field=field):
                lib.setSort(field, False)
                self.assertEqual(self.keys(), [first, second, "missing", "bad"])
                lib.setSort(field, True)
                self.assertEqual(self.keys(), [second, first, "missing", "bad"])
        lib.setFilters(dict(bpmMax="120"))
        self.assertEqual(self.keys(), ["a"])
        lib.search("#100")
        self.assertEqual(self.keys(), ["a"])
        lib.search("#10")
        self.assertEqual(self.keys(), [])

    def test_collection_order_breaks_ties_and_returns_on_reset(self):
        lib = self.library
        lib.replace([song("a", bpm=140), song("b", bpm=110), song("c", bpm=140)])
        lib.preferences.favorites = {"a", "b"}
        lib.preferences.played = ["c", "gone", "b", "a"]
        lib.preferences.imports = ["b", "c"]
        lib.setSort("bpm", False)
        lib.showCollection("favorites")
        self.assertEqual(self.keys(), ["b", "a"])
        lib.showCollection("played")
        self.assertEqual(self.keys(), ["b", "c", "a"])
        lib.setSort("", False)
        self.assertEqual(self.keys(), ["c", "b", "a"])
        lib.showCollection("imports")
        self.assertEqual(self.keys(), ["b", "c"])
        lib.showCollection("")
        self.assertEqual(self.keys(), ["a", "b", "c"])
