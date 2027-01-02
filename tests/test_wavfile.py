"""独立构造 WAV 字节，覆盖随包键音格式、变速与音轨写出。"""
from pathlib import Path
import struct
import tempfile
import unittest
import wave

import numpy as np

from mra import preview_audio, wavfile


def _chunk(tag, payload):
    return tag + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)


class WavTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "slide_break_start.wav"

    def _create(self, code, bits, channels, payload):
        stride = channels * bits // 8
        fmt = struct.pack("<HHIIHH", code, channels, 44100, 44100 * stride, stride, bits)
        self.path.write_bytes(_chunk(b"RIFF", b"WAVE" + _chunk(b"fmt ", fmt)
                                     + _chunk(b"LIST", b"odd") + _chunk(b"data", payload)))

    def test_float_break_effect_with_extra_metadata_and_noninteger_rate(self):
        source = np.zeros((441, 2), "<f4")
        source[147, :] = (.5, -.25)
        self._create(3, 32, 2, source.tobytes())
        rate, data = wavfile.read(self.path)
        self.assertEqual(rate, 44100)
        np.testing.assert_array_equal(data, source)
        mixed = preview_audio._sound(self.path)
        self.assertEqual(mixed.shape, (480, 2))
        self.assertEqual(mixed.dtype, np.float32)
        self.assertEqual(mixed[:, 0].argmax(), 160)
        np.testing.assert_allclose(mixed[:, 1], -.5 * mixed[:, 0])
        self.path.write_bytes(self.path.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            wavfile.read(self.path)

    def test_pcm_and_float_amplitudes_and_channels(self):
        for code, bits, raw in [(1, 8, bytes([64, 192])), (1, 16, struct.pack("<hh", -16384, 16384)),
                                (1, 24, bytes.fromhex("0000c0000040")),
                                (1, 32, struct.pack("<ii", -(1 << 30), 1 << 30)),
                                (3, 64, struct.pack("<dd", -.5, .5))]:
            with self.subTest(code=code, bits=bits):
                self._create(code, bits, 1, raw)
                _, data = wavfile.read(self.path)
                stereo = preview_audio._audio_as_float(data)
                np.testing.assert_array_equal(stereo, [[-.5, -.5], [.5, .5]])

    def test_pcm_write_can_be_read_by_standard_library(self):
        samples = np.array([[32767, -32768], [-10, 15]], dtype=np.int16)
        wavfile.write(self.path, 48000, samples)
        with wave.open(str(self.path), "rb") as audio:
            self.assertEqual(audio.getparams()[:4], (2, 2, 48000, 2))
            self.assertEqual(audio.readframes(2), struct.pack("<hhhh", 32767, -32768, -10, 15))

    def test_slow_playback_filters_out_content_above_nyquist(self):
        samples = np.ones((4801, 2), np.float32)
        samples[::2, 1] = -1
        reduced = preview_audio._resample(samples, 48000, 12000)
        self.assertEqual(reduced.shape, (1201, 2))
        np.testing.assert_allclose(reduced[20:-20, 0], 1, atol=.001)
        np.testing.assert_allclose(reduced[20:-20, 1], 0, atol=.001)
