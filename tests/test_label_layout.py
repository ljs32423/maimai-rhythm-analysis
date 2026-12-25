"""密集时值的横坐标、折行、图像分段与非等距间隔。"""
import unittest
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from PIL import Image

from mra import visualize as v
from mra.simai_parser import parse_maidata_content


def chart_and_events(notes):
    song = parse_maidata_content(f"&wholebpm=120\n&lv_5=14\n&inote_5=(120){notes}E\n")
    chart = song.charts[5]
    return chart, v.compute_rhythm_events(chart)


def labels_in(primitives, row=0):
    top = row * v.ROW_H + v.NOTE_AREA_H + v.LABEL_GAP
    return sorted((p for p in primitives if p[0] == 'text' and top < p[2] < top + v.LABEL_AREA_H),
                  key=lambda p: p[1])


class LabelLayoutTests(unittest.TestCase):
    def assert_clear(self, labels, row=0):
        top = row * v.ROW_H + v.NOTE_AREA_H + v.LABEL_GAP
        for p in labels:
            self.assertEqual(p[8], 'middle')
            self.assertGreater(p[9], 0)
            self.assertGreaterEqual(p[2] - p[5] * .375, top)
            self.assertLessEqual(p[2] + p[5] * .375, top + v.LABEL_AREA_H)
        for a, b in combinations(labels, 2):
            if abs(a[2] - b[2]) < .375 * (a[5] + b[5]):
                self.assertGreater(b[1] - a[1], (a[9] + b[9]) / 2, (a, b))

    def test_single_row_keeps_original_sizes_and_fits_last_48th(self):
        chart, events = chart_and_events("{16}1,2,3,{32}4,5,6,{48}7,8,1,2,{16}3,4,")
        prims, _ = v.build_primitives(events, 8, 8, 120, chart)
        labels = labels_in(prims)
        self.assertEqual([p[3] for p in labels], [e['nv_label'] for e in events])
        self.assertEqual({p[2] for p in labels}, {v.LABEL_CY})
        self.assertEqual(labels[0][5], 13.2)
        self.assert_clear(labels)

    def test_native_png_keeps_the_final_dash(self):
        chart, events = chart_and_events("{16}1,2,3,4,")
        prims, _ = v.build_primitives(events, 1, 1, 120, chart, timed=True)
        _, x, y, text, *_ = labels_in(prims)[-1]
        self.assertEqual(text, '-')
        x, y = round(x), round(y)
        with TemporaryDirectory() as tmp:
            path = v.render_compact_strip_png(events, 1, 120, chart, Path(tmp) / "strip.png")
            with Image.open(path) as image:
                dash = image.crop((x - 4, y - 3, x + 4, y + 3)).convert("L")
                self.assertLess(dash.getextrema()[0], 250)

    def test_three_bursts_stagger_only_where_needed_and_restart_on_top(self):
        # 与截图相同的三组，第四键的时值依次为 16、16、32，圆点配色均取 96。
        chart, events = chart_and_events("{96}7b,6,5,4,,,,,,7b,6,5,4,,,,,,7b,6,5,4,,,{16}1,2,")
        prims, _ = v.build_primitives(events, 8, 8, 120, chart, timed=True)
        labels = labels_in(prims)
        self.assertEqual([p[3] for p in labels], ['96'] * 3 + ['16'] + ['96'] * 3 +
                         ['16'] + ['96'] * 3 + ['32', '16', '-'])
        self.assertEqual([p[2] for p in labels], [49.5, 56.5] * 6 + [53, 53])
        self.assertEqual([p[1] for p in labels], [p[1] for p in prims if p[0] == 'ring'])
        self.assertEqual({p[4] for p in labels[:12]}, {'#2020ff'})
        self.assert_clear(labels)

    def test_merge_anchors_first_value_and_keeps_changed_tail(self):
        for notes, expected in (
            ("{128}1,2,3,4" + "," * 61 + "5,", ['128', '×3', '128/61', '-']),
            ("{192}1,2,3,{16}4,5,", ['192', '×3', '16', '-']),
            ("{64}1,2,3,4" + "," * 29 + "5,", ['64', '×3', '64/29', '-']),
        ):
            with self.subTest(notes=notes):
                chart, events = chart_and_events(notes)
                prims, _ = v.build_primitives(events, 8, 8, 120, chart, timed=True)
                labels = labels_in(prims)
                keys = [p[1] for p in prims if p[0] == 'ring']
                self.assertEqual(len(keys), 5)
                self.assertEqual([p[3] for p in labels], expected)
                self.assertEqual([p[1] for p in labels], [keys[i] for i in (0, 1, 3, 4)])
                self.assert_clear(labels)

    def test_mixed_values_are_never_elided_or_shifted(self):
        chart, events = chart_and_events("{128}1,{192}2,{128}3" + "," * 45 + "4,")
        prims, _ = v.build_primitives(events, 8, 8, 120, chart, timed=True)
        labels = labels_in(prims)
        self.assertEqual([p[3] for p in labels], ['128', '192', '128/45', '-'])
        self.assertEqual([p[1] for p in labels], [p[1] for p in prims if p[0] == 'ring'])
        self.assert_clear(labels)

    def test_long_fraction_reaches_past_its_immediate_neighbor(self):
        # 48 和 96 相隔 9px，单独能放下，但后面的长分数会跨过 96。
        chart, events = chart_and_events("{48}1,{96}2,{64}3" + "," * 127 + "4,")
        prims, _ = v.build_primitives(events, 16, 16, 120, chart, timed=True)
        labels = labels_in(prims)
        self.assertEqual([p[3] for p in labels], ['48', '96', '64/127', '-'])
        self.assert_clear(labels)

    def test_adjacent_merged_runs_do_not_draw_brackets_over_counts(self):
        chart, events = chart_and_events("{384}1,2,3,{96}4,5,6,7,8,{16}1,2,")
        prims, _ = v.build_primitives(events, 8, 8, 120, chart, timed=True)
        labels = labels_in(prims)
        self.assertEqual([p[3] for p in labels], ['384', '×3', '96', '×5', '16', '-'])
        self.assert_clear(labels)
        for _, x1, _, x2, _, _, stroke in (p for p in prims if p[0] == 'line' and p[2] > v.NOTE_AREA_H):
            for p in labels:
                if p[3].startswith('×'):
                    margin = (p[9] + stroke) / 2
                    self.assertFalse(min(x1, x2) - margin < p[1] < max(x1, x2) + margin)

    def test_layout_uses_the_same_positions_as_notes(self):
        chart, events = chart_and_events("{96}1,2,3,{16}4,5,")
        for i, event in enumerate(events):
            event['display_beat'] = i / 4
        timed, _ = v.build_primitives(events, 8, 8, 120, chart, timed=True)
        folded, _ = v.build_primitives(events, 8, 8, 120, chart)
        self.assertEqual({p[2] for p in labels_in(folded)}, {v.LABEL_CY})
        self.assertEqual([p[2] for p in labels_in(timed)[:4]], [49.5, 56.5] * 2)
        for prims in (timed, folded):
            self.assertEqual([p[1] for p in labels_in(prims)], [p[1] for p in prims if p[0] == 'ring'])

    def test_folded_boundary_restarts_group_but_svg_tiles_share_layout(self):
        chart, events = chart_and_events("{192}1,2,3,4,5,6,{16}7,8,")
        for event in events:
            event['beat'] += 8 - 3 / 48
            event['display_beat'] = event['beat']
        prims, _ = v.build_primitives(events, 8, 16, 120, chart)
        for row in (0, 1):
            labels = labels_in(prims, row)
            self.assert_clear(labels, row)
            self.assertEqual(labels[0][3], '192')
            self.assertTrue(any(p[3].startswith('×') for p in labels))
        self.assertEqual(labels_in(prims, 1)[0][1], v.PAD_X)
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "strip"
            v.render_strip_svg_segments(events, 16, 120, chart, str(base))
            tiles = [ElementTree.parse(name) for name in v.strip_segment_paths(str(base), 16)]
            def read_labels(tile):
                return [(node.text, node.get('x'), node.get('y')) for node in tile.iterfind('.//{*}text')
                        if float(node.get('y')) > v.NOTE_AREA_H]
            self.assertEqual(read_labels(tiles[0]), read_labels(tiles[1]))
            self.assertEqual([p[0] for p in read_labels(tiles[0])].count('×6'), 1)
