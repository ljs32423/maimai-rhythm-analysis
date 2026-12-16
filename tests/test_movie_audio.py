"""离线混音使用合成音频测试，不启动预览窗口或采集系统声音。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from scipy.io import wavfile

from mra import movie_audio as audio
from mra.ffmpeg_capabilities import find_binary
from mra.simai_parser import parse_inote, parse_maidata_content


RATE = audio.SAMPLE_RATE


def events(score):
    notes, _, _ = parse_inote("(120){4}" + score + ",E", 120)
    timeline = audio._events(notes, 0.)
    return {name: [(start / RATE, None if end is None else end / RATE) for start, end in times]
            for name, times in timeline.items()}


class SoundEventTests(unittest.TestCase):
    def test_each_ex_break_and_hold_release(self):
        sounds = events("1/3,2bx,4hx[4:1],5")
        self.assertEqual(sounds["answer"], [(0, .5), (.5, 1), (1, 1.5), (1.5, None)])
        self.assertEqual(sounds["tap_perfect"], [(0, 1.5), (1.5, None)])
        self.assertEqual(sounds["tap_ex"], [(.5, 1), (1, None)])
        self.assertEqual(sounds["break_tap"], [(.5, None)])
        self.assertEqual(sounds["break"], [(.5, None)])

    def test_connected_and_headless_slides_with_break_end(self):
        sounds = events("1?-4[4:1]-7[4:1],2-6b[0.125##0.25]")
        self.assertEqual(sounds["answer"], [(.5, None)])
        self.assertEqual(sounds["tap_perfect"], [(.5, None)])
        self.assertEqual(sounds["slide"], [(.5, None)])
        self.assertEqual(sounds["slide_break_start"], [(.625, None)])
        self.assertEqual(sounds["slide_break_slide"], [(.875, None)])
        self.assertEqual(sounds["break"], [(.875, None)])

    def test_touch_hold_continues_until_last_release_and_firework_at_end(self):
        sounds = events("Ch[4:2],A1hf[4:2],B1/B2,,Cf")
        self.assertEqual(sounds["touch_Hold_riser"], [(0, 1.5)])
        self.assertEqual(sounds["touch"], [(1, None)])
        self.assertEqual(sounds["touch_hanabi"], [(1.5, 2), (2, None)])
        self.assertEqual(sounds["answer"], [(0, .5), (.5, 1), (1, 1.5), (1.5, 2), (2, None)])


class MovieAudioTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "歌曲 #1"
        self.sfx = self.root / "SFX"
        self.sfx.mkdir(parents=True)
        self.output = self.root / "mixed.wav"

    def mix(self, score, first, **options):
        song = parse_maidata_content(f"&first={first}\n&inote_4=3b,E\n&inote_5=(120){{4}}{score},E")
        duration = audio.prepare_audio(self.root / "track.mp3", song.charts[5].notes,
                                       song.first_offset, self.sfx, self.output, **options)
        rate, mixed = wavfile.read(self.output)
        self.assertEqual((rate, mixed.dtype, mixed.shape[1]), (RATE, np.int16, 2))
        self.assertEqual(duration, len(mixed) / RATE)
        return mixed

    @unittest.skipUnless(find_binary("ffmpeg"), "需要 FFmpeg")
    def test_full_track_keeps_both_channels_and_applies_first_only_to_sounds(self):
        track = np.tile(np.array([1000, -2000], dtype=np.int16), (RATE + 17, 1))
        wavfile.write(self.root / "track.mp3", RATE, track)
        for name in ("answer", "tap_perfect"):
            wavfile.write(self.sfx / (name + ".wav"), RATE, np.full(8, 1000, dtype=np.int16))
        mixed = self.mix("1/3", .25)
        self.assertEqual(len(mixed), len(track))
        np.testing.assert_array_equal(mixed[[0, RATE // 4 - 1, -1]], [[900, -1800]] * 3)
        # 双押只有一份 answer (0.8) 和 tap_perfect (0.45)。
        np.testing.assert_array_equal(mixed[RATE // 4], [2150, -550])
        self.assertEqual(list(self.root.glob("*.mp4")), [])

    def test_key_volume_scales_effects_only_and_zero_skips_loading_sounds(self):
        track = np.full((100, 2), 1000 / 32767, np.float32)
        with patch.object(audio, "_decode_track", side_effect=lambda _: track.copy()):
            with patch.object(audio, "_sound") as sound:
                silent = self.mix("1", 0., key_volume=0)
                sound.assert_not_called()
                np.testing.assert_array_equal(silent, np.full_like(silent, 900))
            for name in ("answer", "tap_perfect"):
                wavfile.write(self.sfx / (name + ".wav"), RATE, np.full(8, 1000, dtype=np.int16))
            for volume, effect in ((50, 625), (100, 1250), (200, 2500)):
                with self.subTest(volume=volume):
                    mixed = self.mix("1", 0., key_volume=volume)
                    np.testing.assert_array_equal(mixed[:8], silent[:8] + effect)
                    np.testing.assert_array_equal(mixed[8:], silent[8:])

    def test_negative_offset_and_riser_are_clipped_to_track_boundaries(self):
        for name in ("answer", "touch", "touch_Hold_riser"):
            rate = RATE // 2
            tone = np.full(rate, 1000 if name == "touch_Hold_riser" else 0, dtype=np.int16)
            wavfile.write(self.sfx / (name + ".wav"), rate, tone)
        with patch.object(audio, "_decode_track", return_value=np.zeros((RATE, 2), np.float32)):
            mixed = self.mix("Ch[4:1],,Ch[4:1]", -.25)
        self.assertEqual(len(mixed), RATE)
        self.assertAlmostEqual(int(mixed[0, 0]), 700, delta=2)
        self.assertEqual(np.count_nonzero(mixed[RATE // 4:3 * RATE // 4]), 0)
        self.assertGreater(mixed[-1, 1], 690)

    def test_loud_transients_do_not_wrap_or_change_the_stereo_balance(self):
        for name in ("answer", "tap_perfect"):
            wavfile.write(self.sfx / (name + ".wav"), RATE, np.array([[32000, -16000]], np.int16))
        with patch.object(audio, "_decode_track", return_value=np.zeros((RATE, 2), np.float32)):
            mixed = self.mix("1", 0)
        self.assertEqual(mixed[0, 0], 32767)
        self.assertAlmostEqual(int(mixed[0, 1]), -16384, delta=1)

    def test_preview_peak_does_not_turn_down_the_entire_song_or_modify_cached_samples(self):
        track = np.tile(np.array([.25, -.125], np.float32), (100, 1))
        for name in ("answer", "tap_perfect"):
            wavfile.write(self.sfx / (name + ".wav"), RATE, np.array([[32000, -16000]], np.int16))
        notes = parse_inote("(120){4}1,E", 120)[0]
        audio.preview_audio(track, notes, 0., self.sfx, self.output, 1.)
        _, mixed = wavfile.read(self.output)
        self.assertGreater(mixed[0, 0], 32000)
        self.assertAlmostEqual(int(mixed[0, 1]), -16384, delta=2)
        np.testing.assert_array_equal(mixed[1], [8192, -4096])
        np.testing.assert_array_equal(track[0], [.25, -.125])

    def test_missing_effect_does_not_silently_export_without_keys(self):
        with patch.object(audio, "_decode_track", return_value=np.zeros((RATE, 2), np.float32)):
            with self.assertRaisesRegex(FileNotFoundError, "键音"):
                self.mix("1", 0)
        self.assertFalse(self.output.exists())
