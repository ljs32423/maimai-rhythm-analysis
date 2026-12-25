"""验证逐难度人工扫键标记（mra.sweep_marks）的整条链路。

覆盖 /S 标记与源谱的语义等价比较、按人工拍号对标记文件重排（粗网格拆自由秒）、
首跑机器标记种子化、对用户编辑的保留（幂等、不覆盖），以及 mra.visualize 中
扫键环与 Break 环的绘制优先级。每个难度使用独立标记文件。"""

import tempfile
import unittest
from pathlib import Path

from mra.difficulty import rhythm_svg_path, sweep_maidata_path
from mra.meter import MeterMap
from mra.simai_parser import parse_maidata
from mra.sweep_marks import (apply_sweep_maidata, extract_sweep_difficulty,
                             reflow_sweep_maidata, strip_sweep_markers,
                             sweep_maidata_semantically_equal)
from mra.visualize import (BREAK_RING_COLOR, SWEEP_RING_COLOR, build_primitives,
                           compute_rhythm_events, ensure_sweep_maidata_for_song,
                           process_song)


MAIDATA = """&title=Sweep Test
&artist=Tester
&wholebpm=120
&first=0
&lv_5=13
&inote_5=(120){24}8,1,2,E
&lv_6=14
&inote_6=(120){16}4,6,8,E
"""


class SweepMarksTests(unittest.TestCase):
    """同时检查谱面语义与图元结果，区分标记/排版调整与真实音符、时间轴改动。

    夹具默认含 MASTER(5) 与 Re:MASTER(6) 两档，多数断言经 helper 先走真实
    初始化入口（ensure_sweep_maidata_for_song）以保证贴近实际调用路径。"""

    def make_song(self, root: Path, content: str = MAIDATA) -> Path:
        """建立独立歌曲夹具，默认同时包含 MASTER 与 Re:MASTER 以检查难度隔离。"""
        song = root / 'song'
        song.mkdir()
        (song / 'maidata.txt').write_text(content, encoding='utf-8')
        return song

    def parsed_song(self, song: Path):
        """从磁盘重新解析原谱，确保每次调用均反映测试刚写入的内容。"""
        return parse_maidata(str(song / 'maidata.txt'))

    def initialize(self, song: Path, difficulty: int):
        """走真实初始化入口，检查机器建议仅在人工文件缺失时作为初始值。"""
        return ensure_sweep_maidata_for_song(
            song, self.parsed_song(song), difficulty,
        )

    def chart_events(self, song: Path, difficulty: int):
        """构建指定难度的节奏事件，作为叠加人工扫键标记前的基准。"""
        chart = self.parsed_song(song).charts[difficulty]
        return compute_rhythm_events(chart)

    @staticmethod
    def meter(default: str, *sections: tuple[float, str]) -> MeterMap:
        """由 (起始拍, 拍号) 对快速构造测试所需的人工拍号时间轴。"""
        return MeterMap.from_dict({
            'default': default,
            'sections': [
                {'start_beat': start, 'signature': signature}
                for start, signature in sections
            ],
        })

    def test_reflow_splits_coarse_steps_without_changing_chart_semantics(self):
        """粗网格跨小节线时拆成自由秒数后语义等价且重排幂等，/S 标记数量不变。"""
        # 粗网格跨越小节线时允许拆成自由秒数，但音符时刻、标记数量和重排幂等性不变。
        content = """&title=Reflow Test
&wholebpm=120
&lv_5=13
&inote_5=(120){2}1,2/S,3,E
"""
        meter = self.meter('3/4', (0, '3/4'))

        reflowed = reflow_sweep_maidata(content, 120, {5: meter})

        self.assertIn('2{#0.5}/S,\n{#0.5},{2}3,\nE', reflowed)
        self.assertTrue(sweep_maidata_semantically_equal(content, reflowed))
        self.assertEqual(reflowed.count('/S'), 1)
        self.assertEqual(
            reflow_sweep_maidata(reflowed, 120, {5: meter}),
            reflowed,
        )

    def test_reflow_does_not_split_trailing_silence_into_free_seconds(self):
        """曲尾的静默逗号保持原分组写法，不引入无谓的 {#} 自由秒标记。"""
        content = """&title=Trailing Silence
&wholebpm=225
&lv_5=13
&inote_5=(225){1}1,,E
"""
        meter = self.meter('3/4', (0, '3/4'))

        reflowed = reflow_sweep_maidata(content, 225, {5: meter})

        self.assertNotIn('{#', reflowed)
        self.assertIn('{1}1,,\nE', reflowed)
        self.assertTrue(sweep_maidata_semantically_equal(content, reflowed))

    def test_reflow_uses_each_difficultys_meter_and_truncates_at_changes(self):
        """各难度按自己的人工拍号重排，遇到拍号切换点处截短换行（验证难度间互不影响）。"""
        content = """&title=Multi Meter
&wholebpm=120
&lv_5=13
&inote_5=(120){2}1,2,3,E
&lv_6=14
&inote_6=(120){2}4,5,6,E
"""
        maps = {
            5: self.meter('4/4', (0, '4/4'), (5, '3/4')),
            6: self.meter('3/4', (0, '3/4')),
        }

        reflowed = reflow_sweep_maidata(content, 120, maps)
        master, remaster = reflowed.split('&inote_6=')

        # MASTER：0..4、4..5（被拍号切换截短）、5..E。
        self.assertIn('1,2,\n3{#0.5},\n{#0.5},\nE', master)
        # Re:MASTER 使用独立的 3/4 配置，按 0..3、3..6 分行。
        self.assertIn('4,5{#0.5},\n{#0.5},{2}6,\nE', remaster)
        self.assertTrue(sweep_maidata_semantically_equal(content, reflowed))

    def test_semantic_comparison_rejects_real_song_or_timing_changes(self):
        """语义比较忽略 /S 标记与换行排版差异，但拒绝作者、按钮、结束标记或音符序的任何真实改动。"""
        formatted = reflow_sweep_maidata(
            MAIDATA, 120, {5: self.meter('3/4', (0, '3/4'))},
        )

        self.assertTrue(sweep_maidata_semantically_equal(MAIDATA, formatted))
        self.assertTrue(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('8,1,2', '8/S,1,2'),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('Tester', 'Changed'),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('8,1,2', '8,1,3'),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('2,\nE', '2,,\nE'),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('\nE\n', '\nX\n', 1),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('8,1,2', '8,1foo,2'),
        ))
        self.assertFalse(sweep_maidata_semantically_equal(
            MAIDATA, formatted.replace('8,1,2', '8,1/S?,2'),
        ))

    def test_scientific_notation_bpm_is_not_mistaken_for_end_marker(self):
        """科学计数法 BPM（1E+2）含字母 E，不得被当作谱面结束标记 E 而截断解析。"""
        content = """&title=Scientific BPM
&wholebpm=120
&lv_5=13
&inote_5=(120){4}1,2,3,4,(1E+2)5,6,E
"""
        meter = self.meter('7/8', (0, '7/8'))

        reflowed = reflow_sweep_maidata(content, 120, {5: meter})

        self.assertIn('{#0.25},{4}(1E+2)5,6,\nE', reflowed)
        self.assertTrue(sweep_maidata_semantically_equal(content, reflowed))

    def test_reflow_preserves_explicit_same_signature_measure_anchor(self):
        """同拍号的显式变化点（如第 7 拍重置 4/4 锚）在重排时必须保留，不能把锚点与前后小节合并。"""
        content = """&title=Reset Anchor
&wholebpm=120
&lv_5=13
&inote_5=(120){4}1,2,3,4,5,6,7,8,E
"""
        meter = MeterMap.from_dict({
            'default': '4/4',
            'sections': [
                {'start_beat': 0, 'signature': '4/4'},
                {'start_beat': 7, 'signature': '4/4'},
            ],
        })

        reflowed = reflow_sweep_maidata(content, 120, {5: meter})

        self.assertIn('1,2,3,4,\n5,6,7,\n8,\nE', reflowed)
        self.assertTrue(sweep_maidata_semantically_equal(content, reflowed))

    def test_meter_reflow_alone_does_not_make_manual_file_stale(self):
        """仅做按拍号排版重排的标记文件与源谱语义一致，apply 不应误报过期或"不一致"。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            marker_path, _ = self.initialize(song, 5)
            marker_content = marker_path.read_text(encoding='utf-8')
            meter = self.meter('3/4', (0, '3/4'))
            marker_path.write_text(
                reflow_sweep_maidata(marker_content, 120, {5: meter}),
                encoding='utf-8',
            )

            result = apply_sweep_maidata(self.chart_events(song, 5), song, 5)

            self.assertFalse(result.stale)
            self.assertFalse(any('不一致' in warning for warning in result.warnings))

    def test_first_run_seeds_machine_markers_and_never_overwrites(self):
        """首次初始化生成只含该难度的机器建议标记文件；用户编辑后再次初始化必须保留原文。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            source = song / 'maidata.txt'
            source.write_bytes(source.read_bytes().replace(b'\n', b'\r\n'))

            marker_path, created = self.initialize(song, 5)
            self.assertTrue(created)
            marker_content = marker_path.read_text(encoding='utf-8')
            self.assertIn('{24}8/S,1,2', marker_content)
            self.assertNotIn('&inote_6=', marker_content)
            self.assertEqual(marker_path, sweep_maidata_path(song, 5))
            self.assertFalse(sweep_maidata_path(song, 6).exists())
            self.assertEqual(
                strip_sweep_markers(marker_content),
                extract_sweep_difficulty(
                    source.read_text(encoding='utf-8'), 5,
                ),
            )

            marker_path.write_text(
                marker_content.replace('8/S,1,2', '8,1,2'),
                encoding='utf-8',
            )
            edited = marker_path.read_bytes()
            same_path, created_again = self.initialize(song, 5)
            self.assertFalse(created_again)
            self.assertEqual(same_path.read_bytes(), edited)

    def test_root_level_sweep_file_is_ignored_during_initialization(self):
        """歌曲根的旧式 maidata_sweep.txt 不再参与初始化，也不被读取或改写。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            root_content = MAIDATA.replace(
                '{24}8,1,2', '{24}8/S,1,2',
            ).replace(
                '{16}4,6,8', '{16}4/S,6,8',
            ).replace('\n', '\r\n')
            root_path = song / 'maidata_sweep.txt'
            root_path.write_bytes(root_content.encode('utf-8'))
            root_before = root_path.read_bytes()

            master_path, master_created = self.initialize(song, 5)
            remaster_path, remaster_created = self.initialize(song, 6)

            self.assertTrue(master_created)
            self.assertTrue(remaster_created)
            self.assertIn('{24}8/S,1,2', master_path.read_text(encoding='utf-8'))
            self.assertNotIn('/S', remaster_path.read_text(encoding='utf-8'))
            self.assertEqual(root_path.read_bytes(), root_before)

    def test_marker_presence_is_authoritative_for_add_and_remove(self):
        """事件标记依据各难度标记文件中的 /S 存在性判断；文件已一致时 apply 不产生任何写操作。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            master_path, _ = self.initialize(song, 5)
            remaster_path, _ = self.initialize(song, 6)
            master_path.write_text(
                master_path.read_text(encoding='utf-8').replace(
                    '{24}8/S,1,2', '{24}8,1,2',
                ),
                encoding='utf-8',
            )
            remaster_path.write_text(
                remaster_path.read_text(encoding='utf-8').replace(
                    '{16}4,6,8', '{16}4/S,6,8',
                ),
                encoding='utf-8',
            )
            master_before = master_path.read_bytes()
            remaster_before = remaster_path.read_bytes()

            master_events = self.chart_events(song, 5)
            master_result = apply_sweep_maidata(master_events, song, 5)
            remaster_events = self.chart_events(song, 6)
            remaster_result = apply_sweep_maidata(remaster_events, song, 6)

            self.assertFalse(master_events[0]['is_sweep_start'])
            self.assertTrue(remaster_events[0]['is_sweep_start'])
            self.assertFalse(master_result.stale)
            self.assertFalse(remaster_result.stale)
            self.assertNotEqual(master_path, remaster_path)
            self.assertEqual(master_path.read_bytes(), master_before)
            self.assertEqual(remaster_path.read_bytes(), remaster_before)

    def test_bpm_change_and_double_head_are_seeded_at_the_existing_event(self):
        """变 BPM 与双头（8/4）同时出现的首个节奏事件应被整体标记为扫键起点，无警告。"""
        content = MAIDATA.replace(
            '(120){24}8,1,2,E',
            '(120){16}1,2,(240){24}8/4,7,6,E',
        )
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp), content)
            marker_path, _ = self.initialize(song, 5)
            self.assertIn('8/4/S,7,6', marker_path.read_text(encoding='utf-8'))

            events = self.chart_events(song, 5)
            result = apply_sweep_maidata(events, song, 5)

            marked = [event for event in events if event['is_sweep_start']]
            self.assertEqual(len(marked), 1)
            self.assertEqual(sorted(note.button for note in marked[0]['notes']), [4, 8])
            self.assertFalse(result.warnings)

    def test_duplicate_marker_and_empty_beat_warn_without_breaking(self):
        """空拍上的标记与重复 /S 分别给出可读警告，解析继续而不中断。"""
        content = MAIDATA.replace('{24}8,1,2', '{16},,1,4,6')
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp), content)
            marker_path, _ = self.initialize(song, 5)
            marker_path.write_text(
                marker_path.read_text(encoding='utf-8').replace(
                    '{16},,1,4,6', '{16}/S,,1/S/S,4,6',
                ),
                encoding='utf-8',
            )
            events = self.chart_events(song, 5)
            result = apply_sweep_maidata(events, song, 5)

            self.assertTrue(events[0]['is_sweep_start'])
            self.assertTrue(any('没有对应音符事件' in warning for warning in result.warnings))
            self.assertTrue(any('重复 /S' in warning for warning in result.warnings))

    def test_malformed_marker_and_source_change_warn_without_overwrite(self):
        """无效标记（/S?）或源谱被改时 apply 置 stale 并警告，绝不覆盖用户文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            marker_path, _ = self.initialize(song, 5)
            marker_path.write_text(
                marker_path.read_text(encoding='utf-8').replace('8/S,1,2', '8/S?,1,2'),
                encoding='utf-8',
            )
            preserved = marker_path.read_bytes()
            (song / 'maidata.txt').write_text(MAIDATA.replace('Tester', 'Changed'), encoding='utf-8')
            events = self.chart_events(song, 5)
            result = apply_sweep_maidata(events, song, 5)

            self.assertTrue(result.stale)
            self.assertEqual(marker_path.read_bytes(), preserved)
            self.assertFalse(events[0]['is_sweep_start'])
            self.assertTrue(any('无效扫键标记' in warning for warning in result.warnings))
            self.assertTrue(any('不一致' in warning for warning in result.warnings))

    def test_markers_are_isolated_by_difficulty(self):
        """一个难度的标记编辑不影响其他难度事件的扫键判定。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            marker_path, _ = self.initialize(song, 5)
            marker_path.write_text(
                marker_path.read_text(encoding='utf-8').replace('{24}8/S,1,2', '{24}8,1,2'),
                encoding='utf-8',
            )
            events = self.chart_events(song, 6)
            apply_sweep_maidata(events, song, 6)

            self.assertFalse(any(event['is_sweep_start'] for event in events))

    def test_manual_break_head_keeps_break_ring_priority(self):
        """扫键起点若是 Break 音符，其高亮环必须保持 Break 色而非扫键色（优先级约定）。"""
        content = MAIDATA.replace('{24}8,1,2', '{16}1b,4,6')
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp), content)
            marker_path, _ = self.initialize(song, 5)
            marker_path.write_text(
                marker_path.read_text(encoding='utf-8').replace('1b,4,6', '1b/S,4,6'),
                encoding='utf-8',
            )
            chart = self.parsed_song(song).charts[5]
            events = compute_rhythm_events(chart)
            apply_sweep_maidata(events, song, 5)
            primitives, _ = build_primitives(events, 4, 2, 120, chart)
            rings = [primitive for primitive in primitives if primitive[0] == 'ring']

            self.assertTrue(events[0]['is_sweep_start'])
            self.assertEqual(rings[0][4], BREAK_RING_COLOR)
            self.assertNotEqual(rings[0][4], SWEEP_RING_COLOR)

    def test_visualize_force_preserves_manual_file_and_renders_marker(self):
        """强制重建时人工标记文件原样保留，且扫键标记进入渲染 SVG 产物（可被前端拾取）。"""
        content = MAIDATA.replace('{24}8,1,2', '{16}1,4,6')
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp), content)
            marker_path, _ = self.initialize(song, 5)
            marker_path.write_text(
                marker_path.read_text(encoding='utf-8').replace('1,4,6', '1/S,4,6'),
                encoding='utf-8',
            )
            preserved = marker_path.read_bytes()

            result = process_song(str(song), 'song', force=True, difficulties=[5])

            self.assertFalse(result.get('errors'))
            self.assertEqual(marker_path.read_bytes(), preserved)
            self.assertIn(SWEEP_RING_COLOR, rhythm_svg_path(song, 5).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
