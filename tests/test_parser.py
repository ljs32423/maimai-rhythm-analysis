"""验证 Simai 谱面语法解析语义（mra.simai_parser）。

覆盖时值换算（含显式 BPM、自由秒数）、变 BPM 时间轴、复合/特殊音符（触摸长按、
中心 C1、Break/EX、连滑、扫键标记）以及 maidata 元数据与等级文本的解析约定。"""

import tempfile
import unittest
from pathlib import Path

from mra.simai_parser import (
    NoteType,
    parse_hold_duration,
    parse_inote,
    parse_level_text,
    parse_maidata,
    parse_maidata_content,
    parse_slide_duration,
    time_to_beat,
)


class ParserTests(unittest.TestCase):
    """使用最小谱面片段隔离语法特性，时间以秒比较，节拍以四分音符为一拍。

    夹具刻意保持最短（单行 inote_5），便于定位每个语法特性对应的解析分支。"""

    def test_quarter_note_duration(self):
        """120 BPM 下四分音符长按（4:1）时值应为 0.5 秒。"""
        self.assertAlmostEqual(parse_hold_duration("4:1", 120), 0.5)

    def test_duration_with_explicit_bpm(self):
        """时值前带 "240#" 显式 BPM 时按 240 BPM 换算，八分音符为 0.125 秒。"""
        self.assertAlmostEqual(parse_hold_duration("240#8:1", 120), 0.125)

    def test_zero_hold_default_respects_its_own_bpm(self):
        # 拍网翻倍后零时长 HOLD 仍按原 BPM 算松手键音，后续音符使用谱面 BPM。
        original, _, _ = parse_inote("(88.8){16}1h[1:0]/C1h[1:0],2-5[8:1],E", 88.8)
        doubled, timeline, _ = parse_inote(
            "(177.6){8}1h[88.8#1:0]/C1h[88.8#1:0],2-5[88.8#8:1],3h,4h[1:0],E", 177.6,
        )
        self.assertEqual(doubled[:len(original)], original)
        self.assertEqual(timeline, [(0.0, 177.6)])
        self.assertEqual(doubled[-2].duration_sec, original[0].duration_sec / 2)
        self.assertEqual(doubled[-1].duration_sec, doubled[-2].duration_sec)

    def test_slide_uses_one_beat_default_wait(self):
        """滑条省略等待段时默认等待半个总时长：4:1 拆为等待 0.5s + 移动 0.5s，总计 1.0s。"""
        total, wait, travel = parse_slide_duration("4:1", 120)
        self.assertAlmostEqual(wait, 0.5)
        self.assertAlmostEqual(travel, 0.5)
        self.assertAlmostEqual(total, 1.0)

    def test_slide_supports_explicit_wait(self):
        """"##" 显式等待段后总时长 = 等待 + 移动，等待不再默认占用一半。"""
        total, wait, travel = parse_slide_duration("8:1##4:1", 120)
        self.assertAlmostEqual(wait, 0.25)
        self.assertAlmostEqual(travel, 0.5)
        self.assertAlmostEqual(total, 0.75)

    def test_time_to_beat_across_bpm_change(self):
        """跨 BPM 段换算节拍数：前 1 秒 120 BPM 走 2 拍，之后 0.5 秒 240 BPM 再走 2 拍。"""
        # 前 1 秒为 2 拍，随后 0.5 秒在 240 BPM 下再走 2 拍，总计 4 拍。
        timeline = [(0.0, 120), (1.0, 240)]
        self.assertAlmostEqual(time_to_beat(1.5, timeline), 4.0)

    def test_comma_advances_by_division(self):
        """"{4}" 表示每逗号推进 1/4 小节即 1 拍（120 BPM 下 0.5s），音符按等拍距摆放。"""
        notes, _, division = parse_inote("(120){4}1,2,E", 120)
        self.assertEqual(division, 4)
        self.assertEqual(len(notes), 2)
        self.assertAlmostEqual(notes[1].time_sec, 0.5)

    def test_free_comma_duration(self):
        """"{#0.125}" 用自由秒数控制逗号推进，音符按绝对秒差放置。"""
        notes, _, _ = parse_inote("{#0.125}1,2,E", 120)
        self.assertAlmostEqual(notes[1].time_sec, 0.125)

    def test_bpm_change_is_recorded(self):
        """行内 "(240)" 变 BPM 会写入时间轴（变化发生在当前音符时刻），音符本身不额外偏移。"""
        notes, timeline, _ = parse_inote("(120){4}1,(240)2,E", 120)
        self.assertEqual(timeline, [(0.0, 120.0), (0.5, 240.0)])
        self.assertAlmostEqual(notes[1].time_sec, 0.5)

    def test_notes_keep_equal_beat_spacing_across_bpm_change(self):
        """变 BPM 后音符仍按拍等距排列，验证时值语义与拍轴而非秒轴绑定。"""
        notes, timeline, _ = parse_inote("(120){4}1,(240)2,3,E", 120)
        beats = [time_to_beat(note.time_sec, timeline) for note in notes]
        self.assertEqual(beats, [0.0, 1.0, 2.0])

    def test_touch_hold_and_firework(self):
        """A1hf 解析为触摸长按（含传感器编号、烟花标记与按 4:1 换算的时长）。"""
        notes, _, _ = parse_inote("A1hf[4:1],E", 120)
        self.assertEqual(notes[0].note_type, NoteType.TOUCH_HOLD)
        self.assertEqual(notes[0].extra["sensor"], "A1")
        self.assertTrue(notes[0].is_firework)
        self.assertAlmostEqual(notes[0].duration_sec, 0.5)

    def test_center_touch_c1_consumes_optional_number(self):
        """中心触摸 C1 的数字属于传感器写法，不得额外产生一颗 1 号 TAP。"""
        # C1 的数字是中心触摸传感器写法的一部分，不能额外产生一个 1 号 TAP。
        notes, _, _ = parse_inote("{16}C1,,5,E", 120)

        self.assertEqual(len(notes), 2)
        self.assertEqual(notes[0].note_type, NoteType.TOUCH)
        self.assertEqual(notes[0].extra["sensor"], "C")
        self.assertEqual(notes[1].note_type, NoteType.TAP)
        self.assertEqual(notes[1].button, 5)

    def test_break_ex_note(self):
        """后缀 "bx" 表示 Break + EX 双重标记，解析后同时带有 is_ex。"""
        notes, _, _ = parse_inote("1bx,E", 120)
        self.assertEqual(notes[0].note_type, NoteType.BREAK)
        self.assertTrue(notes[0].is_ex)

    def test_sweep_markers_keep_group_timing(self):
        """{24} 下扫键标记按每组推进 4/24=1/6 拍，标记时刻保持与普通音符一致的时值。"""
        notes, _, _ = parse_inote("{24}1/S,2/S,E", 120)
        markers = [note for note in notes if note.note_type == NoteType.SWEEP_MARKER]

        self.assertEqual(len(markers), 2)
        self.assertAlmostEqual(markers[0].time_sec, 0.0)
        self.assertAlmostEqual(markers[1].time_sec, 1 / 12)

    def test_break_hold_keeps_break_flag_before_or_after_hold_marker(self):
        """Break 标记出现在长按标识前（bh）或后（hb）时都解析为 Break 长按。"""
        notes, _, _ = parse_inote("1bh[4:1],2hb[4:1],E", 120)

        self.assertEqual(notes[0].note_type, NoteType.HOLD)
        self.assertTrue(notes[0].is_break)
        self.assertEqual(notes[1].note_type, NoteType.HOLD)
        self.assertTrue(notes[1].is_break)

    def test_break_hold_star_slide_head_keeps_break_flag(self):
        """星型滑条头（1bh[4:1]-4）是长按且带 Break 与 star 标记，属性不被滑条语法覆盖。"""
        notes, _, _ = parse_inote("1bh[4:1]-4[8:1],E", 120)
        head = notes[0]

        self.assertEqual(head.note_type, NoteType.HOLD)
        self.assertTrue(head.is_break)
        self.assertTrue(head.is_star)

    def test_ex_break_hold_modifiers_do_not_split_duration_into_taps(self):
        for modifiers in ("hbx", "hxb", "bxh", "xbh", "bhx", "xhb"):
            with self.subTest(modifiers=modifiers):
                notes, _, _ = parse_inote(f"4{modifiers}[8:1]/8hb[8:1],E", 120)
                self.assertEqual([n.button for n in notes], [4, 8])
                self.assertTrue(all(n.note_type == NoteType.HOLD and n.is_break for n in notes))
                self.assertTrue(notes[0].is_ex)
                self.assertFalse(notes[1].is_ex)
                self.assertAlmostEqual(notes[0].duration_sec, 0.25)

    def test_connected_slide_with_v_turn_keeps_timing_and_path(self):
        notes, _, _ = parse_inote("4bxv7V51[2:1]b,1-4V68-5[8:9],E", 120)
        self.assertEqual(len(notes), 4)
        first, second = notes[1], notes[3]
        self.assertTrue(first.is_break)
        self.assertAlmostEqual(first.duration_sec, 1.5)
        self.assertEqual(first.extra["path"][-1], {"op": "V", "pass": 5, "to": 1})
        self.assertEqual([s["to"] for s in second.extra["path"]], [4, 8, 5])
        self.assertAlmostEqual(second.duration_sec, 2.75)

    def test_connected_slide(self):
        """多段路径（q 连接）属于同一滑条对象，需保留 connected、末端按钮与完整路径段数。"""
        # 多段路径属于同一滑条对象，末端按钮和路径段数都必须保留。
        notes, _, _ = parse_inote("1-4q7-2[4:1],E", 120)
        slide = next(note for note in notes if note.note_type == NoteType.SLIDE)
        self.assertTrue(slide.extra["connected"])
        self.assertEqual(slide.end_button, 2)
        self.assertEqual(len(slide.extra["path"]), 3)

    def test_same_origin_slides(self):
        """"*" 连续滑条共享起点，应各自解析成独立的滑条对象并保留各自末端按钮。"""
        notes, _, _ = parse_inote("1-4[4:1]*-6[8:1],E", 120)
        slides = [note for note in notes if note.note_type == NoteType.SLIDE]
        self.assertEqual([note.end_button for note in slides], [4, 6])

    def test_break_slide_before_or_after_duration_does_not_add_taps(self):
        for token in ("4-1b[8:1]", "4-1[8:1]b"):
            with self.subTest(token=token):
                notes, _, _ = parse_inote(token + ",E", 120)
                self.assertEqual([n.note_type for n in notes], [NoteType.TAP, NoteType.SLIDE])
                head, slide = notes
                self.assertFalse(head.is_break)
                self.assertTrue(slide.is_break)
                self.assertEqual(slide.end_button, 1)
                self.assertAlmostEqual(slide.duration_sec, 0.75)
                self.assertAlmostEqual(slide.extra["segments"][0]["travel"], 0.25)

    def test_multisegment_branches_have_independent_break_flags_and_timing(self):
        notes, _, _ = parse_inote("1b-4[2:1]*<8-5-8[2:1]b*qq6[8:1],E", 120)
        head, first, second, third = notes
        self.assertTrue(head.is_break)
        self.assertTrue(all(n.note_type == NoteType.SLIDE and n.button == 1 for n in notes[1:]))
        self.assertEqual([n.is_break for n in notes[1:]], [False, True, False])
        self.assertEqual([n.end_button for n in notes[1:]], [4, 8, 6])
        self.assertEqual([n.duration_sec for n in notes[1:]], [1.5, 1.5, 0.75])
        self.assertFalse(first.extra["connected"])
        self.assertTrue(second.extra["connected"])
        self.assertEqual([s["to"] for s in second.extra["segments"]], [8, 5, 8])
        self.assertEqual(third.extra["slide_op"], "qq")

    def test_parse_maidata(self):
        """从文件解析 maidata：标题/作者等元数据与难度 5 的谱师、音符数保持一致。"""
        content = """&title=Test Song
&artist=Tester
&wholebpm=120
&first=0.25
&genre=GAME
&version=TEST
&lv_5=12.5
&des_5=Chart Author
&inote_5=(120){4}1,2,E
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "maidata.txt"
            path.write_text(content, encoding="utf-8")
            song = parse_maidata(str(path))
        self.assertEqual(song.title, "Test Song")
        self.assertEqual(song.charts[5].designer, "Chart Author")
        self.assertEqual(len(song.charts[5].notes), 2)

    def test_parse_maidata_content_without_temporary_file(self):
        """直接从字符串内容解析（不落盘），与文件入口得到相同的歌曲与谱面对象。"""
        content = """&title=In Memory
&artist=Tester
&wholebpm=120
&lv_5=12
&inote_5=(120){4}1,2,E
"""
        song = parse_maidata_content(content)

        self.assertEqual(song.title, "In Memory")
        self.assertEqual(len(song.charts[5].notes), 2)

    def test_parse_level_text_keeps_plus_levels(self):
        """等级文本保留 "10+" 与 "13.5" 等原始写法，不强行转成数值而丢失加号语义。"""
        self.assertEqual(parse_level_text("10+"), "10+")
        self.assertEqual(parse_level_text("13.5"), "13.5")

    def test_parse_maidata_accepts_plus_level(self):
        """文件中的 "&lv_5=10+" 也应解析为等级字符串 "10+"，保证 CLI 全链路可用。"""
        content = """&title=Plus Song
&artist=Tester
&wholebpm=120
&lv_5=10+
&inote_5=(120){4}1,2,E
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "maidata.txt"
            path.write_text(content, encoding="utf-8")
            song = parse_maidata(str(path))
        self.assertEqual(song.charts[5].level, "10+")


if __name__ == "__main__":
    unittest.main()
