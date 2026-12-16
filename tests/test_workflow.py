"""跨模块回归测试：从歌曲发现到图形、媒体、HTML 与命令行流水线。

使用最小谱面、临时目录和进程替身验证模块间约定；直接检查图元与生成文件，
覆盖时间轴、显示优先级、内容缓存失效及失败步骤对后续产物的影响。
"""

import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import mra.align_audio as align_audio
import mra.make_html as make_html
import numpy as np
from PIL import Image
import mra.render_preview as render_preview
import mra.render_strip_video as render_strip_video
import mra.run_all as run_all
import mra.visualize as visualize
from mra.config import DEFAULT_CONFIG
from mra.difficulty import (analysis_html_path, difficulty_file_stem, difficulty_name,
                            find_preview_video, meter_file_path, offset_file_path,
                            preview_video_path,
                            preview_video_candidates, rhythm_png_path, rhythm_svg_path,
                            strip_svg_path, sweep_maidata_path)
from mra.meter import MeterMap
from mra.simai_parser import Chart, Note, NoteType, parse_inote
from mra.song_library import SongFolder, discover_song_folders, safe_folder_name


MAIDATA_WITH_REMASTER = """&title=Test
&artist=Tester
&wholebpm=120
&first=0
&lv_6=13
&inote_6=(120){4}1,2,E
"""

MAIDATA_WITH_TOUCH = """&title=DX Song
&artist=Tester
&wholebpm=120
&first=0
&lv_5=13
&inote_5=(120){4}A1,2,E
"""


class DifficultyTests(unittest.TestCase):
    """保证 Re:MASTER 显示名称、Windows 安全文件名和历史文件查找各自一致。"""

    def test_remaster_keeps_display_label(self):
        """难度 6 的显示名称保持 Re:MASTER。"""
        self.assertEqual(difficulty_name(6), "Re:MASTER")

    def test_remaster_uses_safe_file_stem(self):
        """难度 6 的文件主干不含冒号（ReMASTER），保证 Windows 文件名兼容。"""
        self.assertEqual(difficulty_file_stem(6), "ReMASTER")
        self.assertNotIn(":", difficulty_file_stem(6))

    def test_remaster_preview_candidates_include_safe_name(self):
        """难度 6 的预览候选首位为标准 outputs/ReMASTER/video 路径，且包含安全文件名候选。"""
        candidates = preview_video_candidates(6)
        self.assertEqual(candidates[0], "outputs/ReMASTER/video/preview.mp4")
        self.assertIn("ReMASTER_preview.mp4", candidates)

    def test_remaster_preview_finder_accepts_punctuation_and_case(self):
        """查找难度 6 预览时忽略文件名中的标点与大小写差异，仍能命中实际文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            actual = Path(tmp) / "re.master_PREVIEW.MP4"
            actual.touch()
            self.assertEqual(find_preview_video(tmp, 6), actual.name)


class WorkflowTests(unittest.TestCase):
    """验证真实业务模块协作，外部录制/编码调用在对应测试中用替身隔离。"""

    # 歌曲发现：首次迁移可按旧目录名选择，后续扫描按新曲名稳定找到同一目录。
    def test_song_folders_move_into_library_and_use_maidata_title(self):
        """首次按旧目录 id 迁移，谱面搬入 songs/maidata标题 目录；再按新曲名扫描可稳定找到同一目录。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "11820"
            legacy.mkdir()
            (legacy / "maidata.txt").write_text(
                MAIDATA_WITH_REMASTER.replace("&title=Test", "&title=Xaleid◆scopiX"),
                encoding="utf-8",
            )

            first = discover_song_folders(root, "11820", project_root=root)
            expected = root / "songs" / "Xaleid◆scopiX"
            self.assertEqual([song.path for song in first], [expected])
            self.assertTrue((expected / "maidata.txt").exists())
            self.assertFalse(legacy.exists())

            second = discover_song_folders(root, "Xaleid◆scopiX", project_root=root)
            self.assertEqual([song.path for song in second], [expected])

    def test_song_folder_name_replaces_windows_invalid_characters(self):
        """目录名中的 Windows 非法字符（: / ?）被替换成全角等价字符。"""
        self.assertEqual(safe_folder_name('A:B/C?'), 'A：B／C？')

    def test_song_folder_name_appends_dx_suffix_when_touch_exists(self):
        """谱面含触摸音符时，迁移目录名自动追加 [DX] 后缀。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "12345"
            legacy.mkdir()
            (legacy / "maidata.txt").write_text(MAIDATA_WITH_TOUCH, encoding="utf-8")

            songs = discover_song_folders(root, "12345", project_root=root)
            expected = root / "songs" / "DX Song [DX]"
            self.assertEqual([song.path for song in songs], [expected])
            self.assertTrue((expected / "maidata.txt").exists())

    def test_song_selector_prefers_directory_name_before_shared_title(self):
        """多个歌曲共享同一标题时按目录名精确匹配，两种查询都各选对目标目录。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "songs"
            original = library / "PANDORA PARADOXXX"
            variant = library / "PANDORA PARADOXXX [PANDORA PARADOXXX（改bpm版）]"
            original.mkdir(parents=True)
            variant.mkdir()
            data = MAIDATA_WITH_REMASTER.replace("&title=Test", "&title=PANDORA PARADOXXX")
            (original / "maidata.txt").write_text(data, encoding="utf-8")
            (variant / "maidata.txt").write_text(data, encoding="utf-8")

            songs = discover_song_folders(root, "PANDORA PARADOXXX", project_root=root)
            self.assertEqual([song.path for song in songs], [original])

            variant_songs = discover_song_folders(
                root, "PANDORA PARADOXXX [PANDORA PARADOXXX（改bpm版）]",
                project_root=root,
            )
            self.assertEqual([song.path for song in variant_songs], [variant])

    def test_preview_recording_defaults_match_requested_view_settings(self):
        """录制请求负载携带 noteSpeed/touchSpeed 7.5 与背景覆盖 0.5 的默认设置。"""
        # 录制设置同时影响工具请求和用户看到的预览，集中锁定这些默认约定。
        response = mock.MagicMock()
        response.status = 200
        response.__enter__.return_value = response
        with mock.patch.object(render_preview.urllib.request, "urlopen", return_value=response) as urlopen:
            render_preview.post_record(Path("C:/song/majdata.json"))

        payload = __import__('json').loads(urlopen.call_args.args[0].data)
        self.assertEqual(payload['noteSpeed'], 7.5)
        self.assertEqual(payload['touchSpeed'], 7.5)
        self.assertEqual(payload['backgroundCover'], 0.5)

    def test_recording_disables_pv_playback_by_default(self):
        """录制默认关闭 PV 播放开关。"""
        self.assertFalse(render_preview.ENABLE_PV_PLAYBACK)

    def test_audio_alignment_uses_higher_sample_rate(self):
        """音频对齐以 22050 Hz 采样，保证对齐精度。"""
        self.assertEqual(align_audio.ALIGN_SAMPLE_RATE, 22050)

    def test_default_majdata_home_prefers_sibling_required_programs(self):
        """无显式配置时优先选择随程序同级的 required-programs 内 MajdataView，而非应用内 .tools。"""
        with tempfile.TemporaryDirectory() as tmp:
            app_root = Path(tmp) / "app"
            sibling_tools = Path(tmp) / "required-programs" / ".tools" / "majdataviewx" / render_preview.MAJDATA_VERSION
            local_tools = app_root / ".tools" / "majdataviewx" / render_preview.MAJDATA_VERSION
            sibling_tools.mkdir(parents=True)
            local_tools.mkdir(parents=True)
            (sibling_tools / "MajdataView.exe").write_bytes(b"x")
            (local_tools / "MajdataView.exe").write_bytes(b"x")

            with mock.patch.object(render_preview, "ROOT", app_root), \
                 mock.patch.object(render_preview, "LOCAL_TOOLS_ROOT", app_root / ".tools"), \
                 mock.patch.object(render_preview, "SIBLING_TOOLS_ROOT", Path(tmp) / "required-programs" / ".tools"):
                self.assertEqual(render_preview.default_majdata_home(), sibling_tools)

    def test_preview_recording_uses_configured_fps_for_input_and_output(self):
        """预览默认 2560×1440、60 fps，也支持用户选择 120 fps。"""
        defaults = DEFAULT_CONFIG["recording"]
        self.assertEqual(defaults["fps"], 60)
        for fps in (60, 120):
            with self.subTest(fps=fps), mock.patch.multiple(
                render_preview, RECORD_WIDTH=defaults["width"], RECORD_HEIGHT=defaults["height"], RECORD_FPS=fps
            ):
                self.assertEqual(render_preview.render_window_size(), (2560, 1440))
                arguments = render_preview.recorder_ffmpeg_arguments()
                self.assertIn('-s "{0}x{1}"', arguments)
                self.assertEqual(arguments.count(f'-r {fps} '), 2)
                self.assertIn('-preset ultrafast', arguments)
                self.assertIn('-fps_mode cfr', arguments)

    def test_recording_skips_pv_preparation_when_disabled(self):
        """关闭 PV 播放后不执行任何子进程，也不在工作目录生成 pv.mp4。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            song = root / "song"
            work = root / "work"
            song.mkdir()
            work.mkdir()
            (song / "pv.mp4").write_bytes(b"source")

            with mock.patch.object(render_preview.subprocess, "run") as run:
                output = render_preview.prepare_recording_assets("ffmpeg", song, work)

            self.assertIsNone(output)
            run.assert_not_called()
            self.assertFalse((work / "pv.mp4").exists())

    def test_recording_pv_is_normalized_without_overwriting_source(self):
        """PV 工作副本使用预览帧率，源文件保持原字节。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            song = root / "song"
            work = root / "work"
            song.mkdir()
            work.mkdir()
            source = song / "pv.mp4"
            source.write_bytes(b"source")

            commands = []

            def run_with_fallback(factory, **kwargs):
                commands.append(factory("libx264"))
                return mock.Mock(returncode=0), "libx264"

            for fps in (60, 120):
                with self.subTest(fps=fps), mock.patch.multiple(
                    render_preview, ENABLE_PV_PLAYBACK=True, RECORD_FPS=fps
                ), mock.patch.object(render_preview, "run_with_fallback", side_effect=run_with_fallback) as run:
                    output = render_preview.prepare_recording_assets("ffmpeg", song, work)
                    self.assertEqual(output, work / "pv.mp4")
                    self.assertEqual(source.read_bytes(), b"source")
                    command = commands[-1]
                    self.assertIn("baseline", command)
                    self.assertIn(f"setpts=PTS-STARTPTS,fps={fps}", command)
                    self.assertEqual(run.call_args.kwargs["cwd"], work)

    def test_recording_does_not_control_an_existing_majdataviewx(self):
        """已有实时预览占用端口时仍可读取缓存，强制录制则在启动前退出。"""
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "Majdata"
            song = Path(tmp) / "song"
            home.mkdir()
            # 旧目录原地升级时可能同时包含两版编辑器。
            (home / "MajdataEdit.dll").touch()
            (home / "MajdataEdit-Neo.dll").touch()
            output = preview_video_path(song, 5)
            output.parent.mkdir(parents=True)
            output.write_bytes(b"cached")
            with mock.patch.object(render_preview, "find_executable", return_value="ffmpeg"), \
                 mock.patch.object(render_preview, "configure_recorder"), \
                 mock.patch.object(render_preview, "prepare_recording_assets", return_value=None), \
                 mock.patch.object(render_preview, "majdatax_ws_ready", return_value=True) as ready, \
                 mock.patch.object(render_preview.subprocess, "Popen") as launch, \
                 mock.patch.object(render_preview, "post_record_majdatax") as record:
                self.assertEqual(render_preview.record_preview(home, song, 5), output)
                ready.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, "8083.*关闭其他窗口的实时预览.*重试"):
                    render_preview.record_preview(home, song, 5, force=True)
                launch.assert_not_called()
                record.assert_not_called()
            self.assertEqual(output.read_bytes(), b"cached")

    def test_recording_closes_majdata_explorer_window_after_success(self):
        """新版启动前端口空闲，启动后通过 WebSocket 录制并关闭输出目录。"""
        self._check_successful_recording(legacy=False)

    def test_legacy_recording_uses_only_http(self):
        """旧版只等待 HTTP，即使有其他实时预览也不使用它的控制端口。"""
        self._check_successful_recording(legacy=True)

    def _check_successful_recording(self, legacy: bool):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "Majdata"
            song = root / "song"
            home.mkdir()
            song.mkdir()
            viewer = home / "MajdataView.exe"
            viewer.write_bytes(b"")
            if legacy:
                (home / "MajdataEdit.dll").touch()
            output = preview_video_path(song, 5)

            process = mock.Mock()
            process.pid = 1234
            process.poll.return_value = None

            ready = mock.Mock(side_effect=[True] if legacy else [False, True])
            with (
                mock.patch.multiple(
                    render_preview,
                    find_executable=mock.Mock(side_effect=["ffprobe", "ffmpeg"]),
                    configure_recorder=mock.DEFAULT,
                    convert_maidata=mock.Mock(return_value=song / "majdata.json"),
                    prepare_audio=mock.DEFAULT,
                    prepare_recording_assets=mock.Mock(return_value=None),
                    render_window_size=mock.Mock(return_value=(2560, 1440)),
                    move_windows_offscreen=mock.DEFAULT,
                    http_ready=mock.Mock(side_effect=[False, True] if legacy else [False]),
                    majdatax_ws_ready=ready,
                    post_record=mock.DEFAULT,
                    post_record_majdatax=mock.DEFAULT,
                    video_is_complete=mock.Mock(return_value=True),
                    video_has_picture=mock.Mock(return_value=True),
                    crop_recorded_preview=lambda _ffmpeg, src, dst: dst.write_bytes(src.read_bytes()),
                    close_explorer_window_for_path=mock.DEFAULT,
                    stop_process_tree=mock.DEFAULT,
                ) as calls,
                mock.patch.object(render_preview.subprocess, "Popen", return_value=process),
                mock.patch.object(render_preview.time, "sleep"),
                mock.patch.object(render_preview.tempfile, "TemporaryDirectory") as tempdir,
            ):
                work = root / "work"
                work.mkdir()
                raw = work / "out.mp4"
                raw.write_bytes(b"video")
                tempdir.return_value.__enter__.return_value = str(work)
                tempdir.return_value.__exit__.return_value = False
                result = render_preview.record_preview(home, song, 5, force=True, timeout=1)

            if legacy:
                calls["configure_recorder"].assert_called_once_with(home)
                ready.assert_not_called()
                calls["post_record"].assert_called_once()
                calls["post_record_majdatax"].assert_not_called()
            else:
                calls["configure_recorder"].assert_not_called()
                self.assertEqual(ready.call_count, 2)
                calls["post_record"].assert_not_called()
                calls["post_record_majdatax"].assert_called_once()
            self.assertEqual(result, output)
            self.assertEqual(output.read_bytes(), b"video")
            tempdir.assert_called_once_with(prefix="mra-majdata-record-")
            calls["close_explorer_window_for_path"].assert_called_once_with(work)
            self.assertTrue(output.exists())

    def test_final_preview_reencodes_audio_for_browser_compatibility(self):
        """最终裁剪预览时音频不使用 copy，而重编码为 aac 固定码率以兼容浏览器。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "raw.mp4"
            output = root / "preview.mp4"
            source.write_bytes(b"raw")
            commands = []

            def run_with_fallback(factory, **_kwargs):
                command = factory("h264_nvenc")
                commands.append(command)
                Path(command[-1]).write_bytes(b"preview")
                return mock.Mock(returncode=0), "h264_nvenc"

            with mock.patch.object(
                render_preview,
                "run_with_fallback",
                side_effect=run_with_fallback,
            ):
                render_preview.crop_recorded_preview("ffmpeg", source, output)

            command = commands[0]
            self.assertNotIn("copy", command[command.index("-c:a"):])
            self.assertEqual(command[command.index("-c:a") + 1], "aac")
            self.assertEqual(
                command[command.index("-b:a") + 1],
                render_preview.PREVIEW_AUDIO_BITRATE,
            )

    def test_key_sounds_are_enabled_and_follow_majdata_note_types(self):
        """按键音事件按 Majdata 音符类型展开：普通判定/回答、触摸烟花与 Break 滑条起头各得所需音效集合。"""
        self.assertTrue(render_preview.ENABLE_KEY_SOUNDS)
        chart = {
            "timingList": [{
                "time": 1.0,
                "noteList": [
                    {"noteType": 0, "isBreak": False, "isEx": False},
                    {"noteType": 3, "isHanabi": True},
                    {"noteType": 1, "slideStartTime": 1.5,
                     "slideTime": 0.5, "isSlideBreak": True,
                     "isSlideNoHead": False, "isBreak": False, "isEx": False},
                ],
            }],
        }
        events, touch_holds = render_preview.build_key_sound_events(chart)
        self.assertEqual(touch_holds, [])
        self.assertTrue({"answer", "judge", "touch", "hanabi"} <= events[1.0])
        self.assertIn("break_slide_start", events[1.5])
        self.assertEqual(events[2.0], {"break_slide", "judge_break_slide"})

    def test_simultaneous_touch_notes_share_one_touch_sound(self):
        """同一时刻的多触摸（含重复时间组）只合成一次 touch 音效。"""
        chart = {
            "timingList": [
                {
                    "time": 1.0,
                    "noteList": [
                        {"noteType": 3, "isHanabi": False},
                        {"noteType": 3, "isHanabi": True},
                        {"noteType": 4, "holdTime": 0.0, "isHanabi": False},
                    ],
                },
                {
                    # 重复时间组也应合并为一次音效，避免同一时刻叠加重复触摸声。
                    "time": 1.0,
                    "noteList": [{"noteType": 3, "isHanabi": False}],
                },
            ],
        }

        events, touch_holds = render_preview.build_key_sound_events(chart)

        self.assertEqual(touch_holds, [])
        self.assertEqual(events[1.0], {"answer", "hanabi", "touch"})

    def test_key_sound_mixer_adds_lead_in_and_note_audio(self):
        """混音把 track_start 前导与应答/判定音写入输出，开头与 500 采样处均应非静音。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "Majdata"
            sfx = home / "SFX"
            sfx.mkdir(parents=True)
            rate = 100
            tone = render_preview.np.full((10, 2), 10000, dtype=render_preview.np.int16)
            for name in ("track_start", "answer", "judge"):
                render_preview.wavfile.write(sfx / f"{name}.wav", rate, tone)

            output = root / "out.wav"
            silence = render_preview.np.zeros((600, 2), dtype=render_preview.np.int16)
            render_preview.wavfile.write(output, rate, silence)
            chart_json = root / "majdata.json"
            chart_json.write_text(
                '{"timingList":[{"time":0,"noteList":['
                '{"noteType":0,"isBreak":false,"isEx":false}]}]}',
                encoding="utf-8",
            )

            render_preview.mix_key_sounds(home, chart_json, output)
            _, mixed = render_preview.wavfile.read(output)
            self.assertGreater(abs(int(mixed[0, 0])), 0)
            self.assertGreater(abs(int(mixed[500, 0])), 0)

    def test_long_svgs_have_trailing_measures_but_folded_png_does_not(self):
        """长条 SVG 在曲尾多保留整段额外小节，而折叠 PNG 不含多余小节。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")

            with mock.patch.object(visualize, "render_strip_svg") as svg_render, \
                 mock.patch.object(visualize, "render_strip_png") as png_render:
                visualize.process_song(str(root), "test")

            self.assertEqual(svg_render.call_count, 2)
            svg_total_beats = {call.args[1] for call in svg_render.call_args_list}
            self.assertEqual(len(svg_total_beats), 1)
            png_total_beats = png_render.call_args.args[1]
            self.assertEqual(
                svg_total_beats.pop() - png_total_beats,
                visualize.LONG_IMAGE_EXTRA_MEASURES * visualize.BEATS_PER_MEASURE,
            )

    def test_rhythm_shape_uses_nearest_neighbor_not_displayed_next_gap(self):
        """图形形状参考前一间隔（16 分得圆点），而时值标签参考后一间隔（附点 4.）。"""
        # 图形分类可参考前一间隔，而时值文字描述后一间隔，两者用途不同。
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[
                Note(NoteType.TAP, 1, 0.0),
                Note(NoteType.TAP, 2, 0.125),
                Note(NoteType.TAP, 3, 0.875),
            ],
            bpm_timeline=[(0.0, 120.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        middle = events[1]
        self.assertEqual(middle['nv_label'], '4.')
        self.assertEqual(middle['style_label'], '16')

        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        middle_x = visualize.PAD_X + middle['beat'] * visualize.PX_PER_BEAT
        self.assertTrue(any(p[0] == 'circle' and p[1] == middle_x for p in primitives))
        self.assertFalse(any(p[0] == 'diamond' and p[1] == middle_x for p in primitives))

    def test_rhythm_shape_can_use_dotted_previous_gap(self):
        """前间隔为附点时音符形状取菱形，时值仍标注后间隔。"""
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[
                Note(NoteType.TAP, 1, 0.0),
                Note(NoteType.TAP, 2, 0.75),
                Note(NoteType.TAP, 3, 1.75),
            ],
            bpm_timeline=[(0.0, 120.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        middle = events[1]
        self.assertEqual(middle['nv_label'], '2')
        self.assertEqual(middle['style_label'], '4.')

        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        middle_x = visualize.PAD_X + middle['beat'] * visualize.PX_PER_BEAT
        self.assertTrue(any(p[0] == 'diamond' and p[1] == middle_x for p in primitives))

    def test_rhythm_infers_quintuplet_from_fine_grained_approximation_run(self):
        """19/96×3+20/96 的近似细分被推断为 20 五连音，且样式标注一致。"""
        deltas = [19 / 96, 19 / 96, 19 / 96, 20 / 96]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, idx + 1, beat * 0.5) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 120.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual([event['nv_label'] for event in events[:-1]], ['20', '20', '20', '20'])
        self.assertEqual([event['style_label'] for event in events], ['20', '20', '20', '20', '20'])

    def test_rhythm_infers_septuplet_from_fine_grained_approximation_run(self):
        """约 1/7 拍的抖动间隔序列被推断为 28 七连音。"""
        deltas = [53 / 384, 56 / 384, 54 / 384, 56 / 384, 54 / 384, 55 / 384]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, (idx % 8) + 1, beat * 0.5) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 120.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual([event['nv_label'] for event in events[:-1]], ['28', '28', '28', '28', '28', '28'])
        self.assertEqual([event['style_label'] for event in events], ['28', '28', '28', '28', '28', '28', '28'])

    def test_rhythm_does_not_merge_regular_sixteenths_into_following_quintuplet_run(self):
        """规整十六分不并入其后的五连音运行，前段保持 16 标注。"""
        beat_positions = [0.0, 0.25, 0.5, 0.75, 0.947916667, 1.145833334, 1.343750001, 1.541666668, 1.75]
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, (idx % 8) + 1, beat * 0.5) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 120.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual([event['nv_label'] for event in events[:3]], ['16', '16', '16'])
        self.assertEqual([event['nv_label'] for event in events[3:8]], ['20', '20', '20', '20', '20'])

    def test_rhythm_infers_quintuplet_from_96th_grid_5_5_4_pattern(self):
        """96 分网格 5-5-4 模式的一拍被推断为五个 20 五连音。"""
        deltas = [5 / 24, 5 / 24, 4 / 24, 5 / 24, 5 / 24]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, (idx % 8) + 1, beat * 0.4) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 150.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual([event['nv_label'] for event in events[:-1]], ['20', '20', '20', '20', '20'])

    def test_rhythm_infers_quintuplet_from_96th_grid_compensated_run(self):
        """带补偿的 96 分网格全程推断为 20 五连音，且显示与屏幕间距均匀。"""
        deltas = [5 / 24, 5 / 24, 4 / 24, 5 / 24, 4 / 24, 6 / 24, 5 / 24, 4 / 24, 5 / 24, 5 / 24]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, (idx % 8) + 1, beat * 0.4) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 150.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual([event['nv_label'] for event in events[:-1]], ['20'] * len(deltas))
        display_gaps = [
            events[index + 1]['display_beat'] - events[index]['display_beat']
            for index in range(len(deltas))
        ]
        self.assertTrue(all(abs(gap - 0.2) < 1e-9 for gap in display_gaps))

        primitives, _ = visualize.build_primitives(events, 4, 4, 150, chart)
        note_x = [
            primitive[1]
            for primitive in primitives
            if primitive[0] in ('circle', 'diamond')
        ][:len(events)]
        self.assertEqual(len(note_x), len(events))
        screen_gaps = [note_x[index + 1] - note_x[index] for index in range(len(note_x) - 1)]
        self.assertTrue(all(abs(gap - screen_gaps[0]) < 1e-9 for gap in screen_gaps))

    def test_rhythm_does_not_normalize_coarse_skipped_comma_gaps_to_quintuplets(self):
        """跳过的粗粒度逗号间隔（1.5/2 拍）不被归一化为五连音，标注与间距保持原样。"""
        deltas = [1.5, 1.5, 1.5, 2.0, 1.5, 1.5, 1.5]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.HOLD, (idx % 8) + 1, beat * 0.4) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 150.0)],
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual([event['nv_label'] for event in events[:-1]],
                         ['4.', '4.', '4.', '2', '4.', '4.', '4.'])
        display_gaps = [
            events[index + 1]['display_beat'] - events[index]['display_beat']
            for index in range(len(deltas))
        ]
        self.assertTrue(all(abs(actual - expected) < 1e-9
                            for actual, expected in zip(display_gaps, deltas)))

    def test_rhythm_does_not_normalize_clean_integer_meter_mix_to_tuplets(self):
        """规整的 16 分与三连混合不被归一化，保留各自标注与原始间距。"""
        deltas = [1 / 4, 1 / 3, 1 / 3, 1 / 3, 1 / 4]
        beat_positions = [0.0]
        for delta in deltas:
            beat_positions.append(beat_positions[-1] + delta)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.TAP, (idx % 8) + 1, beat * 0.4) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 150.0)],
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual([event['nv_label'] for event in events[:-1]],
                         ['16', '12', '12', '12', '16'])
        display_gaps = [
            events[index + 1]['display_beat'] - events[index]['display_beat']
            for index in range(len(deltas))
        ]
        self.assertTrue(all(abs(actual - expected) < 1e-9
                            for actual, expected in zip(display_gaps, deltas)))

    def test_rhythm_does_not_promote_long_hold_gaps_to_complex_non_tuplet(self):
        """长按间的长间隔以精确分数标注，不强行归并为复杂连音。"""
        beat_positions = [8 + 1 / 12, 10, 12, 14, 16, 18, 20]
        chart = Chart(
            level=12,
            designer="Tester",
            notes=[Note(NoteType.HOLD, (idx % 8) + 1, beat * 0.4) for idx, beat in enumerate(beat_positions)],
            bpm_timeline=[(0.0, 150.0)],
        )
        events = visualize.compute_rhythm_events(chart)
        self.assertEqual(events[0]['nv_label'], '48/23')
        self.assertEqual([event['nv_label'] for event in events[1:6]], ['2', '2', '2', '2', '2'])

    def test_variable_bpm_timing_segments_include_starting_beat(self):
        """build_timing_segments 每段从起始拍开始，并把时间换算到对应 BPM。"""
        chart = Chart(
            level=12,
            designer="Tester",
            bpm_timeline=[(0.0, 120.0), (1.0, 240.0), (2.0, 60.0)],
        )
        self.assertEqual(
            make_html.build_timing_segments(chart),
            [
                {'beat': 0.0, 'bpm': 120.0, 'time': 0.0},
                {'beat': 2.0, 'bpm': 240.0, 'time': 1.0},
                {'beat': 6.0, 'bpm': 60.0, 'time': 2.0},
            ],
        )

    def test_audio_alignment_keeps_first_note_arrival_synced_with_scroll_marker(self):
        """对齐偏移叠加 first_offset 使首音与滚动标记同步，并写入 offset 文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "MASTER_preview.mp4").write_bytes(b"video")
            (root / "track.mp3").write_bytes(b"track")

            song = mock.Mock()
            song.first_offset = 1.5
            song.charts = {5: mock.Mock()}
            audio = np.zeros(4000 * 12, dtype=np.float32)

            with mock.patch.object(align_audio, "parse_maidata", return_value=song), \
                 mock.patch.object(align_audio, "compute_rhythm_events", return_value=[{"time": 2.0}]), \
                 mock.patch.object(align_audio, "extract_audio_mono", side_effect=[(audio, 4000), (audio, 4000)]), \
                 mock.patch.object(align_audio, "estimate_track_offset", return_value=(5.0, 0.95)):
                offset = align_audio.align_song(str(root), "test", diff_id=5)

            self.assertAlmostEqual(offset, 6.5)
            self.assertEqual(offset_file_path(root, 5).read_text(encoding="utf-8").strip(), "6.5000")

    def test_audio_alignment_reuses_matching_fingerprint_without_processing_media(self):
        """指纹命中缓存时跳过媒体解码，直接读回旧偏移且文件不被重写。"""
        # 命中缓存应连媒体解码/分析也跳过，而不仅仅是避免再次写偏移文件。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maidata = root / "maidata.txt"
            preview = root / "MASTER_preview.mp4"
            track = root / "track.mp3"
            maidata.write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            preview.write_bytes(b"video")
            track.write_bytes(b"track")
            output = offset_file_path(root, 5)
            output.parent.mkdir(parents=True)
            original = "1.2500\n"
            output.write_text(original, encoding="utf-8")
            fingerprint, inputs = align_audio._alignment_fingerprint(
                maidata, preview, track, 5,
            )
            align_audio._write_alignment_cache(output, fingerprint, inputs)

            with mock.patch.object(align_audio, "extract_audio_mono") as extract:
                offset = align_audio.align_song(str(root), "test", diff_id=5, force=False)

            self.assertEqual(offset, 1.25)
            self.assertEqual(output.read_text(encoding="utf-8"), original)
            extract.assert_not_called()

    def test_audio_alignment_recalculates_when_media_fingerprint_changes(self):
        """媒体文件内容变化使指纹失配，重新执行解码与相关对齐计算。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maidata = root / "maidata.txt"
            preview = root / "MASTER_preview.mp4"
            track = root / "track.mp3"
            maidata.write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            preview.write_bytes(b"video")
            track.write_bytes(b"track-old")
            output = offset_file_path(root, 5)
            output.parent.mkdir(parents=True)
            output.write_text("1.2500\n", encoding="utf-8")
            fingerprint, inputs = align_audio._alignment_fingerprint(
                maidata, preview, track, 5,
            )
            align_audio._write_alignment_cache(output, fingerprint, inputs)
            track.write_bytes(b"track-new")

            song = mock.Mock(first_offset=1.5, charts={5: mock.Mock()})
            audio = np.zeros(4000 * 12, dtype=np.float32)
            with mock.patch.object(align_audio, "parse_maidata", return_value=song), \
                 mock.patch.object(align_audio, "compute_rhythm_events", return_value=[{"time": 2.0}]), \
                 mock.patch.object(align_audio, "extract_audio_mono", side_effect=[(audio, 4000), (audio, 4000)]) as extract, \
                 mock.patch.object(align_audio, "estimate_track_offset", return_value=(5.0, 0.95)):
                offset = align_audio.align_song(str(root), "test", diff_id=5)

            self.assertEqual(offset, 6.5)
            self.assertEqual(extract.call_count, 2)

    def test_forced_audio_alignment_atomically_overwrites_existing_offset(self):
        """force=True 忽略缓存重算，并原子覆盖 offset 文件、不留临时文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "MASTER_preview.mp4").write_bytes(b"video")
            (root / "track.mp3").write_bytes(b"track")
            output = offset_file_path(root, 5)
            output.parent.mkdir(parents=True)
            output.write_text("1.2500\n", encoding="utf-8")

            song = mock.Mock(first_offset=1.5, charts={5: mock.Mock()})
            audio = np.zeros(4000 * 12, dtype=np.float32)
            with mock.patch.object(align_audio, "parse_maidata", return_value=song), \
                 mock.patch.object(align_audio, "compute_rhythm_events", return_value=[{"time": 2.0}]), \
                 mock.patch.object(align_audio, "extract_audio_mono", side_effect=[(audio, 4000), (audio, 4000)]), \
                 mock.patch.object(align_audio, "estimate_track_offset", return_value=(5.0, 0.95)):
                offset = align_audio.align_song(
                    str(root), "test", diff_id=5, force=True,
                )

            self.assertEqual(offset, 6.5)
            self.assertEqual(output.read_text(encoding="utf-8"), "6.5000\n")
            self.assertEqual(list(output.parent.glob(".offset.txt.*.tmp")), [])

    def test_required_release_tools_are_resolved_without_downloading(self):
        """.tools 下已有 MajdataView/ffprobe 时直接解析返回，不触发下载。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".tools"
            viewer = root / "majdataviewx" / render_preview.MAJDATA_VERSION
            probe = root / "ffprobe" / render_preview.FFPROBE_VERSION / "ffprobe.exe"
            viewer.mkdir(parents=True)
            probe.parent.mkdir(parents=True)
            (viewer / "MajdataView.exe").write_bytes(b"viewer")
            probe.write_bytes(b"ffprobe")
            with mock.patch.object(render_preview, "LOCAL_TOOLS_ROOT", root), \
                 mock.patch.object(render_preview, "SIBLING_TOOLS_ROOT", root / "sibling"), \
                 mock.patch.object(render_preview.shutil, "which", return_value=None):
                self.assertEqual(render_preview.require_majdata_view(), viewer)
                self.assertEqual(render_preview.require_ffprobe(), str(probe))

    def test_missing_release_tools_have_actionable_error(self):
        """工具缺失且 PATH 不可用时抛错，并提示 Windows x64 完整包安装指引。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".tools"
            with mock.patch.object(render_preview, "LOCAL_TOOLS_ROOT", root), \
                 mock.patch.object(render_preview, "SIBLING_TOOLS_ROOT", root / "sibling"), \
                 mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(render_preview.shutil, "which", return_value=None):
                with self.assertRaisesRegex(FileNotFoundError, "Windows x64 完整包"):
                    render_preview.require_majdata_view()
                with self.assertRaisesRegex(FileNotFoundError, "Windows x64 完整包"):
                    render_preview.require_ffprobe()

    def test_variable_bpm_marker_is_rendered(self):
        """变 BPM 位置渲染 BPM 240 文本标注。"""
        chart = Chart(
            level=12,
            designer="Tester",
            bpm_timeline=[(0.0, 120.0), (1.0, 240.0)],
        )
        primitives, _ = visualize.build_primitives([], 8, 8, 120, chart)
        labels = [primitive[3] for primitive in primitives if primitive[0] == 'text']
        self.assertIn('BPM 240', labels)

    def test_repeated_same_bpm_marker_is_not_rendered(self):
        """连续相同 BPM 段不重复标注，只在真实变化处输出 240 与 120。"""
        chart = Chart(
            level=12,
            designer="Tester",
            bpm_timeline=[
                (0.0, 120.0),
                (1.0, 120.0),
                (2.0, 240.0),
                (3.0, 240.0),
                (4.0, 120.0),
            ],
        )
        primitives, _ = visualize.build_primitives([], 16, 16, 120, chart)
        labels = [
            primitive[3]
            for primitive in primitives
            if primitive[0] == 'text' and str(primitive[3]).startswith('BPM ')
        ]
        self.assertEqual(['BPM 240', 'BPM 120'], labels)

    def test_bpm_and_meter_changes_at_same_beat_keep_horizontal_gap(self):
        """同拍处的拍号与 BPM 标注保持设定的横向间隙，不互相重叠。"""
        chart = Chart(
            level=12,
            designer="Tester",
            bpm_timeline=[(0.0, 120.0), (2.0, 180.0)],
        )
        meter_map = MeterMap.from_dict({
            "sections": [
                {"start_beat": 0, "signature": "4/4"},
                {"start_beat": 4, "signature": "3/4"},
            ],
        }, total_beats=8)

        primitives, _ = visualize.build_primitives(
            [], 8, 8, 120, chart, meter_map,
        )
        labels = {
            primitive[3]: primitive
            for primitive in primitives
            if primitive[0] == 'text'
        }

        meter_label = labels['3/4']
        bpm_label = labels['BPM 180']
        self.assertLessEqual(
            abs(bpm_label[2] - meter_label[2]),
            1,
        )
        self.assertGreaterEqual(
            bpm_label[1],
            meter_label[1]
            + visualize._change_label_width('3/4')
            + visualize.CHANGE_LABEL_GAP,
        )

    def test_measure_boundary_keeps_sixteenth_subdivision_dots(self):
        """小节边界内保留十六分细分点。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        primitives, _ = visualize.build_primitives([], 8, 8, 120, chart)
        expected_x = visualize.PAD_X + 4.25 * visualize.PX_PER_BEAT
        self.assertTrue(any(p[0] == 'dot' and p[1] == expected_x for p in primitives))

    def test_left_padding_renders_empty_beat_grid(self):
        """左侧留白区也渲染空拍网格（竖线与细分点）。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        primitives, _ = visualize.build_primitives([], 8, 8, 120, chart)
        self.assertTrue(any(
            p[0] == 'line' and 0 <= p[1] < visualize.PAD_X and p[1] == p[3]
            for p in primitives
        ))
        self.assertTrue(any(
            p[0] == 'dot' and 0 <= p[1] < visualize.PAD_X
            for p in primitives
        ))

    def test_primitive_spatial_index_matches_full_scan_and_preserves_order(self):
        """空间索引查询结果与全量扫描一致，且保持图元绘制顺序。"""
        # 空间索引优化必须得到与全量扫描相同的图元集合和绘制先后顺序。
        primitives = [
            ('rect', 0, 0, 50, 20, '#000', 1),
            ('dot', 90, 10, 5, '#fff'),
            ('line', 140, 0, 220, 0, '#fff', 2),
            ('text', 260, 10, 'label', '#111', 12, 'bold', 'normal', 'middle'),
            ('unknown',),
        ]
        index = visualize._PrimitiveSpatialIndex(primitives, 100)

        for x0, x1, padding in [(0, 80, 0), (80, 160, 20), (210, 280, 10)]:
            candidates = index.query(x0, x1, padding=padding)
            filtered = [
                primitive
                for primitive in candidates
                if (
                    visualize._prim_x_bounds(primitive) is None
                    or (
                        visualize._prim_x_bounds(primitive)[1] >= x0 - padding
                        and visualize._prim_x_bounds(primitive)[0] <= x1 + padding
                    )
                )
            ]
            expected = [
                primitive
                for primitive in primitives
                if (
                    visualize._prim_x_bounds(primitive) is None
                    or (
                        visualize._prim_x_bounds(primitive)[1] >= x0 - padding
                        and visualize._prim_x_bounds(primitive)[0] <= x1 + padding
                    )
                )
            ]
            self.assertEqual(filtered, expected)

    def test_segment_svg_uses_two_sided_bleed_without_logical_gap(self):
        """相邻 SVG 分段带双侧 bleed，重叠恰为 2 倍 bleed 且标有分段标记。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
            base = root / "strip"
            visualize.render_strip_svg_segments(
                [], 300, 120, chart, str(base), primitives=[],
            )
            first = ET.fromstring((root / "strip_seg_000.svg").read_text(encoding="utf-8"))
            second_text = (root / "strip_seg_001.svg").read_text(encoding="utf-8")
            second = ET.fromstring(second_text)
            first_x, _first_y, first_width, _first_height = map(
                float, first.attrib["viewBox"].split(),
            )
            second_x, _second_y, _second_width, _second_height = map(
                float, second.attrib["viewBox"].split(),
            )

            self.assertAlmostEqual(
                first_x + first_width - second_x,
                visualize.STRIP_SEGMENT_BLEED_PX * 2,
            )
            self.assertIn(visualize.STRIP_SEGMENT_MARKER, second_text)

    def test_analysis_context_reuses_long_layout_for_all_consumers(self):
        """同一上下文对相同参数多次调用复用同一个图元对象，只构建一次。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            context = visualize.prepare_analysis_context(root, 6)
            meter_map = MeterMap()
            with mock.patch.object(
                visualize, "build_primitives", wraps=visualize.build_primitives,
            ) as build:
                first = context.primitives(64, 64, meter_map)
                second = context.primitives(64, 64, meter_map)

            self.assertIs(first, second)
            build.assert_called_once()

    def test_visualize_writes_safe_remaster_paths(self):
        """process_song 将 Re:MASTER 产物写到无冒号的安全路径，并渲染分段 SVG。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")

            def touch_output(*args, **kwargs):
                Path(args[4]).touch()

            with mock.patch.object(visualize, "render_strip_svg", side_effect=touch_output), \
                 mock.patch.object(visualize, "render_strip_png", side_effect=touch_output), \
                 mock.patch.object(visualize, "render_strip_svg_segments") as segment_render:
                visualize.process_song(str(root), "test")

            self.assertTrue(rhythm_svg_path(root, 6).exists())
            self.assertTrue(strip_svg_path(root, 6).exists())
            self.assertTrue(rhythm_png_path(root, 6).exists())
            segment_render.assert_called_once()
            self.assertFalse((root / "Re").exists())

    def test_visualize_records_existing_outputs_then_skips_unchanged_content(self):
        """首次运行记录已有产物并生成缺失部分；内容未变时第二次运行全部跳过渲染。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            for suffix in ("_rhythm.svg", "_strip.svg", "_rhythm.png"):
                (root / f"ReMASTER{suffix}").touch()
            segment_dir = root / "outputs" / "ReMASTER" / "strip" / "segments"
            segment_dir.mkdir(parents=True, exist_ok=True)
            for index in range(
                (56 + visualize.SEGMENT_BEATS - 1)
                // visualize.SEGMENT_BEATS
            ):
                (segment_dir / f"strip_seg_{index:03d}.svg").touch()

            with mock.patch.object(visualize, "render_strip_svg") as svg_render, \
                 mock.patch.object(visualize, "render_strip_png") as png_render, \
                 mock.patch.object(visualize, "render_strip_svg_segments") as segment_render:
                visualize.process_song(str(root), "test", force=False)

                self.assertEqual(svg_render.call_count, 2)
                png_render.assert_called_once()
                segment_render.assert_called_once()
                svg_render.reset_mock()
                png_render.reset_mock()
                segment_render.reset_mock()

                visualize.process_song(str(root), "test", force=False)

                svg_render.assert_not_called()
                png_render.assert_not_called()
                segment_render.assert_not_called()
            self.assertTrue(rhythm_svg_path(root, 6).exists())
            self.assertTrue(strip_svg_path(root, 6).exists())
            self.assertTrue(rhythm_png_path(root, 6).exists())
            self.assertTrue((root / "outputs" / "ReMASTER" / "strip" / "segments" / "strip_seg_000.svg").exists())

    def test_visualize_rebuilds_when_maidata_content_changes_even_with_older_mtime(self):
        """maidata 内容变化（即使时间戳被改旧）也必须重建，缓存依据内容而非时间。"""
        # 模拟替换文件时保留旧时间戳，验证缓存依据实际内容而非时间新旧。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maidata = root / "maidata.txt"
            maidata.write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")

            def touch_svg(*args, **_kwargs):
                Path(args[4]).touch()

            def touch_png(*args, **_kwargs):
                Path(args[4]).touch()

            with mock.patch.object(visualize, "render_strip_svg", side_effect=touch_svg), \
                 mock.patch.object(visualize, "render_strip_png", side_effect=touch_png), \
                 mock.patch.object(visualize, "render_strip_svg_segments", wraps=visualize.render_strip_svg_segments):
                visualize.process_song(str(root), "test", force=False)

            maidata.write_text(
                MAIDATA_WITH_REMASTER.replace("1,2,E", "1,2,3,E"),
                encoding="utf-8",
            )
            os.utime(maidata, ns=(1_000_000_000, 1_000_000_000))

            with mock.patch.object(visualize, "render_strip_svg", side_effect=touch_svg) as svg_render, \
                 mock.patch.object(visualize, "render_strip_png", side_effect=touch_png) as png_render, \
                 mock.patch.object(visualize, "render_strip_svg_segments", wraps=visualize.render_strip_svg_segments) as segment_render:
                visualize.process_song(str(root), "test", force=False)

            self.assertEqual(svg_render.call_count, 2)
            png_render.assert_called_once()
            segment_render.assert_called_once()

    def test_visualize_rebuilds_existing_outputs_when_meter_is_newer(self):
        """人工拍号文件比既有产物新时，触发全部渲染重建。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(
                MAIDATA_WITH_REMASTER, encoding="utf-8",
            )
            meter = meter_file_path(root, 6)
            meter.parent.mkdir(parents=True)
            meter.write_text(json.dumps({
                "default": "3/4",
                "sections": [{"start_beat": 0, "signature": "3/4"}],
            }), encoding="utf-8")

            outputs = [
                rhythm_svg_path(root, 6),
                strip_svg_path(root, 6),
                rhythm_png_path(root, 6),
            ]
            for output in outputs:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text("old", encoding="utf-8")
            segment_dir = root / "outputs" / "ReMASTER" / "strip" / "segments"
            segment_dir.mkdir(parents=True)
            for index in range(20):
                output = segment_dir / f"strip_seg_{index:03d}.svg"
                output.write_text("old", encoding="utf-8")
                outputs.append(output)
            for output in outputs:
                os.utime(output, ns=(1_000_000_000, 1_000_000_000))
            os.utime(meter, ns=(2_000_000_000, 2_000_000_000))

            with mock.patch.object(visualize, "render_strip_svg") as svg_render, \
                 mock.patch.object(visualize, "render_strip_png") as png_render, \
                 mock.patch.object(
                     visualize, "render_strip_svg_segments",
                 ) as segment_render:
                visualize.process_song(str(root), "test", force=False)

            self.assertEqual(svg_render.call_count, 2)
            png_render.assert_called_once()
            segment_render.assert_called_once()

    def test_html_uses_safe_remaster_paths(self):
        """生成的 HTML 使用安全的 ReMASTER 引用与完整分段 SVG 播放器/控件，且无旧实现残留（strip-video、offset 等）。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="66"></svg>', encoding="utf-8"
            )
            strip_video = render_strip_video.strip_video_path(root, 6)
            strip_video.parent.mkdir(parents=True, exist_ok=True)
            strip_video.write_bytes(b"video")
            output = make_html.generate_html(str(root), "test", diff_id=6)
            self.assertEqual(Path(output), analysis_html_path(root, 6))
            html = Path(output).read_text(encoding="utf-8")
            self.assertIn('data="../../../ReMASTER_strip.svg"', html)
            self.assertNotIn('<video class="strip-video"', html)
            self.assertIn('class="play-marker"', html)
            self.assertNotIn('.play-marker::before', html)
            self.assertNotIn('class="right-pentagon"', html)
            self.assertIn('id="btnPlay" title="播放" aria-label="播放" disabled', html)
            self.assertIn('id="seekSlider" min="0" max="1" step="0.001" value="0" disabled', html)
            self.assertIn('id="speedSlider" min="0.25" max="2.00" step="0.01" value="1.00" disabled', html)
            self.assertIn('id="speedInput" min="0.25" max="2.00" step="0.01" value="1.00"', html)
            self.assertIn('id="seekTip">0:00<', html)
            self.assertIn('id="timeVal">0:00 / 0:00<', html)
            self.assertIn('function videoTimeToState(videoT)', html)
            self.assertIn('function updateSeekProgress(progress)', html)
            self.assertIn('function updateSpeedUi(value)', html)
            self.assertIn('function updateSeekTip(progress)', html)
            self.assertIn('function syncSeekUi(current, force = false)', html)
            self.assertIn('bpmNumber.textContent = formatBpm(state.bpm)', html)
            self.assertIn('--seek-progress: 0%;', html)
            self.assertIn('background: linear-gradient(to right, #4fc3f7 0%, #4fc3f7 var(--seek-progress), rgba(108, 112, 132, 0.32) var(--seek-progress), rgba(108, 112, 132, 0.32) 100%);', html)
            self.assertIn('class="control-buttons"', html)
            self.assertIn('class="seek-wrap"', html)
            self.assertIn('class="speed-wrap"', html)
            self.assertNotIn('class="offset-wrap"', html)
            self.assertNotIn('id="offsetSlider"', html)
            self.assertNotIn('id="offsetVal"', html)
            self.assertIn('class="delay-wrap"', html)
            self.assertIn('id="delaySlider" min="-1000" max="1000" step="1" value="0" disabled', html)
            self.assertIn('id="delayInput" min="-1000" max="1000" step="1" value="0"', html)
            self.assertIn('微调延迟', html)
            self.assertIn('class="virtual-strip"', html)
            self.assertIn('class="scrolling-stage"', html)
            self.assertIn('will-change: transform;', html)
            self.assertNotIn('content-visibility: auto;', html)
            self.assertIn('.seek-wrap:hover input[type=range],', html)
            self.assertIn('.speed-wrap:hover input[type=range] {', html)
            self.assertIn(".seek-wrap.seeking input[type=range] {", html)
            self.assertIn("seekSlider.addEventListener('input'", html)
            self.assertIn("speedSlider.addEventListener('input'", html)
            self.assertIn('function setPlaybackRate(value)', html)
            self.assertIn('pv.playbackRate = rate;', html)
            self.assertIn('pvSvg.playbackRate = rate;', html)
            self.assertIn("speedInput.addEventListener('input'", html)
            self.assertIn("seekSlider.addEventListener('pointermove'", html)
            self.assertIn("pv.addEventListener('timeupdate', () => {", html)
            self.assertIn('function stripTimeForVideo(videoT)', html)
            self.assertIn('videoT - VIDEO_OFFSET - delayMs / 1000', html)
            self.assertIn('function frameSvg(timestamp)', html)
            self.assertIn('rafSvg = requestAnimationFrame(frameSvg);', html)
            self.assertIn('function prepareSegmentsSvg()', html)
            self.assertIn("image.decoding = 'async';", html)
            self.assertIn('function updateSegmentWindowSvg(videoTime)', html)
            self.assertIn('URL.revokeObjectURL(record.objectUrl)', html)
            self.assertNotIn('virtualStripSvg.replaceChildren(fragment);', html)
            self.assertIn("document.body.dataset.rendererMode = 'segmented-svg';", html)
            self.assertIn('class="virtual-strip"', html)
            self.assertNotIn('id="rhythmWebgl"', html)
            self.assertIn('function findTimingSegment(chartT)', html)
            self.assertIn('let timingIndex = 0;', html)
            self.assertIn('while (lo <= hi)', html)
            self.assertIn('const START_DISPLAY_BEAT = 0;', html)
            self.assertIn('return { beat: START_DISPLAY_BEAT, bpm: timings[0].bpm };', html)
            self.assertIn('window.__RHYTHM_ANALYSIS__', html)
            self.assertIn(
                '<video id="pv" preload="metadata" playsinline></video>',
                html,
            )
            self.assertIn('id="videoPreloadStatus"', html)
            self.assertIn('id="videoPreloadProgress"', html)
            self.assertIn('id="localFileWarning" hidden', html)
            self.assertIn("window.location.protocol === 'file:'", html)
            self.assertIn('打开分析页面.cmd', html)
            self.assertIn('"src": "../video/preview.mp4"', html)
            self.assertIn('--rhythm-height: 108px;', html)
            self.assertIn('--marker-size: 52px;', html)
            self.assertIn('--marker-top: 15.4px;', html)
            self.assertIn('const VIDEO_OFFSET_SVG = 0.0;', html)
            self.assertIn(
                'const chartTime = videoTime - VIDEO_OFFSET_SVG - delaySvgMs / 1000;',
                html,
            )
            self.assertNotIn('fetch(OFFSET_FILE', html)
            self.assertLess(html.index('class="controls"'), html.index('class="rhythm-container"'))
            self.assertIn('--info-width: clamp(430px, 34vw, 820px);', html)
            self.assertIn('grid-template-columns: minmax(0, 1fr) var(--info-width);', html)
            self.assertIn('width: 100vw; height: calc(100vh - var(--rhythm-height));', html)
            self.assertIn('--info-inset: clamp(24px, 4vw, 56px);', html)
            self.assertIn('margin-top: clamp(14px, 1.4vw, 24px);', html)
            self.assertIn('--preview-inset: clamp(4px, 0.5vw, 8px);', html)
            self.assertIn('right: clamp(0px, (var(--left-gap) - var(--right-gap)) / 2, 3vw);', html)
            self.assertNotIn('translateX(-8vw)', html)
            self.assertIn('class="video-pane"', html)
            self.assertIn('class="video-crop"', html)
            self.assertIn('class="info-pane"', html)
            self.assertNotIn('<video class="strip-video"', html)
            self.assertIn('id="virtualStrip"', html)
            self.assertIn('id="svgScroll"', html)
            self.assertIn('data="../../../ReMASTER_strip.svg"', html)
            self.assertIn('backface-visibility: hidden;', html)
            self.assertIn('appearance: none; height: 2px; border-radius: 999px;', html)
            self.assertIn('background: rgba(20,22,34,0.42);', html)
            self.assertIn('.seek-wrap:hover,', html)
            self.assertIn('white-space: nowrap;', html)
            self.assertIn('class="song-meta-body"', html)
            self.assertNotIn('class="song-kicker"', html)
            self.assertIn('class="chart-details"', html)
            self.assertNotIn('class="note-stats"', html)
            self.assertIn('<span>BPM 范围</span>', html)
            self.assertIn('aspect-ratio: 1 / 1;', html)
            self.assertIn('width: min(100%, calc(100vh - var(--rhythm-height)));', html)
            self.assertIn('inset: 0;', html)
            self.assertIn('width: 100%;', html)
            self.assertIn('height: 100%;', html)
            video_style = html.split('.video-crop video {', 1)[1].split('}', 1)[0]
            self.assertIn('object-fit: cover;', video_style)
            self.assertIn('object-position: center center;', video_style)
            self.assertIn('clip-path: circle(50% at 50% 50%);', video_style)
            self.assertIn('transform: none;', video_style)
            self.assertIn('grid-template-rows: minmax(140px, 1fr) max-content;', html)
            self.assertIn('right: 0;', html.split('@media (max-width: 700px) and', 1)[1].split('}', 1)[0])
            self.assertIn('width: min(100%, 100cqh);', html)
            self.assertNotIn('--video-crop-x:', html)
            self.assertNotIn('class="video-watermark-mask"', html)
            self.assertNotIn('transform: scale(1.16) translateX(-7%);', html)
            self.assertNotIn('translateX(-4.5%)', html)
            self.assertIn('image-rendering: auto;', html)
            self.assertIn('border-top: none;', html)
            self.assertIn('box-shadow: none;', html)
            self.assertIn('display: none;', html)
            self.assertIn('background: none;', html)
            self.assertIn('class="bpm-readout"', html)
            self.assertIn('class="measure-status"', html)
            self.assertIn('id="measureNumber">1</strong>', html)
            self.assertIn('class="meter-status"', html)
            self.assertIn('id="meterSignature">4/4</strong>', html)
            self.assertIn('const MEASURE_BOUNDARIES = ', html)
            self.assertIn('const METER_SECTIONS = ', html)
            self.assertIn('function findMeasureNumber(beat)', html)
            self.assertIn('function findMeterSignature(beat)', html)
            self.assertIn('measureNumber.textContent = String(currentMeasure);', html)
            self.assertIn('meterSignature.textContent = currentMeter;', html)
            self.assertNotIn('outer-hexagon', html)
            self.assertIn('class="left-pentagon"', html)
            self.assertNotIn('<div class="detail-item"><span>拍号</span>', html)

    def test_html_strip_only_scales_by_height_even_on_fast_charts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chart = MAIDATA_WITH_REMASTER.replace("1,2,E", "1,2,(300)3,4,(120)5,E")
            (root / "maidata.txt").write_text(chart, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="60"></svg>', encoding="utf-8"
            )
            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")
            self.assertNotIn('PEAK_BPM_SVG', html)
            self.assertIn('transform: scale(var(--strip-scale));', html)
            layout = html.split('function layoutStripSvg()', 1)[1].split('function scrollDistanceSvg', 1)[0]
            self.assertIn('displayScaleSvg = height / 60;', layout)
            self.assertNotIn('playbackRate', layout)
            self.assertIn('markerCenterSvg / displayScaleSvg', html)
            rate = html.split('function setRateSvg(value)', 1)[1].split('function setDelaySvg', 1)[0]
            self.assertNotIn('layoutStripSvg()', rate)
            self.assertLess(rate.index('pvSvg.playbackRate = rate'), rate.index('rebuildStripAnimationSvg(current)'))

    def test_html_fine_tune_delay_control_present(self):
        """页面包含微调延迟滑块及其输入/更新绑定。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="66"></svg>', encoding="utf-8"
            )
            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")

            self.assertIn('let delayMs = 0;', html)
            self.assertIn('class="speed-delay-group"', html)
            self.assertIn('function updateDelayUi(value)', html)
            self.assertIn('function setDelay(value)', html)
            self.assertIn("delaySlider.addEventListener('input'", html)
            self.assertIn("delayInput.addEventListener('input'", html)
            self.assertIn('updateDelayUi(0);', html)
            self.assertIn('delaySlider.disabled = !videoReady;', html)
            self.assertIn('delayInput.disabled = !videoReady;', html)
            self.assertIn('--delay-fill-start: 50%; --delay-fill-end: 50%;', html)
            self.assertIn('rgba(77,208,225,0.14)', html)

    def test_html_measure_numbering_keeps_empty_measure_before_first_note(self):
        """首音前的空小节计入小节边界与总数显示。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maidata = MAIDATA_WITH_REMASTER.replace(
                "{4}1,2,E", "{4},,,,1,2,E",
            )
            (root / "maidata.txt").write_text(maidata, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="960" height="66"></svg>', encoding="utf-8"
            )

            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")

            self.assertIn('const MEASURE_BOUNDARIES = [0.0, 4.0];', html)
            self.assertIn('<strong id="measureNumber">1</strong><em>/ 2</em>', html)

    def test_html_rebuilds_and_uses_complete_svg_segments(self):
        """缺失的分段被重新生成，HTML 走 segmented-svg 渲染，并附带本地 http 辅助文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="8000" height="60"></svg>', encoding="utf-8"
            )
            (root / "ReMASTER_strip_seg_000.svg").write_text(
                '<svg width="7232" height="60"></svg>', encoding="utf-8"
            )
            strip_video = render_strip_video.strip_video_path(root, 6)
            strip_video.parent.mkdir(parents=True, exist_ok=True)
            strip_video.write_bytes(b"video")
            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")

            self.assertIn(
                '"src": "../strip/segments/strip_seg_000.svg"',
                html,
            )
            self.assertIn('id="virtualStrip"', html)
            self.assertNotIn('<video class="strip-video"', html)
            segment_dir = root / "outputs" / "ReMASTER" / "strip" / "segments"
            self.assertTrue(segment_dir.exists())
            self.assertEqual(
                len(list(segment_dir.glob("strip_seg_*.svg"))),
                9,
            )
            html_dir = root / "outputs" / "ReMASTER" / "html"
            self.assertTrue((html_dir / "打开分析页面.cmd").exists())
            self.assertTrue((html_dir / "_open_analysis_server.py").exists())
            self.assertIn(
                'ThreadingHTTPServer(("127.0.0.1", 0), AnalysisHandler)',
                (html_dir / "_open_analysis_server.py").read_text(encoding="utf-8"),
            )
            self.assertIn(
                'self.send_header("Content-Range"',
                (html_dir / "_open_analysis_server.py").read_text(encoding="utf-8"),
            )
            self.assertIn(
                'except (BrokenPipeError, ConnectionResetError,',
                (html_dir / "_open_analysis_server.py").read_text(encoding="utf-8"),
            )

    def test_html_ignores_obsolete_strip_video_metadata(self):
        """旧式 strip_video 元数据被忽略，页面回落到分段 SVG 渲染。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(
                MAIDATA_WITH_REMASTER,
                encoding="utf-8",
            )
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="8000" height="60"></svg>',
                encoding="utf-8",
            )
            video = (
                root / "outputs" / "ReMASTER" / "strip"
                / "strip_video.hires.mp4"
            )
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"video")
            render_strip_video.strip_video_metadata_path(root, 6).write_text(
                json.dumps({
                    "filename": video.name,
                    "width": 4096,
                    "height": 216,
                    "logical_width": 2048,
                    "logical_height": 108,
                    "marker_x": 344.064,
                }),
                encoding="utf-8",
            )

            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")

            self.assertNotIn('<video class="strip-video"', html)
            self.assertNotIn('--strip-video-width:', html)
            self.assertIn('id="virtualStrip"', html)
            self.assertIn(
                '"src": "../strip/segments/strip_seg_000.svg"',
                html,
            )

    def test_html_regenerates_when_offset_is_newer_than_output(self):
        """offset 文件比 HTML 新时判定需要重新生成。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html_path = root / "MASTER_analysis.html"
            offset_path = root / "MASTER_offset.txt"
            html_path.write_text("old", encoding="utf-8")
            offset_path.write_text("5.0000\n", encoding="utf-8")
            old_time = 1000
            new_time = 2000
            os.utime(html_path, (old_time, old_time))
            os.utime(offset_path, (new_time, new_time))

            self.assertTrue(make_html.output_needs_regeneration(str(root), 5, str(html_path)))

    def test_html_regenerates_when_meter_is_newer_than_output(self):
        """拍号文件比 HTML 新时判定需要重新生成。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            html_path = analysis_html_path(root, 5)
            html_path.parent.mkdir(parents=True)
            html_path.write_text(
                f'<body data-renderer-version="{make_html.PLAYER_RENDERER_VERSION}">',
                encoding="utf-8",
            )
            meter = meter_file_path(root, 5)
            meter.parent.mkdir(parents=True)
            meter.write_text('{}', encoding="utf-8")
            os.utime(html_path, ns=(1_000_000_000, 1_000_000_000))
            os.utime(meter, ns=(2_000_000_000, 2_000_000_000))

            self.assertTrue(make_html.output_needs_regeneration(
                root, 5, html_path,
            ))

    def test_html_skips_unchanged_content_and_detects_older_changed_offset(self):
        """内容未变且 offset 一致时跳过；传入不同 offset 或磁盘 offset 变化时判定重建。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="66"></svg>', encoding="utf-8",
            )
            offset_path = offset_file_path(root, 6)
            offset_path.parent.mkdir(parents=True, exist_ok=True)
            offset_path.write_text("5.0000\n", encoding="utf-8")
            html_path = Path(make_html.generate_html(str(root), "test", diff_id=6))

            self.assertFalse(make_html.output_needs_regeneration(root, 6, html_path))
            os.utime(html_path, ns=(1_000_000_000, 1_000_000_000))
            self.assertFalse(make_html.output_needs_regeneration(root, 6, html_path))
            self.assertTrue(make_html.output_needs_regeneration(
                root, 6, html_path, offset=0.125,
            ))

            offset_path.write_text("5.1250\n", encoding="utf-8")
            os.utime(offset_path, ns=(500_000_000, 500_000_000))
            self.assertTrue(make_html.output_needs_regeneration(root, 6, html_path))

    def test_html_render_loop_avoids_redundant_dom_work(self):
        """检查页面渲染调度：分段按需挂载、位移交给合成线程的 Web Animation、PV 用原生流式加载、状态按间隔刷新并在缓冲/恢复时重对齐。"""
        # 检查生成页面的关键调度约定，避免逐帧重复 DOM 查询、样式读取或布局。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="66"></svg>', encoding="utf-8"
            )
            strip_video = render_strip_video.strip_video_path(root, 6)
            strip_video.parent.mkdir(parents=True, exist_ok=True)
            strip_video.write_bytes(b"video")
            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")

            # 保留无损矢量源，只解码并挂载当前时间窗口需要的分段纹理。
            active = html.split(
                '<script>\n// ===== 高性能分段 SVG 播放器 =====',
                1,
            )[1]
            self.assertIn('function prepareSegmentsSvg()', html)
            self.assertIn('function updateSegmentWindowSvg(videoTime)', html)
            self.assertIn('const mountedSegmentsSvg = new Map();', html)
            self.assertIn('const segmentSourceBlobsSvg = new Map();', html)
            self.assertIn("return response.blob();", html)
            self.assertIn('URL.createObjectURL(blob)', html)
            self.assertIn('URL.revokeObjectURL(record.objectUrl)', html)
            self.assertIn("image.loading = 'eager';", html)
            self.assertIn("image.decoding = 'async';", html)
            self.assertIn('SEGMENT_LOOKAHEAD_SECONDS_SVG = 10;', html)
            self.assertIn('SEGMENT_WINDOW_BEHIND_SVG = 2;', html)
            self.assertNotIn('virtualStripSvg.replaceChildren(fragment);', html)

            render_strip = active.split(
                'function renderStripSvg(videoTime)', 1
            )[1].split('function updateStatusSvg(', 1)[0]
            self.assertNotIn('updateSegmentWindowSvg(', render_strip)
            frame_loop = active.split(
                'function frameSvg(timestamp)', 1
            )[1].split('function stopFramesSvg()', 1)[0]
            status_block = frame_loop.split(
                'timestamp - lastStatusAtSvg >= STATUS_INTERVAL_SVG_MS', 1
            )[1]
            self.assertIn('updateSegmentWindowSvg(videoTime)', status_block)
            self.assertEqual(frame_loop.count('updateSegmentWindowSvg('), 1)

            # 高频位移交给合成线程上的 Web Animation，降低主线程逐帧工作量。
            self.assertIn('function frameSvg(timestamp)', html)
            self.assertIn('rafSvg = requestAnimationFrame(frameSvg);', html)
            self.assertIn(
                "const transform = 'translate3d(' + (-distance) + 'px,0,0)';",
                html,
            )
            self.assertIn('virtualStripSvg.style.transform = transform;', html)
            self.assertIn('function buildStripAnimationSvg()', active)
            self.assertIn(
                'stripAnimationSvg = virtualStripSvg.animate(keyframes, {',
                active,
            )
            self.assertIn(
                "document.body.dataset.scrollDriver = "
                "'web-animations-compositor';",
                active,
            )
            self.assertIn('const STATUS_INTERVAL_SVG_MS = 100;', html)
            self.assertIn('function playbackTimeSvg(timestamp = performance.now())', html)
            self.assertNotIn('PLAYBACK_CLOCK_SYNC_INTERVAL_MS', html.split(
                '<script>\n// ===== 高性能分段 SVG 播放器 =====', 1
            )[1])
            self.assertIn('seekRectSvg', html)

            # PV 使用浏览器原生 Range 流式加载，不复制成页面 Blob；
            # 预加载门槛只要求媒体元数据和所需 SVG 纹理就绪。
            self.assertIn("pvSvg.preload = 'metadata';", active)
            self.assertIn('pvSvg.src = source.src;', active)
            self.assertNotIn('fetchWholeVideoSvg', active)
            self.assertNotIn('response.body.getReader()', active)
            video_preload = active.split(
                'async function prepareVideoSvg()', 1
            )[1].split('function refreshAvailabilitySvg()', 1)[0]
            self.assertNotIn('response.blob()', video_preload)
            self.assertNotIn('URL.createObjectURL', video_preload)
            self.assertIn(
                'const ready = pvReadySvg && segmentsReadySvg;',
                active,
            )
            self.assertIn("segmentResidentStrategy: 'windowed-vector'", html)
            self.assertIn('mountedSegmentCount: mountedSegmentsSvg.size', html)
            self.assertIn('segmentDecodeFailures: segmentDecodeFailureCountSvg', html)
            self.assertIn('dataset.svgSegmentEvictions', html)
            self.assertIn('dataset.svgSegmentDecodeFailures', html)

            # 缓冲时暂停合成动画时钟，恢复播放与实际呈现的视频帧都要重新对齐 PV。
            waiting_handler = active.split(
                "pvSvg.addEventListener('waiting', () => {", 1
            )[1].split('});', 1)[0]
            self.assertIn('pauseForVideoBufferingSvg();', waiting_handler)
            playing_handler = active.split(
                "pvSvg.addEventListener('playing', () => {", 1
            )[1].split('});', 1)[0]
            self.assertIn('reanchorToVideoFrameSvg(pvSvg.currentTime, true);', playing_handler)
            self.assertIn('scheduleVideoFrameSvg();', playing_handler)
            self.assertIn('pvSvg.requestVideoFrameCallback(observeVideoFrameSvg)', active)
            self.assertIn('Math.abs(animationTime - videoTime)', active)
            self.assertIn('const VIDEO_FRAME_STALL_TIMEOUT_SVG_MS = 350;', active)
            self.assertIn('lastPresentedFrameAtSvg = timestamp;', active)
            self.assertIn('timestamp - lastPresentedFrameAtSvg', active)
            self.assertIn(
                "pvSvg.addEventListener('pause', () => {",
                active,
            )
            buffering_clock = active.split(
                'function playbackTimeSvg(', 1
            )[1].split('function scrollDistanceSvg', 1)[0]
            self.assertIn('if (videoBufferingSvg)', buffering_clock)
            self.assertIn('presentedVideoTimeSvg', buffering_clock)
            playback_clock = active.split(
                'function playbackTimeSvg(', 1
            )[1].split('function renderStripSvg', 1)[0]
            self.assertNotIn('readyState < 2', playback_clock)
            self.assertIn(
                "document.body.dataset.clockMode = "
                "'presented-video-frame-reanchored';",
                active,
            )

    def test_strip_video_timeline_uses_chart_time_zero_and_120_fps(self):
        """滚动时间线从谱面 0 时刻与标记 x 起始，帧位置等距插值且帧率常量为 120。"""
        notes, timeline, _ = parse_inote("{4},,,,1,2,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)

        times, positions = render_strip_video._build_scroll_timeline(chart)
        self.assertEqual(times[0], 0.0)
        self.assertAlmostEqual(
            positions[0],
            visualize.PAD_X
            - render_strip_video.STRIP_VIDEO_MARKER_X
            / render_strip_video.SVG_SCALE,
        )
        frames = render_strip_video._frame_positions(
            [0.0, 1.0],
            [0.0, 100.0],
            fps=4,
        )
        self.assertEqual(frames, [0.0, 25.0, 50.0, 75.0])
        self.assertEqual(render_strip_video.STRIP_VIDEO_FPS, 120)

    def test_strip_video_cache_tracks_manual_sweep_edits(self):
        """条带视频指纹覆盖本难度扫键文件：编辑它使缓存过期，无关难度的文件不影响当前判定。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            sweep_path = sweep_maidata_path(root, 6)
            sweep_path.parent.mkdir(parents=True, exist_ok=True)
            sweep_path.write_text(
                MAIDATA_WITH_REMASTER,
                encoding="utf-8",
            )
            fingerprint = render_strip_video._source_fingerprint(root, 6)
            video = (
                root / "outputs" / "ReMASTER" / "strip"
                / "strip_video.test.mp4"
            )
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"video")
            metadata = {
                "version": render_strip_video.STRIP_VIDEO_FORMAT_VERSION,
                "fingerprint": fingerprint,
                "fps": render_strip_video.STRIP_VIDEO_FPS,
                "width": render_strip_video.STRIP_VIDEO_WIDTH,
                "height": render_strip_video.STRIP_VIDEO_HEIGHT,
                "logical_width": render_strip_video.STRIP_VIDEO_LOGICAL_WIDTH,
                "logical_height": render_strip_video.STRIP_VIDEO_LOGICAL_HEIGHT,
                "supersample": render_strip_video.STRIP_VIDEO_SUPERSAMPLE,
                "marker_x": render_strip_video.STRIP_VIDEO_MARKER_X,
                "filename": video.name,
            }
            render_strip_video.strip_video_metadata_path(root, 6).write_text(
                json.dumps(metadata),
                encoding="utf-8",
            )
            self.assertEqual(render_strip_video.strip_video_path(root, 6), video)
            self.assertTrue(render_strip_video.strip_video_is_current(root, 6))

            unrelated_sweep = sweep_maidata_path(root, 5)
            unrelated_sweep.parent.mkdir(parents=True, exist_ok=True)
            unrelated_sweep.write_text("unrelated", encoding="utf-8")
            self.assertTrue(render_strip_video.strip_video_is_current(root, 6))

            sweep_path.write_text(
                MAIDATA_WITH_REMASTER + "\n",
                encoding="utf-8",
            )
            self.assertFalse(render_strip_video.strip_video_is_current(root, 6))

    def test_compact_strip_png_can_render_at_video_scale(self):
        """紧凑 PNG 以视频光栅比例渲染，尺寸为行宽乘缩放与视频高度。"""
        notes, timeline, _ = parse_inote("{16}1,2,3,4,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)
        total_beats = 1
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "strip.png"
            visualize.render_compact_strip_png(
                events,
                total_beats,
                120,
                chart,
                output,
                raster_scale=render_strip_video.STRIP_VIDEO_RASTER_SCALE,
            )
            with Image.open(output) as image:
                self.assertEqual(
                    image.size,
                    (
                        round(
                            visualize.row_width_px(total_beats)
                            * render_strip_video.STRIP_VIDEO_RASTER_SCALE
                        ),
                        render_strip_video.STRIP_VIDEO_HEIGHT,
                    ),
                )

    def test_smaller_sixteenth_notes_remain_visually_tangent(self):
        """音符外径与十六分间距相等，环宽等常量保证 16 分音符仍相切可辨。"""
        visible_diameter = visualize.NOTE_OUTER_DIAMETER
        sixteenth_spacing = visualize.PX_PER_BEAT / 4
        self.assertAlmostEqual(visible_diameter, sixteenth_spacing)
        self.assertEqual(visible_diameter, 27.0)
        self.assertEqual(visualize.NOTE_AREA_H, 46)
        self.assertEqual(visualize.LABEL_AREA_H, 14)
        self.assertEqual(visualize.LABEL_GAP, 0)
        self.assertEqual(visualize.NOTE_RING_W, 1.0)
        self.assertEqual(visualize.NOTE_RING_GAP, 1.0)

    def test_sweep_marks_first_note_with_highlight_ring(self):
        """单键连续下行时仅首事件被标记为扫键起点，并渲染扫键色高亮环。"""
        notes, timeline, _ = parse_inote("{24}1,2,3,4,5,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [event['is_sweep_start'] for event in events],
            [True, False, False, False, False],
        )

        primitives, _ = visualize.build_primitives(events, 4, 2, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']
        self.assertEqual(rings[0][4], visualize.SWEEP_RING_COLOR)
        self.assertTrue(all(ring[4] != visualize.SWEEP_RING_COLOR for ring in rings[1:]))

    def test_sweep_accepts_sixteenth_note_staircase(self):
        """十六分单键阶梯（1→2→…→5）可被识别为扫键起点。"""
        notes, timeline, _ = parse_inote("{16}1,2,3,4,5,E", 120)
        chart = Chart(
            level=12,
            designer="Tester",
            notes=notes,
            bpm_timeline=timeline,
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [index for index, event in enumerate(events)
             if event['is_sweep_start']],
            [0],
        )

    def test_sweep_supports_reverse_wrap_and_equivalent_48th_grid(self):
        """48 分网格的往返包络扫键（3→1→8→7）仍识别为同一扫键段。"""
        notes, timeline, _ = parse_inote("{48}3,,2,,1,,8,,7,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)

        self.assertTrue(events[0]['is_sweep_start'])
        self.assertEqual(
            [event['notes'][0].button for event in events],
            [3, 2, 1, 8, 7],
        )

    def test_sweep_supports_simultaneous_two_hand_staircases(self):
        """双手同步、相向及更密的并行阶梯均从首事件开始扫键。"""
        cases = (
            "{16}4/8,3/7,2/6,1/5,E",  # parallel counter-clockwise
            "{16}1/8,2/7,3/6,E",      # hands move towards each other
            "{24}1/5,2/6,3/7,4/8,E",  # denser parallel sweep
        )
        for inote in cases:
            with self.subTest(inote=inote):
                notes, timeline, _ = parse_inote(inote, 120)
                chart = Chart(level=12, designer="Tester", notes=notes,
                              bpm_timeline=timeline)
                events = visualize.compute_rhythm_events(chart)
                self.assertEqual(
                    [index for index, event in enumerate(events)
                     if event['is_sweep_start']],
                    [0],
                )

    def test_two_hand_sweep_allows_one_incidental_head_key(self):
        """双手扫键允许起始和弦附带一个偶然键，而不破坏识别。"""
        notes, timeline, _ = parse_inote(
            "{16}1/5/8,2/6,3/7,4/8,1/5,E",
            120,
        )
        chart = Chart(
            level=12,
            designer="Tester",
            notes=notes,
            bpm_timeline=timeline,
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [index for index, event in enumerate(events)
             if event['is_sweep_start']],
            [0],
        )

    def test_two_hand_sweep_marks_shared_single_key_head(self):
        """共享单键头的双手扫键只标记首个事件，其余事件无扫键环。"""
        notes, timeline, _ = parse_inote(
            "{48}8,1/7,2/6,3/5,4,E",
            120,
        )
        chart = Chart(
            level=12,
            designer="Tester",
            notes=notes,
            bpm_timeline=timeline,
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [
                {note.button for note in event['notes']
                 if note.note_type != NoteType.SLIDE}
                for event in events
            ],
            [{8}, {1, 7}, {2, 6}, {3, 5}, {4}],
        )
        self.assertEqual(
            [index for index, event in enumerate(events)
             if event['is_sweep_start']],
            [0],
        )

        primitives, _ = visualize.build_primitives(events, 4, 1, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']
        self.assertEqual(rings[0][4], visualize.SWEEP_RING_COLOR)
        self.assertTrue(
            all(ring[4] != visualize.SWEEP_RING_COLOR for ring in rings[1:])
        )

    def test_sweep_rejects_slower_two_note_and_inconsistent_chord_staircases(self):
        """过慢（每拍两音）或和弦结构不连续的序列不被判定为扫键。"""
        cases = (
            "{8}1,2,3,4,5,E",
            "{24}1,2,E",
            "{8}1/5,2/6,3/7,4/8,E",
            "{16}1/5,2/7,3/8,E",
        )
        for inote in cases:
            with self.subTest(inote=inote):
                notes, timeline, _ = parse_inote(inote, 120)
                chart = Chart(level=12, designer="Tester", notes=notes,
                              bpm_timeline=timeline)
                events = visualize.compute_rhythm_events(chart)
                self.assertFalse(any(event['is_sweep_start'] for event in events))

    def test_sweep_rejects_axis_interactions(self):
        """沿轴向来回的抖动序列（如 6-5-6-7-6）不构成扫键。"""
        # 轴键夹杂的模式容易误判为连续扫键，必须与真正沿相邻按钮移动的序列区分。
        cases = (
            "{16}6,5,6,7,6,E",
            "{16}3,4,3,2,3,E",
            "{24}6,5,6,7,6,E",
            "{24}3,4,3,2,3,E",
        )
        for inote in cases:
            with self.subTest(inote=inote):
                notes, timeline, _ = parse_inote(inote, 120)
                chart = Chart(
                    level=12,
                    designer="Tester",
                    notes=notes,
                    bpm_timeline=timeline,
                )
                events = visualize.compute_rhythm_events(chart)
                self.assertFalse(any(event['is_sweep_start'] for event in events))

    def test_single_hand_sweep_is_not_remarked_at_incidental_chords(self):
        """单手扫键途中的偶然和弦不触发二次标记。"""
        notes, timeline, _ = parse_inote(
            "{24}1/5,2,3,4,5,6,3/7,8,1,2,3,4,1/5,6,7,8,1,2,E",
            120,
        )
        chart = Chart(
            level=12,
            designer="Tester",
            notes=notes,
            bpm_timeline=timeline,
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [index for index, event in enumerate(events)
             if event['is_sweep_start']],
            [0],
        )

    def test_single_hand_sweep_ignores_interleaved_isolated_taps(self):
        """交织的孤立 TAP 不打断也不重开扫键段。"""
        notes, timeline, _ = parse_inote(
            (
                "{96}4/8,,,7,,,6,,,5,,,4,,,3,7,,2,,,1,,,8,,,7,,,6,,2,"
                "5,,,4,,,3,,,2,,,1,E"
            ),
            120,
        )
        chart = Chart(
            level=12,
            designer="Tester",
            notes=notes,
            bpm_timeline=timeline,
        )
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [index for index, event in enumerate(events)
             if event['is_sweep_start']],
            [0],
        )

    def test_double_break_head_forms_a_sweep_and_break_color_has_priority(self):
        """双 Break 头仍构成扫键，但环色取 Break 色而非扫键色。"""
        notes, timeline, _ = parse_inote("{24}1/5b,6,7,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)

        self.assertTrue(events[0]['is_sweep_start'])
        primitives, _ = visualize.build_primitives(events, 4, 1, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']
        self.assertEqual(rings[0][4], visualize.BREAK_RING_COLOR)
        self.assertNotEqual(rings[0][4], visualize.SWEEP_RING_COLOR)

    def test_reversing_sweep_uses_the_turning_note_as_the_next_start(self):
        """往返扫键在折返音符处开启新的扫键段。"""
        notes, timeline, _ = parse_inote("{24}1,2,3,4,5,4,3,2,1,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)

        self.assertEqual(
            [index for index, event in enumerate(events) if event['is_sweep_start']],
            [0, 4],
        )

    def test_protected_touch_and_break_note_rings(self):
        """EX/触摸等受保护音符与 Break 音符的环，按虚线/颜色规则区分且 SVG 输出一致。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        events = [
            {'beat': 0.0, 'nv': 16, 'nv_label': '16',
             'notes': [Note(NoteType.TAP, 1, 0.0, extra={'is_ex': True})], 'time': 0.0},
            {'beat': 1.0, 'nv': 16, 'nv_label': '16',
             'notes': [Note(NoteType.TOUCH, 0, 0.5)], 'time': 0.5},
            {'beat': 2.0, 'nv': 16, 'nv_label': '16',
             'notes': [Note(NoteType.BREAK, 2, 1.0)], 'time': 1.0},
            {'beat': 3.0, 'nv': 16, 'nv_label': '16',
             'notes': [Note(NoteType.BREAK, 3, 1.5, extra={'is_ex': True})], 'time': 1.5},
        ]
        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']

        self.assertEqual(len(rings), 4)
        self.assertEqual(rings[0][6], visualize.NOTE_RING_DASH)
        self.assertEqual(rings[1][6], visualize.NOTE_RING_DASH)
        self.assertEqual(rings[2][4], visualize.BREAK_RING_COLOR)
        self.assertEqual(rings[2][6], '')
        self.assertEqual(rings[3][4], visualize.BREAK_RING_COLOR)
        self.assertEqual(rings[3][6], visualize.NOTE_RING_DASH)
        self.assertTrue(all(ring[5] == visualize.NOTE_RING_W for ring in rings))
        self.assertIn('stroke-dasharray="3 2"', visualize._prim_to_svg(rings[0], 0))
        self.assertIn(visualize.BREAK_RING_COLOR, visualize._prim_to_svg(rings[3], 0))

    def test_center_touch_c1_renders_as_protected_dashed_ring(self):
        """中心触摸 C1 解析为单个受保护触摸，并以虚线环渲染。"""
        notes, timeline, _ = parse_inote("{16}C1,,5,E", 120)
        chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
        events = visualize.compute_rhythm_events(chart)
        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']

        self.assertEqual(events[0]['notes'][0].note_type, NoteType.TOUCH)
        self.assertEqual(len(events[0]['notes']), 1)
        self.assertEqual(rings[0][6], visualize.NOTE_RING_DASH)

    def test_note_ring_uses_all_protected_multi_and_diamond_rules(self):
        """菱形环仅用于 EX 事件；多键/触摸/带 Break 的组合事件按优先级取颜色与虚线。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        events = [
            {'beat': 0.0, 'nv': 16, 'nv_label': '16', 'style_label': '4.',
             'notes': [Note(NoteType.TAP, 1, 0.0, extra={'is_ex': True})], 'time': 0.0},
            {'beat': 1.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.TOUCH, 0, 0.5),
                 Note(NoteType.TAP, 2, 0.5),
             ], 'time': 0.5},
            {'beat': 2.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.TAP, 1, 1.0),
                 Note(NoteType.TAP, 8, 1.0),
             ], 'time': 1.0},
            {'beat': 3.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.BREAK, 1, 1.5),
                 Note(NoteType.TAP, 8, 1.5),
             ], 'time': 1.5},
        ]
        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        diamond_rings = [primitive for primitive in primitives if primitive[0] == 'diamond_ring']
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']

        self.assertEqual(len(diamond_rings), 1)
        self.assertEqual(diamond_rings[0][4], '#ffffff')
        self.assertEqual(diamond_rings[0][6], visualize.NOTE_RING_DASH)
        self.assertIn('<polygon', visualize._prim_to_svg(diamond_rings[0], 0))
        self.assertNotIn('<circle', visualize._prim_to_svg(diamond_rings[0], 0))

        self.assertEqual(rings[0][4], '#ffffff')
        self.assertEqual(rings[0][6], '')
        self.assertEqual(rings[1][4], '#ffffff')
        self.assertEqual(rings[2][4], visualize.BREAK_RING_COLOR)

    def test_only_non_star_break_presses_color_the_ring(self):
        """绝赞星头和滑条路径不染色，同押中另有普通绝赞时仍用橙红环。"""
        for token, colored in (
            ("1b$", False), ("1b$$", False), ("1b-4[4:1]", False),
            ("1bh[4:1]-4[4:1]", False), ("1-4b[4:1]", False),
            ("1?-4[4:1]b", False), ("1b-4[4:1]b/5", False),
            ("1b-4[4:1]/5b", True), ("1bh[4:1]", True), ("1b@-4[4:1]", True),
        ):
            with self.subTest(token=token):
                notes, timeline, _ = parse_inote(f"{{4}}{token},E", 120)
                self.assertTrue(any(note.is_break for note in notes))
                chart = Chart(level=12, designer="Tester", notes=notes, bpm_timeline=timeline)
                events = visualize.compute_rhythm_events(chart)
                primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
                colors = [p[4] for p in primitives if p[0] == 'ring']
                self.assertEqual(colors, [visualize.BREAK_RING_COLOR if colored else '#ffffff'])

    def test_break_star_keeps_ex_dash_and_sweep_color(self):
        notes, _, _ = parse_inote("{4}1bx-4[4:1]b,E", 120)
        self.assertEqual(visualize._event_ring_style(notes, is_sweep_start=True),
                         (visualize.SWEEP_RING_COLOR, visualize.NOTE_RING_DASH))

    def test_slide_objects_do_not_create_multi_press_ring_color(self):
        """同一时刻存在滑条不算多键，普通 TAP 环不被误染成特殊颜色。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        events = [
            {'beat': 0.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.TAP, 1, 0.0),
                 Note(NoteType.SLIDE, 1, 0.0, duration_sec=1.0, end_button=4),
             ], 'time': 0.0},
            {'beat': 1.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.TAP, 2, 0.5),
                 Note(NoteType.HOLD, 3, 0.5, duration_sec=1.0),
             ], 'time': 0.5},
            {'beat': 2.0, 'nv': 16, 'nv_label': '16',
             'notes': [
                 Note(NoteType.TOUCH, 0, 1.0),
                 Note(NoteType.SLIDE, 4, 1.0, duration_sec=1.0, end_button=7),
             ], 'time': 1.0},
        ]
        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        rings = [primitive for primitive in primitives if primitive[0] == 'ring']

        self.assertEqual(rings[0][4], '#ffffff')
        self.assertEqual(rings[0][6], '')
        self.assertEqual(rings[1][4], '#ffffff')
        self.assertEqual(rings[1][6], '')
        self.assertEqual(rings[2][4], '#ffffff')
        self.assertEqual(rings[2][6], visualize.NOTE_RING_DASH)

    def test_note_value_labels_grow_without_exceeding_neighbor_space(self):
        """密集 32 分音符的标签字号可放大，但不超过相邻音符间距。"""
        chart = Chart(level=12, designer="Tester", bpm_timeline=[(0.0, 120.0)])
        events = [
            {'beat': beat, 'nv': 32, 'nv_label': '32', 'notes': [], 'time': beat / 2}
            for beat in (0.0, 0.125, 0.25)
        ]
        primitives, _ = visualize.build_primitives(events, 4, 4, 120, chart)
        label_sizes = [
            primitive[5]
            for primitive in primitives
            if primitive[0] == 'text' and primitive[3] == '32'
        ]
        self.assertTrue(label_sizes)
        self.assertTrue(all(6.9 < size <= 13.2 for size in label_sizes))
        estimated_width = max(label_sizes) * 0.62 * len('32')
        self.assertLess(estimated_width, 0.125 * visualize.PX_PER_BEAT)

    def test_label_style_defaults_to_bold_for_readability(self):
        """标签样式默认粗体；非主时值（3/2）用灰色但仍为粗体。"""
        self.assertEqual(visualize._label_style('16', 16), ('#111111', 'bold', 'normal'))
        self.assertEqual(visualize._label_style('3/2', None), ('#7f7f7f', 'bold', 'normal'))

    def test_html_prefers_actual_remaster_preview_filename(self):
        """HTML 优先引用目录中真实存在的预览文件名，回退路径排在其后。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "maidata.txt").write_text(MAIDATA_WITH_REMASTER, encoding="utf-8")
            (root / "ReMASTER_strip.svg").write_text(
                '<svg width="640" height="66"></svg>', encoding="utf-8"
            )
            (root / "re.master_PREVIEW.MP4").touch()
            output = make_html.generate_html(str(root), "test", diff_id=6)
            html = Path(output).read_text(encoding="utf-8")
            self.assertLess(
                html.index('"src": "../../../re.master_PREVIEW.MP4"'),
                html.index('"src": "../video/preview.mp4"'),
            )

    def test_run_all_reuses_alignment_without_force(self):
        """默认不强制时各步骤 force 全为 False，且音频步骤固定追加 -offset。"""
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(run_all, "run_step", return_value=True) as run_step:
            result = run_all.main()
        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[3] for call in run_step.call_args_list],
            [False, False, False, False, False, False],
        )
        self.assertEqual(len(run_step.call_args_list), 6)
        self.assertEqual(run_step.call_args_list[1].args[2], ['-d', 'song', '-diff', '5'])
        self.assertEqual(run_step.call_args_list[2].args[2], ['-d', 'song', '-diff', '5'])
        self.assertEqual(run_step.call_args_list[3].args[2], ['-d', 'song', '-diff', '5'])
        self.assertEqual(run_step.call_args_list[4].args[2], ['-d', 'song', '-diff', '5', '-offset', '0.0'])

    def test_run_all_force_preserves_meter_and_video_but_realigns_audio(self):
        """-f 强制时仅小节与视频步骤保持非强制，其余（含音频）步骤强制重建。"""
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py", "-f"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(run_all, "run_step", return_value=True) as run_step:
            result = run_all.main()

        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[3] for call in run_step.call_args_list],
            [False, True, False, True, True, True],
        )

    def test_run_all_returns_failure_when_a_step_fails(self):
        """任一步骤失败时 run_all 返回失败码 1。"""
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(run_all, "run_step", side_effect=[True, False, True, True, True, True]):
            result = run_all.main()
        self.assertEqual(result, 1)

    def test_run_all_does_not_publish_frontend_after_alignment_failure(self):
        """对齐步骤失败后不再继续后续 HTML/播放器发布步骤。"""
        # 对齐失败后不应继续生成会引用旧偏移的 HTML/播放器数据。
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(
                 run_all, "run_step", side_effect=[True, True, True, False],
             ) as run_step:
            result = run_all.main()

        self.assertEqual(result, 1)
        self.assertEqual(len(run_step.call_args_list), 4)

    def test_run_all_only_passes_difficulty_to_supporting_steps(self):
        """难度与偏移参数按步骤类别传递：分析步骤带 -diff，音频步骤额外带 -offset。"""
        selected = [SongFolder(Path("Xaleid◆scopiX"), "Xaleid◆scopiX", "11820")]
        with mock.patch.object(sys, "argv", ["run_all.py", "-d", "11820", "-diff", "6"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[6]), \
             mock.patch.object(run_all, "run_step", return_value=True) as run_step:
            result = run_all.main()
        self.assertEqual(result, 0)
        calls = run_step.call_args_list
        self.assertEqual(calls[0].args[2], ['-d', 'Xaleid◆scopiX', '-diff', '6'])
        self.assertEqual(calls[1].args[2], ['-d', 'Xaleid◆scopiX', '-diff', '6'])
        self.assertEqual(calls[2].args[2], ['-d', 'Xaleid◆scopiX', '-diff', '6'])
        self.assertEqual(
            calls[4].args[2],
            ['-d', 'Xaleid◆scopiX', '-diff', '6', '-offset', '0.0'],
        )

    def test_run_step_returns_status_and_prints_only_its_timing(self):
        """run_step 成功返回 True，且只打印该步骤用时、不泄漏子进程输出。"""
        process = mock.Mock(returncode=0, stdout="child stdout", stderr="child stderr")
        with mock.patch.object(run_all.subprocess, "run", return_value=process), \
             mock.patch("builtins.print") as fake_print:
            ok = run_all.run_step("step", "script.py", [])

        self.assertTrue(ok)
        fake_print.assert_called_once()
        self.assertIn("step 用时", fake_print.call_args.args[0])
        self.assertNotIn("child stdout", fake_print.call_args.args[0])

    def test_run_all_prints_once_after_all_steps_of_a_difficulty_finish(self):
        """一个难度全部步骤完成后只打印一次带时间戳的完成行。"""
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(run_all, "run_step", side_effect=[True, True, True, True, True, True]), \
             mock.patch.object(run_all, "timestamp_now", return_value="12:34:56"), \
             mock.patch("builtins.print") as fake_print:
            result = run_all.main()

        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[0] for call in fake_print.call_args_list],
            ["[12:34:56] song MASTER 完成"],
        )

    def test_run_all_does_not_print_when_a_difficulty_has_failed_steps(self):
        """难度存在失败步骤时不打印完成汇总。"""
        selected = [SongFolder(Path("song"), "song", "song")]
        with mock.patch.object(sys, "argv", ["run_all.py"]), \
             mock.patch.object(run_all, "discover_song_folders", return_value=selected), \
             mock.patch.object(run_all, "target_difficulties_for_song", return_value=[5]), \
             mock.patch.object(run_all, "run_step", side_effect=[True, False, True, True, True, True]), \
             mock.patch("builtins.print") as fake_print:
            result = run_all.main()

        self.assertEqual(result, 1)
        fake_print.assert_not_called()


if __name__ == "__main__":
    unittest.main()
