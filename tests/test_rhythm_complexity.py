"""以四分拍构造节奏，独立验证封面选段，不依赖 Qt 或实际曲库。"""
from contextlib import redirect_stdout
from io import StringIO
from itertools import accumulate
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mra.rhythm_complexity import WINDOW_BEATS, main, most_complex_window, nearest_event_index


def events(start, gaps):
    return [(beat / 2, beat, False) for beat in accumulate(gaps, initial=start)]


class RhythmComplexityTests(unittest.TestCase):
    def test_manual_time_snaps_in_seconds_with_earlier_ties_and_clamped_ends(self):
        chart = [(1., 1., False), (1.5, 2., True), (3., 3., False)]
        for seconds, expected in [(-1., 0), (1.25, 0), (1.251, 1), (1.5, 1), (2.25, 1), (2.3, 2), (10., 2)]:
            with self.subTest(seconds=seconds):
                self.assertEqual(nearest_event_index(chart, seconds), expected)
        self.assertEqual(nearest_event_index([], 0.), -1)
        self.assertEqual(nearest_event_index(chart[:1], 15.), 0)
        for seconds in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ValueError):
                nearest_event_index(chart, seconds)

    def test_whole_chart_including_final_offbeat_at_different_tempos(self):
        varied = [.25, .25, .5, 1., 1/6, 1/6, 1/6, 1., .5, .25, .5, .25]
        chart = events(0, [.125] * 600) + events(80.5, varied)
        # 前段密集等距连打，最后五拍混用八分、十六分和三连音。
        window = most_complex_window(chart)
        self.assertEqual(window.start_beat, 80.5)
        self.assertAlmostEqual(window.end_beat - window.start_beat, WINDOW_BEATS)
        self.assertEqual(window.hits, len(varied) + 1)
        self.assertEqual(window.end_seconds, chart[-1][0])
        changed = [(beat / 4 + max(0., beat - 82), beat, True) for _, beat, _ in chart]
        other = most_complex_window(changed)
        self.assertEqual(other.score, window.score)
        self.assertEqual(other.start_beat, window.start_beat)
        self.assertEqual(other.start_seconds, changed[-window.hits][0])
        self.assertEqual(other.end_seconds, changed[-1][0])

    def test_unpredictable_order_beats_a_loop_with_the_same_duration_counts(self):
        loop = [.5, .25] * 6 + [.5]
        varied = [.5, .25, .25, .5, .5, .25, .5, .25, .5, .5, .25, .25, .5]
        self.assertCountEqual(loop, varied)
        chart = events(.125, loop) + events(12.125, varied)
        self.assertEqual(most_complex_window(chart).start_beat, 12.125)

    def test_skipping_the_pulse_depends_on_the_current_meter_anchor(self):
        first = events(0, [.5] * 10)
        second = events(12.25, [.5] * 10)
        self.assertEqual(most_complex_window(first + second).start_beat, 12.25)
        # 第二段变成 6/8 小节的正拍起点后，两个片段均无切分，同分选第一段。
        window = most_complex_window(first + second, [(0, "4/4"), (12.25, "6/8")])
        self.assertEqual(window.start_beat, 0)
        self.assertAlmostEqual(window.score, most_complex_window(first).score)

    def test_tiny_grid_errors_do_not_create_new_durations_or_syncopations(self):
        clean = most_complex_window(events(0, [.25] * 20))
        noisy = most_complex_window(events(0, [.2498, .2502] * 10))
        self.assertAlmostEqual(clean.score, noisy.score)
        self.assertEqual(clean.hits, noisy.hits)

    def test_window_ignores_the_interval_to_a_distant_next_hit(self):
        chart = events(0, [.25, .25, .5, .5, .5] * 2 + [.25] * 4)
        self.assertEqual(most_complex_window(chart), most_complex_window(chart + events(8, [])))
        self.assertIsNone(most_complex_window([]))
        single = most_complex_window(events(45, []))
        self.assertEqual(single.start_seconds, single.end_seconds)
        self.assertEqual(single.hits, 1)

    def test_cli_combines_chords_and_reports_only_the_requested_difficulty(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            chart = root / "maidata.txt"
            chart.write_text("&title=测试\n&wholebpm=120\n&first=1.25\n&lv_4=10\n&inote_4=(120){4}1,2,E\n"
                             "&lv_5=13\n&inote_5=(120){4}1/2,3,4/5,6,7,8,E\n", encoding="utf-8-sig")
            output = StringIO()
            with redirect_stdout(output):
                code = main(["--song-dir", directory, "--difficulty", "5"])
            self.assertEqual(code, 0)
            self.assertIn("0.000–2.500 秒", output.getvalue())
            self.assertIn("成片 1.250–3.750 秒", output.getvalue())
            self.assertIn("6 个节奏点", output.getvalue())
            self.assertEqual(list(root.iterdir()), [chart])
