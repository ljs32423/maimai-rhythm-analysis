"""验证音频相关性对齐的偏移方向、数值精度，以及默认处理难度的选择。

被测对象为 mra.align_audio：对齐精度用例用固定随机种子合成非平稳包络音频，
保证可复现且无需真实歌曲素材；默认难度用例通过 mock 替换文件发现与对齐流程，
只检查 CLI 传入的难度编号。"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import mra.align_audio as align_audio
from mra.align_audio import estimate_track_offset


class AudioAlignmentTests(unittest.TestCase):
    """用固定随机种子的合成音频提供可重复的对齐基准，无需真实歌曲素材。

    覆盖 estimate_track_offset 的偏移方向与数值精度，以及 align_audio.main 在
    未指定难度时对 MASTER / Re:MASTER 的默认选择行为。"""

    def test_fft_matches_both_direct_correlation_ranges(self):
        rng = np.random.default_rng(52)
        for lengths in [(65, 32), (64, 60), (25, 25), (13, 1)]:
            a, b = (rng.normal(size=n).astype(np.float32) for n in lengths)
            for mode in ("full", "valid"):
                corr = align_audio._correlate(a, b, valid=mode == "valid")
                np.testing.assert_allclose(corr, np.correlate(a, b, mode), atol=1e-5)

    def test_negative_lag_refines_to_the_sample(self):
        sr = 11025
        t = np.arange(sr * 36) / sr
        track = (np.random.default_rng(51).normal(size=len(t)) * (.2 + .18 * np.sin(t**2))).astype(np.float32)
        offset, confidence = estimate_track_offset(track[12987:], track, sr)
        self.assertEqual(offset, -12987 / sr)
        self.assertGreater(confidence, .8)

    def test_full_track_correlation_finds_preview_lead_in(self):
        """预览音轨前插 1.37 秒静音后，相关性对齐应恢复同方向的正偏移且置信度足够高。"""
        sr = 1000
        rng = np.random.default_rng(42)
        seconds = 35
        time = np.arange(sr * seconds) / sr
        envelope = 0.25 + 0.55 * (np.sin(time * 0.71) ** 2)
        envelope += 0.2 * (np.sin(time * 0.137 + 0.4) ** 2)
        # 非平稳包络让不同时间位置可区分，避免均匀噪声的响度曲线缺少对齐特征。
        track = (rng.normal(size=len(time)) * envelope).astype(np.float32)

        expected_offset = 1.37
        # 视频音轨前插入静音：预览比原曲晚 1.37 秒开始，应得到同方向的正偏移。
        lead = np.zeros(int(sr * expected_offset), dtype=np.float32)
        video = np.concatenate([lead, track, np.zeros(sr, dtype=np.float32)])
        video += rng.normal(scale=0.02, size=len(video)).astype(np.float32)

        offset, confidence = estimate_track_offset(video, track, sr)
        self.assertAlmostEqual(offset, expected_offset, delta=0.025)
        self.assertGreater(confidence, 0.5)

    def test_extraction_uses_resolved_ffmpeg_without_system_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "随附工具" / "ffmpeg.exe"
            binary.parent.mkdir()
            binary.touch()
            with mock.patch.dict("os.environ", {"PATH": "", "MRA_FFMPEG": str(binary)}), \
                 mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                     [], 0, stdout=bytes(4))) as run:
                audio, _ = align_audio.extract_audio_mono("track.mp3")
            self.assertEqual(Path(run.call_args.args[0][0]), binary.resolve())
            self.assertEqual(len(audio), 2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 FFmpeg 生成带时间戳的预览视频")
    def test_extraction_keeps_audio_stream_delay_on_video_timeline(self):
        # 音频流本身没有前导静音，只有容器里的时间戳将首音放在 312 ms。
        with tempfile.TemporaryDirectory() as tmp:
            preview = Path(tmp) / "preview.mp4"
            subprocess.run([
                "ffmpeg", "-nostdin", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=s=32x32:d=2",
                "-itsoffset", "0.312", "-f", "lavfi", "-i", "sine=duration=1",
                "-c:v", "mpeg4", "-c:a", "aac", preview,
            ], check=True)
            audio, sr = align_audio.extract_audio_mono(preview)
        self.assertIsNotNone(audio)
        first = np.flatnonzero(np.abs(audio) > 0.03)[0] / sr
        self.assertAlmostEqual(first, 0.312, delta=0.003)

    def test_first_onset_in_first_second_and_silent_preview(self):
        sr = 22050
        audio = np.zeros(2 * sr, dtype=np.float32)
        self.assertIsNone(align_audio.detect_first_onset(audio, sr))
        audio[int(0.3 * sr):] = 0.4
        self.assertAlmostEqual(
            align_audio.detect_first_onset(audio, sr), 0.3, delta=0.003,
        )
        audio[:] = 0.4
        self.assertEqual(align_audio.detect_first_onset(audio, sr), 0.0)

    def test_default_cli_prefers_master_and_remaster_when_available(self):
        """CLI 未给 -diff 时只对可用的 MASTER(5) 与 Re:MASTER(6) 调用 align_song，成功退出码为 0。"""
        with mock.patch.object(sys, "argv", ["align_audio.py"]), \
             mock.patch.object(align_audio, "find_song_dirs", return_value=[("song", "song")]), \
             mock.patch.object(
                 align_audio,
                 "find_preview_video",
                 side_effect=lambda _song, difficulty: "preview.mp4" if difficulty in (4, 5, 6) else None,
             ), \
             mock.patch.object(align_audio, "align_song", return_value=1.0) as align_song:
            result = align_audio.main()

        self.assertEqual(result, 0)
        self.assertEqual([call.args[2] for call in align_song.call_args_list], [5, 6])


if __name__ == "__main__":
    unittest.main()
