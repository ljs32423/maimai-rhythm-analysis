"""用本地模拟的 v6 控制消息验证实时预览，不启动 Unity 或访问控制端口。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from mra import preview_audio, wavfile
from mra import viewer_protocol as rp
from mra.desktop import viewer_session


class PreviewConnectionTests(unittest.TestCase):
    def test_ping_while_idle_gets_masked_pong_before_next_message(self):
        ws = rp.SimpleWebSocket.__new__(rp.SimpleWebSocket)
        ws.sock = Mock()
        ws.sock.recv.side_effect = io.BytesIO(b"\x89\x03abc\x81\x02{}").read
        self.assertEqual(ws.recv_text(), "{}")
        frame = ws.sock.sendall.call_args.args[0]
        self.assertEqual(frame[:2], b"\x8a\x83")
        self.assertEqual(bytes(a ^ b for a, b in zip(frame[2:6], frame[6:])), b"abc")


class ViewerLaunchTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "只在 Windows 启动实时窗口")
    def test_preview_uses_vsynced_square_viewport(self):
        with patch.object(viewer_session.subprocess, "Popen") as launch:
            viewer_session._launch(Path("preview"))
        args = launch.call_args.args[0]
        self.assertEqual(args[args.index("-screen-width") + 1], "1080")
        self.assertEqual(args[args.index("-screen-height") + 1], "1080")
        self.assertEqual(args[args.index("-screen-quality") + 1], "High")


class ViewerSessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name).resolve()
        self.song(self.folder)
        sfx = self.folder / "SFX"
        sfx.mkdir()
        for name in ("answer", "tap_perfect"):
            wavfile.write(sfx / f"{name}.wav", 48000, np.full(48, 1000, np.int16))
        self.decode = self.stub(preview_audio, "_decode_track", np.zeros((96000, 2), np.float32))
        self.abort = threading.Event()
        self.process = Mock(pid=1234)
        self.process.poll.return_value = None
        self.messages = []
        self.replies = []
        self.ws = Mock()
        self.ws.send_text.side_effect = self.respond
        self.ws.recv_text.side_effect = lambda timeout: self.replies.pop(0)
        self.stub(viewer_session, "require_viewer", self.folder)
        self.busy = self.stub(rp, "majdatax_ws_ready", False)
        self.launch = self.stub(viewer_session, "_launch", self.process)
        self.locate = self.stub(viewer_session, "locate_viewer", 45)
        self.stamp = self.stub(viewer_session, "paused_timestamp", None)
        self.read_ms = self.stub(viewer_session, "clock_ms", None)
        self.connect = self.stub(rp, "SimpleWebSocket", self.ws)
        self.warn = Mock()
        self.session = viewer_session.ViewerSession(self.abort, warn=self.warn)
        self.addCleanup(self.session.close)

    def stub(self, module, name, value):
        patcher = patch.object(module, name, return_value=value)
        self.addCleanup(patcher.stop)
        return patcher.start()

    @staticmethod
    def song(folder):
        (folder / "track.mp3").touch()
        (folder / "Cover.jpg").touch()
        (folder / "maidata.txt").write_text(
            "&first=0.123\n&lv_5=13+\n&inote_5=(120){4}1,2,3,E\n&inote_6=(120){4}4,5,E\n",
            encoding="utf-8",
        )

    def respond(self, text):
        message = json.loads(text)
        kind = message["requestType"]
        self.messages.append((kind, message["requestData"]))
        reply = (200, 206, 201, 204, 202, 205, 200)[kind]
        state = (0, 1, 3, 4, 3, 1, 3)[kind]
        self.replies.append('{"responseType":203}')
        self.replies.append(json.dumps({
            "responseType": reply, "responseData": {"State": state, "Timeline": 0},
        }))

    def test_start_retries_then_releases_own_process_once(self):
        self.locate.side_effect = [0, 45]
        self.connect.side_effect = [ConnectionRefusedError(), self.ws]
        self.assertEqual(self.session.start(), 45)
        self.assertEqual(self.locate.call_args_list, [call(1234), call(1234)])
        self.assertTrue(self.session.alive())
        self.session.close()
        self.session.close()
        self.ws.close.assert_called_once()
        self.process.terminate.assert_called_once()
        self.assertFalse(self.session.alive())

    def test_busy_port_leaves_existing_viewer_alone(self):
        self.busy.return_value = True
        with self.assertRaisesRegex(RuntimeError, "8083.*占用"):
            self.session.start()
        self.launch.assert_not_called()
        self.connect.assert_not_called()
        self.process.terminate.assert_not_called()

    def test_slow_disk_can_delay_control_readiness_after_window_appears(self):
        self.connect.side_effect = [TimeoutError(), self.ws]
        with patch.object(viewer_session.time, "monotonic", side_effect=[0, 12, 12, 39]), \
                patch.object(self.abort, "wait"), patch.object(self.session, "_notify") as notice:
            self.assertEqual(self.session.start(), 45)
            notice.assert_called_once()
        self.launch.assert_called_once()

    def test_stalled_viewer_has_a_bounded_deadline_and_diagnostic(self):
        self.connect.side_effect = TimeoutError()
        with patch.object(viewer_session.time, "monotonic", side_effect=[0, 11, 11, 91]), \
                patch.object(self.abort, "wait"), patch.object(self.session, "_notify"):
            with self.assertRaisesRegex(TimeoutError, "8083"):
                self.session.start()
        self.process.terminate.assert_called_once()

    def test_cancel_during_start_cleans_up(self):
        def connect(*args, **kwargs):
            self.abort.set()
            return self.ws

        self.connect.side_effect = connect
        with self.assertRaises(InterruptedError):
            self.session.start()
        self.ws.close.assert_called_once()
        self.process.terminate.assert_called_once()
        self.assertFalse(self.session.alive())

    def test_early_exit_is_reported_without_killing_process(self):
        self.process.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "启动时退出"):
            self.session.start()
        self.process.terminate.assert_not_called()
        self.connect.assert_not_called()

    def test_play_ack_without_playing_state_is_an_error(self):
        def empty_chart(text):
            self.respond(text)
            if self.messages[-1][0] == 2:
                self.replies[-1] = '{"responseType":201,"responseData":{"State":1}}'

        self.session.start()
        self.ws.send_text.side_effect = empty_chart
        with self.assertRaisesRegex(RuntimeError, "未能播放"):
            self.session.play(self.folder, 5, 0, 1, 7, 1, True, True)
        self.assertEqual([kind for kind, _ in self.messages], [0, 1, 2])

    def test_play_uses_audio_seconds_and_reuses_media_on_seek(self):
        self.session.start()
        with patch.object(viewer_session.time, "perf_counter", return_value=41.5):
            anchor = self.session.play(self.folder, 5, 1520, 0.8, 6, 0.5, True, False)
        self.assertEqual(anchor.at(41.5), 1520)
        self.assertAlmostEqual(anchor.at(42.54), 2320)
        self.stamp.assert_not_called()
        self.assertEqual([kind for kind, _ in self.messages], [0, 1, 2])
        setting, assets, play = [data for _, data in self.messages]
        self.assertEqual(setting["ViewSetting"]["TapSpeed"], 6)
        self.assertEqual(setting["ViewSetting"]["TouchSpeed"], 6)
        self.assertEqual(setting["VolumeSetting"]["Track"], 0.5)
        self.assertTrue(all(v == 0 for k, v in setting["VolumeSetting"].items() if k != "Track"))
        track = Path(assets["TrackPath"])
        self.assertNotEqual(track.parent, self.folder)
        self.assertTrue(track.is_file())
        self.assertEqual(assets["ImagePath"], str(self.folder / "Cover.jpg"))
        self.assertIsNone(assets["VideoPath"])
        self.assertEqual(play["Mode"], 0)
        self.assertEqual(play["StartAt"], 1.52)
        self.assertEqual(play["Offset"], 0.123)
        self.assertEqual(play["Speed"], 0.8)
        self.assertEqual(play["Difficulty"], 4)
        self.assertEqual(play["MaidataPath"], str(self.folder))

        self.messages.clear()
        self.session.play(self.folder, 5, 0, .8, 7, 0.5, True, False)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 2])
        self.messages.clear()
        self.session.play(self.folder, 6, 0, 1.0, 7, 0.5, True, False)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 1, 2])
        self.assertNotEqual(self.messages[2][1]["TrackPath"], str(track))
        if sys.platform == "win32":
            self.assertFalse(track.exists())
            self.assertTrue(Path(self.messages[2][1]["TrackPath"]).is_file())
        self.assertEqual(self.messages[-1][1]["Difficulty"], 5)
        self.decode.assert_called_once_with(self.folder / "track.mp3")
        self.session.stop()
        self.session.stop()
        self.session.play(self.folder, 5, 2000, 1.0, 7, 0.5, True, False)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 1, 2] * 2)
        self.session.close()
        self.assertFalse(track.parent.exists())

    def test_key_onsets_stay_on_song_samples_across_rates_seeks_and_toggles(self):
        self.session.start()
        track = self.decode.return_value
        pulses = np.array([5904, 29904, 53904])  # &first=0.123 秒，120 BPM
        track[pulses, 0] = .1
        for rate in (1., .5, 2., .25, 1.25):
            self.session.play(self.folder, 5, 900, rate, 7, .5, True, True)
            mixed = self.session._loaded["TrackPath"]
            offset = self.session._setting["ViewSetting"]["GlobalAudioOffset"]
            self.assertAlmostEqual((1 / 60 + offset) / rate, 1 / 60)
            hz, samples = wavfile.read(mixed)
            self.assertEqual(hz, 48000)
            for at in pulses:
                self.assertGreater(samples[at, 0] - samples[at, 1], 3200)
                self.assertGreater(samples[at, 1], 500)
                self.assertEqual(samples[at - 1, 1], 0)
                self.assertEqual(np.count_nonzero(samples[at:at + 128, 1]), round(48 * rate))
            self.session.resume()
            self.assertEqual(self.messages[-2][1]["VolumeSetting"]["Answer"], 0)
            self.session.play(self.folder, 5, 900, rate, 7, .5, False, False)
            self.assertEqual(self.session._loaded["TrackPath"], str(self.folder / "track.mp3"))
            self.assertEqual(self.messages[-3][1]["VolumeSetting"]["Tap"], 0)
        self.decode.assert_called_once()
        self.assertFalse(track[:, 1].any())

    def test_mix_failure_keeps_original_track_and_native_sounds(self):
        self.session.start()
        self.decode.side_effect = FileNotFoundError("ffmpeg")
        self.session.play(self.folder, 5, 900, 1, 7, .5, True, False)
        self.assertEqual(self.session._loaded["TrackPath"], str(self.folder / "track.mp3"))
        self.assertGreater(self.messages[0][1]["VolumeSetting"]["Tap"], 0)
        self.warn.assert_called_once()
        self.assertIn("实时键音", self.warn.call_args.args[0])

    def test_paused_seek_and_song_change_stay_silent_until_resume(self):
        self.session.start()
        self.session.play(self.folder, 5, 20, 1, 7, 0.5, True, False)
        self.session.pause()
        other = self.folder / "下一首"
        other.mkdir()
        self.song(other)
        self.messages.clear()
        self.session.play(other, 5, 120, 1, 7, 0.5, True, True)
        self.session.audio(0.7)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 1, 2, 3])
        self.assertFalse(any(self.messages[1][1]["VolumeSetting"].values()))
        self.session.resume()
        self.assertEqual([k for k, _ in self.messages[-2:]], [0, 4])
        mix = self.messages[-2][1]["VolumeSetting"]
        self.assertEqual(mix["Track"], 0.7)
        self.assertTrue(all(v == 0 for k, v in mix.items() if k != "Track"))

    def test_repeated_pauses_lock_to_viewer_instead_of_accumulating_delay(self):
        self.session.start()
        self.session.play(self.folder, 5, 18000, 1, 7, 0.5, False, True)
        self.stamp.assert_not_called()
        for i in range(12):
            now = 11.0 + i
            self.read_ms.return_value = 18000 + (i + 1) * 384.5
            with patch.object(viewer_session.time, "perf_counter", side_effect=[now, now + .43]):
                playing = self.session.resume()
                paused = self.session.pause()
            self.assertAlmostEqual(playing.at(now + .02), 18000 + i * 384.5)
            self.assertEqual(paused.at(now + 2), self.read_ms.return_value)
            self.stamp.assert_called_with(45, 1234)

    def test_heartbeat_ignores_zero_timeline_and_keeps_pause_available(self):
        self.session.start()
        with patch.object(viewer_session.time, "perf_counter", side_effect=[1., 11.04]):
            self.session.play(self.folder, 5, 1200, 1, 7, 0.5, True, False)
            self.session.keep_alive()
            self.session.keep_alive()
            self.stamp.assert_not_called()
            paused = self.session.pause()
        self.assertEqual([kind for kind, _ in self.messages], [0, 1, 2, 6, 6, 3, 0])
        self.assertAlmostEqual(paused.ms, 11200.)

    def test_heartbeat_smooths_only_confirmed_drift_in_real_time(self):
        self.session.start()
        for rate in (.25, 1., 2.):
            for drift in (-80, 35):
                with self.subTest(rate=rate, drift=drift):
                    with patch.object(viewer_session.time, "perf_counter", return_value=1.):
                        original = self.session.play(self.folder, 5, 18000, rate, 7, .5, False, False)
                    for now in (1.4, 1.8):
                        self.read_ms.return_value = original.at(now) + drift * rate
                        with patch.object(viewer_session.time, "perf_counter", return_value=now):
                            updated = self.session.keep_alive(calibrate=True)
                        if now == 1.4:
                            self.assertIsNone(updated)
                    self.assertEqual(updated.at(1.8), original.at(1.8))
                    self.assertGreater(updated.at(1.81), updated.at(1.8))
                    self.assertAlmostEqual(updated.at(2.8), original.at(2.8) + drift * rate)

    def test_stale_slow_or_unconfirmed_clock_reading_never_moves_strip(self):
        self.session.start()
        with patch.object(viewer_session.time, "perf_counter", return_value=1.):
            original = self.session.play(self.folder, 5, 18000, 1, 7, .5, False, False)
        for now, drift, cost in [(1.4, 40, .012), (1.8, -3, .01),
                                 (6., -5000, .01), (11., -100, .2), (16., -100, .01)]:
            self.read_ms.return_value = original.at(now) + drift
            with patch.object(viewer_session.time, "perf_counter", side_effect=[now, now + cost]):
                self.assertIsNone(self.session.keep_alive(calibrate=True))
        self.assertIs(self.session._clock, original)

    def test_failed_capture_uses_local_time_without_stopping_preview(self):
        self.session.start()
        self.stamp.side_effect = OSError("无法读取窗口")
        with patch.object(viewer_session.time, "perf_counter", side_effect=[1., 1.54]):
            self.session.play(self.folder, 5, 1500, .5, 7, 0.5, True, False)
            paused = self.session.pause()
        self.assertAlmostEqual(paused.at(5), 1750.)
        self.assertTrue(self.session.alive())

    def test_volume_reapplied_to_track_and_key_sounds(self):
        self.session.start()
        with patch.object(viewer_session.time, "perf_counter", return_value=0.5):
            self.session.play(self.folder, 5, 120, 1, 7, 0.5, True, False)
        self.messages.clear()
        self.assertIsNone(self.session.audio(0.5))
        self.stamp.assert_not_called()
        self.assertFalse(self.messages)
        self.read_ms.return_value = 575.4
        frozen = []
        with patch.object(viewer_session.time, "perf_counter", side_effect=[1.0, 1.025]):
            clock = self.session.audio(0, on_pause=frozen.append)
        self.assertAlmostEqual(frozen[0].at(2.), 580.)
        self.assertAlmostEqual(clock.at(1.035), 575.4)
        self.assertAlmostEqual(clock.at(1.165), 675.4)
        self.assertEqual([k for k, _ in self.messages], [3, 0, 4])
        self.assertFalse(any(self.messages[-2][1]["VolumeSetting"].values()))
