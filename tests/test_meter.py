"""验证人工拍号配置的小节展开、边界编号、原文保留及绘图网格表现。

被测对象：mra.meter（TimeSignature / MeterMap / ensure_meter_file）与
mra.visualize 的 build_primitives。关键约定：所有 start_beat 使用四分音符拍轴；
难度编号 5 对应的产物目录为 outputs/MASTER/。"""

import json
import tempfile
import unittest
from pathlib import Path

from mra.meter import MeterMap, TimeSignature, ensure_meter_file
from mra.simai_parser import Chart, Note
import mra.visualize as visualize


class MeterTests(unittest.TestCase):
    """覆盖拍号解析、小节边界展开、编号规则、文件初始化幂等性及网格弱线绘制约定。

    所有 start_beat 均使用四分音符拍轴，因此 7/8 小节长度为 3.5 拍。"""

    def test_time_signature_uses_quarter_note_beat_axis(self):
        """TimeSignature.parse 的 measure_beats 以四分音符为 1 拍：4/4 为 4 拍、7/8 为 3.5 拍。"""
        self.assertEqual(TimeSignature.parse("4/4").measure_beats, 4.0)
        self.assertEqual(TimeSignature.parse("7/8").measure_beats, 3.5)

    def test_manual_sections_expand_variable_measure_boundaries(self):
        """三段变拍号（4/4→7/8→3/4）按各自小节长度展开，21 拍内得到全部小节边界。"""
        meter_map = MeterMap.from_dict({
            "default": "4/4",
            "sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 8, "signature": "7/8"},
                {"start_beat": 15, "signature": "3/4"},
            ],
        }, total_beats=21)

        self.assertEqual(
            meter_map.boundaries(0, 21),
            [0.0, 4.0, 8.0, 11.5, 15.0, 18.0, 21.0],
        )

    def test_manual_change_point_can_reset_measure_anchor(self):
        """非小节起点的拍号切换会截短此前小节并从切换点重新锚定，边界处 measure_at 取到对应新拍号。"""
        # 第 7 拍切换拍号会截短此前小节，并从切换点重新计算后续小节起点。
        meter_map = MeterMap.from_dict({
            "sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 7, "signature": "3/4"},
            ],
        }, total_beats=13)
        self.assertEqual(meter_map.boundaries(0, 13), [0.0, 4.0, 7.0, 10.0, 13.0])
        self.assertEqual(meter_map.measure_at(6.999).signature.label, "4/4")
        self.assertEqual(meter_map.measure_at(7.0).signature.label, "3/4")

    def test_measure_numbering_starts_at_chart_grid(self):
        """小节编号从曲首 0 拍的小节开始；include_end 控制是否把曲尾边界追加进编号列表。"""
        meter_map = MeterMap.from_dict({
            "default": "7/4",
            "sections": [{"start_beat": 0, "signature": "7/4"}],
        }, total_beats=28)

        self.assertEqual(
            meter_map.numbered_boundaries(28.0),
            [0.0, 7.0, 14.0, 21.0],
        )
        self.assertEqual(
            meter_map.numbered_boundaries(28.0, include_end=True),
            [0.0, 7.0, 14.0, 21.0, 28.0],
        )

    def test_measure_numbering_keeps_chart_start_without_explicit_zero_anchor(self):
        """没有显式 0 拍锚点时编号仍保留曲首 0 与人工小节起点，不被默认拍号前的空段干扰。"""
        meter_map = MeterMap.from_dict({
            "default": "4/4",
            "sections": [{"start_beat": 2, "signature": "4/4"}],
        }, total_beats=10)

        self.assertEqual(
            meter_map.numbered_boundaries(10.0),
            [0.0, 2.0, 6.0],
        )

    def test_measure_numbering_does_not_count_exact_end_boundary(self):
        """曲尾恰好落在小节边界时不计入空尾小节，避免编号比实际小节多出 1。"""
        # 曲尾恰好落在边界时默认不计入一个空尾小节，避免编号多出 1。
        meter_map = MeterMap.from_dict({
            "sections": [{"start_beat": 0, "signature": "4/4"}],
        }, total_beats=540)

        boundaries = meter_map.numbered_boundaries(540.0)

        self.assertEqual(len(boundaries), 135)
        self.assertEqual(boundaries[-1], 536.0)

    def test_missing_meter_file_is_initialized_as_editable_4_4_template(self):
        """难度无 meter.json 时 ensure_meter_file 在 outputs/MASTER/meter/ 生成带来源标记的可编辑 4/4 模板。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meter_map = ensure_meter_file(root, 5, 24)
            generated = json.loads(
                (root / "outputs" / "MASTER" / "meter" / "meter.json")
                .read_text(encoding="utf-8")
            )

        self.assertEqual(meter_map.measures[0].signature.label, "4/4")
        self.assertEqual(generated["sections"], [{
            "start_beat": 0.0,
            "signature": "4/4",
            "confidence": 1.0,
            "source": "template",
        }])

    def test_existing_meter_file_is_never_modified_when_initializer_runs_again(self):
        """对已存在的人工拍号文件重复初始化必须原样保留（逐字节比较），只返回解析结果。"""
        # 比较原始文本而非仅比较 JSON 字段，确保人工格式和额外字段也被保留。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "outputs" / "MASTER" / "meter" / "meter.json"
            output.parent.mkdir(parents=True)
            original = (
                '{\n  "version": 2,\n  "default": "3/4",\n'
                '  "sections": [{"start_beat": 0, "signature": "3/4"}],\n'
                '  "editor_note": "keep exactly"\n}\n'
            )
            output.write_text(original, encoding="utf-8")

            meter_map = ensure_meter_file(root, 5, 24)

            self.assertEqual(output.read_text(encoding="utf-8"), original)
            self.assertEqual(meter_map.measures[0].signature.label, "3/4")

    def test_initializer_does_not_consult_song_level_meter_file(self):
        """初始化只认难度目录下的 meter.json，歌曲根目录同名文件被忽略，缺失时仍按模板生成。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "meter.json").write_text(json.dumps({
                "sections": [{"start_beat": 0, "signature": "3/4"}],
            }), encoding="utf-8")

            meter_map = ensure_meter_file(root, 5, 12)
            generated = json.loads(
                (root / "outputs" / "MASTER" / "meter" / "meter.json")
                .read_text(encoding="utf-8")
            )

        self.assertEqual(meter_map.measures[0].signature.label, "4/4")
        self.assertNotIn("measures", generated)
        self.assertEqual(generated["version"], 2)
        self.assertEqual(generated["sections"][0]["source"], "template")

    def test_meter_json_serializes_only_signature_changes(self):
        """to_dict 仅持久化 default 与拍号变化点（start_beat + signature），不导出派生的 measures。"""
        meter_map = MeterMap.from_dict({
            "sections": [
                {"start_beat": 0, "signature": "4/4", "source": "manual"},
                {"start_beat": 8, "signature": "3/4", "source": "manual"},
            ],
        }, total_beats=17)
        data = meter_map.to_dict(5)
        self.assertNotIn("measures", data)
        self.assertEqual(
            [(item["start_beat"], item["signature"]) for item in data["sections"]],
            [(0.0, "4/4"), (8.0, "3/4")],
        )

    def test_explicit_meter_change_after_last_note_is_preserved(self):
        """最后一个音符之后的人工拍号变化也要保留（超出 total_beats 仍可查询），不能因无音符而被丢弃。"""
        meter_map = MeterMap.from_dict({
            "sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 8, "signature": "11/8"},
                {"start_beat": 19, "signature": "4/4"},
            ],
        }, total_beats=17)

        self.assertEqual(
            [
                (section["start_beat"], section["signature"])
                for section in meter_map.signature_sections()
            ],
            [(0.0, "4/4"), (8.0, "11/8"), (19.0, "4/4")],
        )
        self.assertEqual(meter_map.measure_at(19).signature.label, "4/4")

    def test_renderer_draws_half_beat_measure_boundary_and_change_label(self):
        """绘图器在半拍位置（7/8 小节的 11.5 拍）画出强小节线并在变化点输出 "7/8" 文本标注。"""
        meter_map = MeterMap.from_dict({
            "sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 8, "signature": "7/8"},
            ],
        }, total_beats=15)
        chart = Chart("13", "Tester", [], [(0.0, 120.0)])

        primitives, _ = visualize.build_primitives(
            [], 16, 15, 120, chart, meter_map,
        )
        boundary_x = visualize.PAD_X + 11.5 * visualize.PX_PER_BEAT

        self.assertTrue(any(
            primitive[0] == "line" and abs(primitive[1] - boundary_x) < 1e-6
            and primitive[-1] == 2.0
            for primitive in primitives
        ))
        self.assertTrue(any(
            primitive[0] == "text" and primitive[3] == "7/8"
            for primitive in primitives
        ))

    def test_renderer_hides_dense_weak_lines_for_special_meter_grid(self):
        """3/16 这类高密度拍号只保留强小节线，抑制 0.25 步进的弱线与点，避免网格过密。"""
        meter_map = MeterMap.from_dict({
            "default": "3/16",
            "sections": [{"start_beat": 0, "signature": "3/16"}],
        }, total_beats=2.25)
        chart = Chart("13", "Tester", [], [(0.0, 120.0)])

        primitives, _ = visualize.build_primitives(
            [], 4, 2.25, 120, chart, meter_map,
        )

        def x_at(beat):
            return visualize.PAD_X + beat * visualize.PX_PER_BEAT

        for boundary in (0.0, 0.75, 1.5, 2.25):
            self.assertTrue(any(
                primitive[0] == "line"
                and abs(primitive[1] - x_at(boundary)) < 1e-6
                and primitive[-1] == 2.0
                for primitive in primitives
            ))
        for denominator_beat in (0.25, 0.5, 1.0, 1.25, 1.75, 2.0):
            self.assertFalse(any(
                primitive[0] == "line"
                and abs(primitive[1] - x_at(denominator_beat)) < 1e-6
                and primitive[-1] == 0.85
                for primitive in primitives
            ))
            self.assertFalse(any(
                primitive[0] == "dot"
                and abs(primitive[1] - x_at(denominator_beat)) < 1e-6
                for primitive in primitives
            ))

    def test_renderer_hides_weak_lines_for_eighth_note_meter(self):
        """以八分音符为分母的 7/8 拍号小节内不绘制 0.85 宽的弱线。"""
        meter_map = MeterMap.from_dict({
            "default": "7/8",
            "sections": [{"start_beat": 0, "signature": "7/8"}],
        }, total_beats=3.5)
        chart = Chart("13", "Tester", [], [(0.0, 120.0)])

        primitives, _ = visualize.build_primitives(
            [], 4, 3.5, 120, chart, meter_map,
        )

        for denominator_beat in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
            x = visualize.PAD_X + denominator_beat * visualize.PX_PER_BEAT
            self.assertFalse(any(
                primitive[0] == "line"
                and abs(primitive[1] - x) < 1e-6
                and primitive[-1] == 0.85
                for primitive in primitives
            ))

    def test_renderer_hides_weak_lines_for_compound_meter(self):
        """复拍号 6/8 的小节内部同样不绘制弱线，只保留每小节的强边界。"""
        meter_map = MeterMap.from_dict({
            "default": "6/8",
            "sections": [{"start_beat": 0, "signature": "6/8"}],
        }, total_beats=3)
        chart = Chart("13", "Tester", [], [(0.0, 120.0)])

        primitives, _ = visualize.build_primitives(
            [], 4, 3, 120, chart, meter_map,
        )

        weak_line_beats = {
            round((primitive[1] - visualize.PAD_X) / visualize.PX_PER_BEAT, 6)
            for primitive in primitives
            if primitive[0] == "line" and primitive[-1] == 0.85
        }
        self.assertEqual(
            {beat for beat in weak_line_beats if 0 < beat < 3},
            set(),
        )

    def test_renderer_draws_quarter_note_meter_weak_lines(self):
        """以四分音符为分母的 5/4 拍号在小节内整拍位置（1~4 拍）绘制弱线作为细分参考。"""
        meter_map = MeterMap.from_dict({
            "default": "5/4",
            "sections": [{"start_beat": 0, "signature": "5/4"}],
        }, total_beats=5)
        chart = Chart("13", "Tester", [], [(0.0, 120.0)])

        primitives, _ = visualize.build_primitives(
            [], 8, 5, 120, chart, meter_map,
        )

        weak_line_beats = {
            round((primitive[1] - visualize.PAD_X) / visualize.PX_PER_BEAT, 6)
            for primitive in primitives
            if primitive[0] == "line" and primitive[-1] == 0.85
        }
        self.assertEqual(
            {beat for beat in weak_line_beats if 0 < beat < 5},
            {1.0, 2.0, 3.0, 4.0},
        )


if __name__ == "__main__":
    unittest.main()
