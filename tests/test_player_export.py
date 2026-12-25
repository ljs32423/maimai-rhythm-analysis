"""验证播放器导出协议（mra.export_player）、小节编号、指纹缓存与桌面后端（mra.desktop_backend）的 JSON Lines 事件。

全部用例运行在临时歌曲目录：媒体只需占位字节文件、不参与真实解码；
对比内容指纹与 mtime 以验证场景缓存的跳过/重建判定。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mra import desktop_backend
from mra.difficulty import sweep_json_path, sweep_maidata_path
from mra.export_player import SCHEMA_VERSION, export_player, player_scene
from mra.simai_parser import parse_maidata, parse_maidata_content
from mra.sweeps import SweepEdits
from mra.visualize import BREAK_RING_COLOR, SWEEP_RING_COLOR


MAIDATA = """&title=播放器 测试
&artist=Tester
&wholebpm=120
&first=0
&genre=maimai
&version=TEST
&des_5=Designer
&lv_5=13+
&inote_5=(120){4}1,A1,3b,4x,E
"""


class PlayerExportTests(unittest.TestCase):
    """在临时歌曲目录检查导出内容，媒体只需占位文件，不参与实际解码。

    make_song 夹具刻意使用含中文与空格的目录名，覆盖非 ASCII/空白路径的序列化。"""

    def make_song(self, root: Path) -> Path:
        """构造含中文/空格路径、封面、视频和 0.125 秒偏移的最小歌曲夹具。"""
        song = root / "曲名 with spaces [DX]"
        song.mkdir()
        (song / "maidata.txt").write_text(MAIDATA, encoding="utf-8")
        (song / "bg.png").write_bytes(b"cover")
        (song / "track.mp3").write_bytes(b"audio")
        preview = song / "outputs" / "MASTER" / "video" / "preview.mp4"
        preview.parent.mkdir(parents=True)
        preview.write_bytes(b"video")
        offset = song / "outputs" / "MASTER" / "sync" / "offset.txt"
        offset.parent.mkdir(parents=True)
        offset.write_text("0.125\n", encoding="utf-8")
        return song

    def test_export_writes_versioned_manifest_and_shared_scene(self):
        """导出生成带 schema 版本的主清单与共享 scene，scene 图元按 (x0, order) 排序且含三类基本图元。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            manifest_path = export_player(song, 5)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            scene_path = manifest_path.parent / manifest["scene"]["path"]
            scene = json.loads(scene_path.read_text(encoding="utf-8"))

            self.assertEqual(manifest["schema_version"], SCHEMA_VERSION)
            self.assertEqual(scene["schema_version"], SCHEMA_VERSION)
            self.assertEqual(manifest["song"]["title"], "播放器 测试")
            self.assertEqual(manifest["chart"]["level"], "13+")
            self.assertEqual(manifest["media"]["video_offset_sec"], 0.125)
            self.assertTrue(manifest["media"]["preview_video"].endswith("preview.mp4"))
            self.assertEqual(scene["primitive_count"], len(scene["primitives"]))
            self.assertGreater(scene["primitive_count"], 0)
            self.assertEqual(
                scene["primitives"],
                sorted(scene["primitives"], key=lambda item: (item["x0"], item["order"])),
            )
            types = {item["type"] for item in scene["primitives"]}
            self.assertTrue({"circle", "ring", "text"}.issubset(types))

    def test_fingerprint_skips_unchanged_scene_and_rebuilds_changed_input(self):
        """输入指纹未变时 scene.json 不重写（mtime 相同）；maidata 内容一改即重建并更新清单。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            manifest_path = export_player(song, 5)
            scene_path = manifest_path.parent / "scene.json"
            original_mtime = scene_path.stat().st_mtime_ns
            export_player(song, 5)
            self.assertEqual(scene_path.stat().st_mtime_ns, original_mtime)

            maidata = song / "maidata.txt"
            maidata.write_text(MAIDATA.replace("Tester", "Changed"), encoding="utf-8")
            export_player(song, 5)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["song"]["artist"], "Changed")

    def test_timed_scene_preserves_raw_fine_grid_beats_and_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self.make_song(Path(tmp))
            path = folder / "maidata.txt"
            path.write_text(MAIDATA.replace("{4}1,A1,3b,4x,E", "{96}1,,,,,2,,,,,3,,,,4,,,,,5,,,,,6,E"),
                            encoding="utf-8")
            _, scene = player_scene(folder, parse_maidata(path), 5, live=True)
            points = [item["x"] for item in scene["primitives"] if item["type"] in ("circle", "diamond")]
            self.assertEqual(len(points), 6)
            for x, step in zip(points, (0, 5, 10, 14, 19, 24)):
                self.assertAlmostEqual(x, scene["pad_x"] + scene["px_per_beat"] * step / 24)
            labels = [p.get("text") for p in scene["primitives"]]
            self.assertEqual(labels.count("96/5"), 4)
            self.assertEqual(labels.count("24"), 1)
            self.assertNotIn("20", labels)

    def test_pandora_expert_break_star_heads(self):
        """红潘双分支共用一个绝赞头，尾段普通星头之后连续九个绝赞头。"""
        song = parse_maidata_content(
            "&wholebpm=150\n&lv_4=13.9\n&inote_4=(150){4}6b<3[8:3]*qq3[8:3],"
            "(225)5b>2[4:1]*<8[4:1],,,3-6[8:1],7b-2[8:1],1b-6[8:1],"
            "8b-3[8:1],2b-5[8:1],7b-4[8:1],3b-8[8:1],6b-1[8:1],2bq4[4:9],7bpp5[1:2],E"
        )
        with tempfile.TemporaryDirectory() as tmp:
            _, scene = player_scene(Path(tmp), song, 4, live=True)
        rings = [p["stroke"] for p in scene["primitives"] if p["type"] in ("ring", "diamond_ring")]
        self.assertEqual(rings, [BREAK_RING_COLOR] * 2 + ["#ffffff"] + [BREAK_RING_COLOR] * 9)

    def test_sweep_marker_change_invalidates_scene_cache(self):
        """人工扫键文件被纳入输入指纹：改动 JSON 标记后指纹变化、scene 重建并出现扫键色环。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            manifest_path = export_player(song, 5)
            first_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            first_hash = first_manifest["input_fingerprints"]["sweep_sha256"]

            self.assertFalse(sweep_maidata_path(song, 5).exists())
            path = sweep_json_path(song, 5)
            self.assertFalse(path.exists())
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(SweepEdits(added=frozenset({0})).serialize(5), encoding="utf-8")
            export_player(song, 5)
            second_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            second_hash = second_manifest["input_fingerprints"]["sweep_sha256"]
            scene = json.loads((manifest_path.parent / "scene.json").read_text(encoding="utf-8"))

            self.assertNotEqual(second_hash, first_hash)
            self.assertTrue(any(
                primitive["type"] == "ring" and primitive["stroke"] == SWEEP_RING_COLOR
                for primitive in scene["primitives"]
            ))

    def test_measure_numbering_keeps_empty_measures_before_first_note(self):
        """首个音符前的空小节也计入小节编号，leading 空白逗号不被折叠掉。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            maidata = song / "maidata.txt"
            maidata.write_text(
                MAIDATA.replace("{4}1,A1,3b,4x,E", "{4},,,,1,A1,3b,4x,E"),
                encoding="utf-8",
            )

            manifest_path = export_player(song, 5)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(
                manifest["timing"]["measure_boundaries"],
                [0.0, 4.0],
            )

    def test_measure_numbering_does_not_count_slide_end_boundary(self):
        """滑条末端恰好撞上下个小节边界不代表出现新小节，编号不得因此多计。"""
        # 滑条末端碰到下一小节边界，不代表在那里又出现了一个需要计数的小节。
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            maidata = song / "maidata.txt"
            maidata.write_text(
                MAIDATA.replace(
                    "{4}1,A1,3b,4x,E",
                    "{4}1-2[4:3],2,,,E",
                ),
                encoding="utf-8",
            )

            manifest_path = export_player(song, 5)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(
                manifest["timing"]["measure_boundaries"],
                [0.0],
            )

    def test_measure_numbering_counts_instant_note_on_end_boundary(self):
        """普通瞬时音符落在小节边界上时该小节被计数（与滑条末端结束语义不同）。"""
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            maidata = song / "maidata.txt"
            maidata.write_text(
                MAIDATA.replace(
                    "{4}1,A1,3b,4x,E",
                    "{4}1,,,,2,E",
                ),
                encoding="utf-8",
            )

            manifest_path = export_player(song, 5)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(
                manifest["timing"]["measure_boundaries"],
                [0.0, 4.0],
            )

    def test_backend_export_stdout_is_json_lines_only(self):
        """桌面后端导出 stdout 必须逐行可解码为 JSON 事件，混入普通日志会破坏协议故要能被发现。"""
        # 逐行 JSON 解码也能发现误混入标准输出的普通日志，保护桌面端通信格式。
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            with mock.patch("sys.stdout") as stdout:
                stdout.write.side_effect = None
                result = desktop_backend.main([
                    "export", "--song-dir", str(song), "--difficulty", "5",
                    "--json-progress",
                ])
            self.assertEqual(result, 0)
            emitted = "".join(call.args[0] for call in stdout.write.call_args_list
                              if call.args)
            lines = [json.loads(line) for line in emitted.splitlines() if line.strip()]
            self.assertEqual(lines[0]["event"], "started")
            self.assertEqual(lines[-1]["event"], "completed")

    def test_backend_full_analysis_reuses_context_and_alignment_cache_by_default(self):
        """默认分析共享同一 analysis 上下文与对齐结果：align 不强制重建且各产物复用同一对象引用。"""
        # 替换耗时步骤，重点检查共享分析对象以及未强制重建时的缓存参数传递。
        with tempfile.TemporaryDirectory() as tmp:
            song = self.make_song(Path(tmp))
            with mock.patch.object(desktop_backend, "init_meter"), \
                 mock.patch.object(desktop_backend, "visualize_song", return_value={}), \
                 mock.patch.object(desktop_backend, "find_preview_video", return_value="preview.mp4"), \
                 mock.patch.object(desktop_backend, "align_song", return_value=0.25) as align_song, \
                 mock.patch.object(desktop_backend, "generate_html", return_value=Path("analysis.html")) as generate_html, \
                 mock.patch.object(desktop_backend, "export_player", return_value=Path("manifest.json")) as export:
                result = desktop_backend.analyze(song, 5, force=False, timeout=900)

            self.assertEqual(result, Path("manifest.json"))
            align_song.assert_called_once()
            self.assertEqual(align_song.call_args.args, (str(song), song.name, 5))
            self.assertFalse(align_song.call_args.kwargs["force"])
            analysis = align_song.call_args.kwargs["analysis"]
            self.assertIs(
                generate_html.call_args.kwargs["analysis"],
                analysis,
            )
            self.assertIs(
                export.call_args.kwargs["analysis"],
                analysis,
            )


if __name__ == "__main__":
    unittest.main()
