"""用 simai 片段验证自动扫键起点，不依赖本地曲库。"""
import unittest

from mra.simai_parser import Chart, parse_inote
from mra.visualize import compute_rhythm_events


def starts(pattern, division=16, bpm=200):
    notes, timeline, _ = parse_inote(f"{{{division}}}{pattern},E", bpm)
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

    def test_axis_and_symmetric_chord_returns_are_not_three_button_sweeps(self):
        for pattern in (
            "3,4,3,2,3,4,3,2",           # Panopticon
            "5,6,5,4,5,6,5,4,5,6h",
            "7,5,6,5,4,5,6,1",
            "2/5,{32}3,4,3,4",          # 慢单击接快交互
            "3,4,2/5,4,3",              # 两手分开再收回
            "7,8,1/6,8,7",
            "8,1,8,1,2/7,1,8",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])
        self.assertEqual(starts("3,4,3,2,3,4,3,2,1,8"), [5])
        self.assertEqual(starts("1,2,3,2,1,2,3"), [0, 2, 4])
        self.assertEqual(starts("1,2,3,4,2/5,4,3"), [0, 4])
        self.assertEqual(starts("1,2,3/7,2,1"), [0, 2])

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

    def test_midpoint_of_a_handoff_does_not_steal_a_turn(self):
        # 鬼女紅妖。8 在 1/4 和 1/7 之间，1/7 中的 1 才是新一手。
        pattern = "7,6,3/5,4,5/8,7,2/6,3,1/4,8,1/7,2,3/5,6,7,8"
        self.assertEqual(starts(pattern), [0, 2, 4, 6, 8, 10, 12])
        # 两手同向时，7 从 8 扫来，另一手的 6 不能提前充当 6→7→8 的开头。
        self.assertEqual(starts("2/4,1/3,2/8,1/7,6/8,5/7,8,1,2,3"), [0, 5])

    def test_single_lead_and_two_moving_chords(self):
        self.assertEqual(starts("3,2/7,1/8"), [0])
        self.assertEqual(starts("1,2/7,3/7"), [])
        self.assertEqual(starts("7,2/6,1/5"), [0])
        self.assertEqual(starts("7,2/6,4/5"), [])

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

    def test_leaving_a_two_hand_sweep_does_not_restart_the_other_hand(self):
        for pattern in (
            "1b/8b,2x/7x,3hx/6x,5x,4",  # GIGANTØMAKHIA
            "2/6,1/5,4/8,3/7,2/6,1/5,4/8,7,6,5,4,3,2b/6b",  # Regulus
            "1/4,2/5,3/6,4/7,5/8,6,7,8,1/4",  # Cryptarithm
            "4/8,3/7,2/6,1/5,8,7,6",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern, 24), [0])
        # 同一双押上，如果移动的是刚转向的手，仍要标。
        self.assertEqual(starts("1/5,2/6,3/7,4/8,3,2,1"), [0, 3])

    def test_a_fork_after_a_sweep_starts_on_the_new_chord(self):
        # Lia=Fail 和 BLACK SWAN。前一手的尾键已在扫动中。
        self.assertEqual(starts("8,7,6,5,4,3,2,1,2/8,3/7,4/6,5", 32), [0, 8])
        self.assertEqual(starts("2/6,5,4,3,2,1/3,4/8,5/7,6", 32), [0, 5])
        self.assertEqual(starts("1,2/8,3/7,4/6,5", 32), [0])
        self.assertEqual(starts("1/8,1/8,2/7,3/6"), [1])
        self.assertEqual(starts("1/8,1/8,2/7"), [])

    def test_chord_inside_the_path_does_not_displace_the_first_key(self):
        self.assertEqual(starts("1,2/6,3,4,5"), [0])
        self.assertEqual(starts("1,2,3/7,4,5,6"), [0])
        self.assertEqual(starts("1,2,3/7,4,3,2"), [0, 3])
        self.assertEqual(starts("1,2,3/7,6,5,4"), [0, 2])
        self.assertEqual(starts("8,1,8,1,2/7,3,4"), [4])

    def test_adjacent_chord_within_a_sweep_and_on_a_turn(self):
        for pattern, expected in (
            ("8,7,5/6,4,3,2", [0]),
            ("1,2,3/4,5,6,7", [0]),
            ("2/4,3,4/5,3,2/4", [0, 2]),
            ("2/4,3,4/5,6,5/7", [0]),
            ("3/6,5,4,5,3/6", [0, 2]),
            ("4,5,6,7,2/8,7,2/6,5,2/4,5,6", [0, 4, 8]),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), expected)

    def test_adjacent_chord_with_a_hold_restarts_only_when_the_hand_is_occupied(self):
        self.assertEqual(starts("1,2,3,4,5h[4:1]/6,7,8,1"), [0, 4])
        self.assertEqual(starts("1,2,3,4,5h[16:1]/6,7,8,1"), [0])
        self.assertEqual(starts("1,2,3,4,5/6,7,8,1"), [0])
        self.assertEqual(starts("3,4,5,6,7,1h[64:1]/8,2,3,4", 24), [0, 5])

    def test_three_shifted_triples_can_overlap_in_button_space(self):
        # Outlaw's Lullaby。不能只取每组最后两键当作原地交互。
        self.assertEqual(starts("7,6,5,6,5,4,5,4,3,2/4"), [0, 3, 6])
        self.assertEqual(starts("2,3,4,3,4,5,4,5,6,5/7"), [0, 3, 6])
        self.assertEqual(starts("2,3,4,3,4,3,4,3,4"), [0])

    def test_galatea_master_hits_and_turns_with_an_independent_hand(self):
        self.assertEqual(starts("7/8,1,2/7,3,4/8,5,4/7,3,2/7,1"), [0, 5])
        self.assertEqual(starts("1/7,2,3/7,4,5/8,4,3,2,1/7"), [0, 4])
        self.assertEqual(starts("1/5,2,3/6,,7,,6,,1/7,2,3/8"), [0, 5])
        self.assertEqual(starts("1,2,3,2,1,2,3"), [0, 2, 4])

    def test_rotation_reflection_and_chord_order_preserve_the_starts(self):
        for pattern, expected in (
            ("8,1,8,1,2/7,6,2/5,3,4/8", [4, 6]),
            ("7/8,1,2/7,3,4/8,5,4/7,3,2/7,1", [0, 5]),
            ("8,7,1,2,7,6,2,3,6,5,3,4", [0, 2, 4, 6, 8, 10]),
            ("3,7,4,7,5,7,6,7,8", []),
            ("8,1,6,7,4,5,2,3,8,1", [0, 2, 4, 6, 8]),
            ("1,2,3,4/5,6,7,1,2,3,4/5,6,7", [0, 3, 6, 9]),
            ("3,4,2/5,4,3", []),
            ("2/4,3,4/5,3,2/4", [0, 2]),
            ("2/4,1/3,2/8,1/7,6/8,5/7,8,1,2,3", [0, 5]),
        ):
            for direction in (1, -1):
                for offset in range(8):
                    rotated = {str(i + 1): str((offset + direction * i) % 8 + 1)
                               for i in range(8)}
                    notes = ["/".join(rotated[k] for k in reversed(chord.split("/")))
                             for chord in pattern.split(",")]
                    variant = ",".join(notes)
                    self.assertEqual(starts(variant), expected, variant)

    def test_only_the_moving_button_can_continue_or_turn(self):
        # VERTeX remix。第一处双押从 6 继续，第二处从另一只手的 6 起扫。
        self.assertEqual(starts("2,3,4,5,1/6,7,8,1,2/6,7,8,1,2/5,3,4,5"), [0, 8])
        self.assertEqual(starts("4b,3/5,4/6,5/7", 32), [0])
        self.assertEqual(starts("3/4,3/5,3/6,3/7,3/8"), [0])
        self.assertEqual(starts("3/4,3/5,3/6,3/5,3/4"), [0, 2])
        self.assertEqual(starts("3/4,3/5,3/4,3/5"), [])

    def test_acceleration_does_not_borrow_the_previous_tap(self):
        for pattern, expected in (
            ("6,7,1,8,{32}1,2,3,4,5", [4]),  # VIIIbit Explorer
            ("4,5,{32}4b,5,6,7,8", [2]),  # IF:U
            ("1,1,1,1,{32}2b,3,4,5,2b,1,8,7", [4, 8]),  # 神威
            ("8,8,{32}1-4[8:1],2,3,4", [2]),
            ("1,2,3,4,{32}5,6,7,8", [0]),  # 同向加速时不另起
            ("1,2,3,4,5,4,3,2", [0, 4]),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), expected)

    def test_turn_before_acceleration_and_new_single_after_a_chord(self):
        # 先到达极点再提速时标在折返点。交互结束或同键重落时标在快扫首击。
        self.assertEqual(starts("1,8,7,6,{32}7,8,1,2,3"), [0, 3])
        self.assertEqual(starts("3,5,3,5,{32}4,3,2,1,8"), [4])
        self.assertEqual(starts("4/5,3/6,2/7,1/8,{32}1x,2x,3x,4x"), [0, 4])
        self.assertEqual(starts("4/8,3/7,2/6,1/5,{32}6,7,8,1"), [0, 4])
        self.assertEqual(starts("3/7,8,1,2,3,2,1,8,{32}1,2,3,4,5,6"), [0, 4, 8])

    def test_a_sustained_hold_cannot_move_to_another_button(self):
        self.assertEqual(starts("1h[4:1],2,3,4,5"), [1])
        self.assertEqual(starts("1h[16:1],2,3,4,5"), [0])
        self.assertEqual(starts("1h[4:1]/5,6,7,8"), [0])
        # 同样长的短按，若后段突然加速，就会占住第三击。
        self.assertEqual(starts("1h[32:3],2,3"), [0])
        self.assertEqual(starts("1h[32:3],{32}2,3"), [])
        self.assertEqual(starts("1,2h[32:3],{32}3,4,5"), [2])

    def test_fast_sweep_past_a_gap_does_not_restart(self):
        # ジングルベル。7 正在长按，另一只手经过 8 后空一格继续到 6。
        self.assertEqual(starts("1/7h[2:1],1,2,2,3,3,{64}2,1,8,,6,5,4,3,2"), [6])
        self.assertEqual(starts("1,8,7,6,5,4,2,1,8,7,6,5,3,2,1,8,7,6,5", 24), [0])
        self.assertEqual(starts("1,2,3,5,6,7", 24), [0, 3])
        self.assertEqual(starts("1,2,3,4,6,7,8,1"), [0, 4])
        self.assertEqual(starts("1,2,3,4,,,,6,7,8,1", 32), [0, 4])
        self.assertEqual(starts("8,7,6,,4,3,2", 32), [0, 3])
        self.assertEqual(starts("8,7,6,5,,3,2,1", 32), [0])

    def test_sweep_across_occupied_button_requires_the_hold_to_reach_the_gap(self):
        self.assertEqual(starts("2b/8h[24:1],1,,7,6,5,4", 48), [0])
        self.assertEqual(starts("2b/8h[48:1],1,,7,6,5,4", 48), [2])
        # 24 分空一格跨越了通常的密集片段边界。
        self.assertEqual(starts("3h[12:1]/5,4,,2,1,8,7,6", 24), [0])
        self.assertEqual(starts("3/5,4,,2,1,8,7,6", 24), [2])
        self.assertEqual(starts("3h[4:1]/5,4,,,2,1,8,7,6", 24), [2])

    def test_an_intervening_tap_must_belong_to_the_other_hand(self):
        self.assertEqual(starts("4b/8,{96}7,4h,{48}6,5,4,3", 48), [0])
        self.assertEqual(starts("2/6,{48}3,6,{24}4,5/7", 24), [0])
        self.assertEqual(starts("2/6,{48}3,8,{24}4,5/7", 24), [])
        self.assertEqual(starts("2/6,{48}3,6,{24}4,7", 24), [])

    def test_independent_triples_with_a_chord_tail_need_supporting_evidence(self):
        self.assertEqual(starts("3x,2x,1x/5"), [0])
        self.assertEqual(starts("7b,6b,1h/5b"), [0])
        self.assertEqual(starts("7,6,1/5"), [])
        self.assertEqual(starts("3x,2,1x/5"), [])
        self.assertEqual(starts("1-4[8:1],,6,5,1/4"), [1])
        self.assertEqual(starts("1,2,3/8,,8,7,2/6"), [0, 3])
        self.assertEqual(starts("1,2,3/8,,6,5,2/4"), [])
        self.assertEqual(starts("8,1,8,1,2/7,,7,6,2/5"), [])
        self.assertEqual(starts("2,3,4h[4:1]/5h[4:1]", 64), [0])
        self.assertEqual(starts("8,1,8,1,2/7", 64), [])
        self.assertEqual(starts("8,7,4/6h[16:1]", 32), [0])
        self.assertEqual(starts("8,7,4/6", 32), [])

    def test_slide_on_the_other_hand_can_confirm_a_chord_tail(self):
        self.assertEqual(starts("1/8-6[8:1],,1,2,3/8-4[8:1]"), [1])
        self.assertEqual(starts("3,2,1-5[4:1]/5-1[4:1],,,1b/5b"), [0])
        self.assertEqual(starts("3,2,1-5[4:1]/5-1[4:1],,,1b/6b"), [])
        self.assertEqual(starts("8,1,8,1,2/7-5[8:1]"), [])
        self.assertEqual(starts("8,1,2/7"), [])
        self.assertEqual(starts("3,4,2/5h[4:1]"), [])
        self.assertEqual(starts("8,1,2-5[8:1]/7-4[8:1]"), [])

    def test_alternating_pairs_require_repeated_symmetric_shifts(self):
        # BLACK SWAN 和 Λzure Vixen 中对称换位的连续二扫。
        self.assertEqual(starts("8,7,1,2,8,7,1,2,7,6,2,3,7,6,2,3,6,5,3,4,5/8h"),
                         list(range(0, 20, 2)))
        self.assertEqual(starts("2,1,3,4,1,8,4,5,8,7,5,6"), [0, 2, 4, 6, 8, 10])
        for pattern in ("8,7", "8,7,1,2", "8,7,1,2,8,7,1,2,8,7,1,2",
                        "8,7,1,2,7,6,2,3,8,7,1,2", "8,7,1,2,7,6,2,3,,6,5,3,4"):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])


    def test_axis_hand_keeps_tapping_while_the_other_moves_past_it(self):
        # Sakura Fubuki、Sound Chimera。末三键属于两只手，不能抽出一组三扫。
        for pattern in (
            "8,7,1,7,2,7,3,7,4,7,5,7,6,7,8h",
            "8,2,7,2,6,2,5,2,4,2,3,2,1",
            "3,7,4,7,5,7,6,7,8,3",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])
        self.assertEqual(starts("3,7,4,7,5,7,6,7,8,1"), [6])
        self.assertEqual(starts("3,7,4,7,5,7,6,{32}7,8"), [6])

    def test_rotating_pairs_need_a_full_round_and_a_restart(self):
        # 7 Wonders。第二遍最后的 6、7 同时又是交接三扫的前两键。
        self.assertEqual(starts("8,1,6,7,4,5,2,3,8,1,6,7,4/8,5,2/6,3,4/8"),
                         list(range(0, 16, 2)))
        for pattern in (
            "8,1,6,7,4,5,2,3",
            "8,1,6,7,4,5,2,3,6,7",
            "8,1,6,7,4,5,,2,3,8,1",
            "8,1,6,7,{24}4,5,2,3,8,1",
            "8h[4:1],1,6,7,4,5,2,3,8,1",
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(starts(pattern), [])

    def test_adjacent_keys_only_split_at_a_confirmed_handoff(self):
        # UniTas 和 What's up？ Pop!。第二只手从 5 接 6、7。
        block = "1,2,3,4/5,6,7"
        self.assertEqual(starts(",".join([block] * 3) + ",1/8"), [0, 3, 6, 9, 12, 15])
        self.assertEqual(starts(block + ",3/8", 24), [0, 3])
        self.assertEqual(starts("4,3,2,1/8,7,6,3/5,2,1,7/8,6,5,4", 24), [0, 3, 6, 9])
        self.assertEqual(starts(block, 24), [0])
        self.assertEqual(starts(block + ",1/8", 24), [0])
        # MarbleBlue.。经过相邻双押继续绕圈，直到 1/7 才换手。
        self.assertEqual(starts("8,7,6,4/5,3,2,1/8,7,6,4/5,3,2,1/7,6,5"), [0, 12])

    def test_independent_taps_distinguish_a_chord_tail_from_a_trill(self):
        self.assertEqual(starts("4,3,2/8,,8,,8"), [0])
        self.assertEqual(starts("4,3,2/8,,8,,7"), [])
        self.assertEqual(starts("8,1,2/7,,7,,7"), [])
        self.assertEqual(starts("3/8,,8,7,1/6,,1"), [1])
        self.assertEqual(starts("3/8,,8,7,1/6,,6"), [])
        self.assertEqual(starts("3/8,,8,7,8,7,1/6,,1"), [])

    def test_packed_chord_at_moderate_speed_needs_a_following_tap_or_mirror(self):
        # 深海少女。单凭间隔不能断言，双押以后的延伸、复按或镜像能确认。
        self.assertEqual(starts("1,2,3/4", bpm=137), [])
        self.assertEqual(starts("8,7,5/6,,4", bpm=137), [0])
        self.assertEqual(starts("6,7,1b/8b,,1", bpm=132), [0])
        self.assertEqual(starts("1,2,3/4,,8,7,5/6", bpm=137), [0, 3])
        self.assertEqual(starts("8,7,5/6,,4", bpm=90), [])
        self.assertEqual(starts("1,(90)2,(200)3/4"), [])

    def test_hold_release_and_repeated_holds_support_a_separate_sweep(self):
        # Broomstick adventure! 前一长按恰好松开。仅凭末尾两个长按不能判定。
        self.assertEqual(starts("2h[4:1],,,,1,8,5h[8:1]/7h[8:1]"), [1])
        self.assertEqual(starts("2h[8:1],,,,1,8,5h[8:1]/7h[8:1]"), [])
        self.assertEqual(starts("4,5,2hx[4:1]/6hx[4:1]"), [])
        self.assertEqual(starts("1,,1,,1,2,3h[4:1]/5"), [2])
        self.assertEqual(starts("1,,2,,1,2,3h[4:1]/5"), [])
        # Inverted World。4 反复长按，另一手从 6 扫到 8 的星头。
        self.assertEqual(starts("4h[4:1],,,,,,6,7,4h[4:1]/8-3[8:1]"), [1])
        self.assertEqual(starts("3h[4:1],,,,,,6,7,4h[4:1]/8-3[8:1]"), [])

    def test_alternating_star_heads_and_two_star_finish(self):
        self.assertEqual(starts("2,3,4/7-4[8:1],,,2-6[8:1]/7"), [0])
        self.assertEqual(starts("2,3,4/7-4[8:1],,,2/7"), [])
        self.assertEqual(starts("7,,7,6,1/5-1[4:1],,,,4"), [1])
        self.assertEqual(starts("7,,7,6,1/5-1[4:1],,,,3"), [])
        # 砂の函。须有实际扫来的另一手，并且两枚星头同拍落下。
        finish = "4,3,2-5[4:1]/5-2[4:1]"
        self.assertEqual(starts("1,8,7,6," + finish), [0, 4])
        self.assertEqual(starts("1,8,7,6,4,3,2/5"), [0])
        self.assertEqual(starts("6," + finish), [])
        self.assertEqual(starts("4,3," + finish), [])


if __name__ == "__main__":
    unittest.main()
