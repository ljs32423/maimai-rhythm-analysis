"""用 simai 片段验证自动扫键起点，不依赖本地曲库。"""
import unittest

from mra.simai_parser import Chart, parse_inote
from mra.visualize import compute_rhythm_events


def starts(pattern, division=16):
    notes, timeline, _ = parse_inote(f"{{{division}}}{pattern},E", 200)
    chart = Chart(14, "Tester", notes, timeline)
    return [i for i, event in enumerate(compute_rhythm_events(chart))
            if event["is_sweep_start"]]


class SweepDetectionTests(unittest.TestCase):
    def test_trill_ending_in_chord_does_not_supply_a_sweep_head(self):
        for pattern in (
            "8,1,8,1,2/7",
            "1,8,1,8,7b/2b",
            "8,1,8,1,2,1/7",
            "4,3,4,3,2,3/1",
            "6,5,6,7,6/8",
            "3,4,3,2,4/7",
            "8,1,8,1,2/8,3/7",
            "8,1,8,1,2/7,6,2/5",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])

    def test_real_sweep_after_trill_starts_on_its_own_head(self):
        for pattern, expected in (
            ("8,1,8,1,2/7,6,5", [4]),
            ("1,8,1,8,2/7,3/6,4/5", [4]),
            ("7,8,7,8,1/7,2/6,3/5,4", [4]),
            ("8,1,8,1,2,3,4", [3]),
            ("2,1,2,1,2,{32}3,4,5", [4]),
            ("8,1,,8,1,2", [2]),
            ("3,4,5,4,5,6", [0, 3]),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), expected)

    def test_galatea_remaster_staggered_triples(self):
        # 白螺旋尾杀。第一只手收在 3，另一只手同拍从 7 起扫，依次交接。
        pattern = ("1,8,2,7,1,8,2,7,1b,2,3/7,6,2/5,3,4/8,7,"
                   "1/6,2,3/7,6,2/5,3,4/8,7,1/6,2,3/7,6,2/5,3,4/8,7,"
                   "1/6,2,3/7,6,2/5,3,4/8,7,1/6,2,3/7,6,1/5,2,3/8,7,"
                   "6,4/5,3,2,8/1s5[4:1]*v4[4:1],1/8")
        self.assertEqual(starts(pattern), list(range(8, 47, 2)))

    def test_staggered_hands_can_start_or_end_on_a_chord(self):
        for pattern, expected in (
            ("1,2,3/7,6,5", [0, 2]),
            ("1/5,2,7/3,6,5/2", [0, 2]),
            ("2,3,4/8,7,1/6,2,3/7,6,1/5", [0, 2, 4, 6]),
            ("8,7,6/2,3,4/7,6,5/1", [0, 2, 4]),
            ("6,7,4/8,5,2/6,3,4/8", [0, 2, 4]),
            ("1,2,{32}3/7,6,2/5", [0, 2]),
            ("8,1,2,3/7,6,2/5", [0, 3]),
            ("2,1,2,1,2h[16:1],3,1/4,8,3/7,4,5/8", [4, 6, 8]),
            ("8,1,8,1,2/7,6,2/5,3,4/8", [4, 6]),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern, 24), expected)

    def test_staggered_triples_require_two_distinct_dense_paths(self):
        for pattern in (
            "1,2,3/7",
            "1,2,3/7,6,8/2",
            "1,2,3/7,4,5/8",  # 两段不能都借用双押里的 3
            "1,2,3/7,,6,2/5",
            "1,2,3/7,6,,2/5",
            "1,2,3/7,{32}6,2/5",
            "5/7,6,5/7,6,5/7",
            "1,2,3/7,C,2/5",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])
        self.assertEqual(starts("1,2,3/7,6,2/5", 8), [])
        self.assertEqual(starts("8,1,2,3/7,6,5"), [0, 3])

    def test_long_sweep_can_hand_off_or_continue_on_a_chord(self):
        # 1→2→3→4→5 收在 2/5 时，下一手从 2 起扫；若后面是 6,7 则仍是原来那只手。
        self.assertEqual(starts("1,2,3,4,2/5,3,4,5,3/6,4,5,6,4/7,5,6,7"), [0, 4, 8, 12])
        self.assertEqual(starts("1,2,3,4,2/5,6,7,8,1"), [0])


if __name__ == "__main__":
    unittest.main()
