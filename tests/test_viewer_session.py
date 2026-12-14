"""用本地模拟的 v6 控制消息验证实时预览，不启动 Unity 或访问控制端口。"""
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

from mra import render_preview as rp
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
        self.session = viewer_session.ViewerSession(self.abort)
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
        self.assertGreater(setting["VolumeSetting"]["Tap"], 0)
        self.assertEqual(assets["TrackPath"], str(self.folder / "track.mp3"))
        self.assertEqual(assets["ImagePath"], str(self.folder / "Cover.jpg"))
        self.assertIsNone(assets["VideoPath"])
        self.assertEqual(play["Mode"], 0)
        self.assertEqual(play["StartAt"], 1.52)
        self.assertEqual(play["Offset"], 0.123)
        self.assertEqual(play["Speed"], 0.8)
        self.assertEqual(play["Difficulty"], 4)
        self.assertEqual(play["MaidataPath"], str(self.folder))

        self.messages.clear()
        self.session.play(self.folder, 6, 0, 1.0, 7, 0.5, True, False)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 2])
        self.assertEqual(self.messages[-1][1]["Difficulty"], 5)
        self.session.stop()
        self.session.stop()
        self.session.play(self.folder, 5, 2000, 1.0, 7, 0.5, True, False)
        self.assertEqual([k for k, _ in self.messages], [5, 0, 2] * 2)

    def test_paused_seek_and_song_change_stay_silent_until_resume(self):
        self.session.start()
        self.session.play(self.folder, 5, 20, 1, 7, 0.5, True, False)
        self.session.pause()
        other = self.folder / "下一首"
        other.mkdir()
        self.song(other)
        self.messages.clear()
        self.session.play(other, 5, 120, 1, 7, 0.5, True, True)
        self.session.audio(0.7, False)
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
            paused = self.session.pause()
        self.assertEqual([kind for kind, _ in self.messages], [0, 1, 2, 6, 6, 3, 0])
        self.assertAlmostEqual(paused.ms, 11200.)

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
            self.session.play(self.folder, 5, 120, 1, 7, 0.5, False, False)
        self.messages.clear()
        self.assertIsNone(self.session.audio(0.5, True))
        self.stamp.assert_not_called()
        self.assertEqual([k for k, _ in self.messages], [0])
        self.assertGreater(self.messages[0][1]["VolumeSetting"]["Tap"], 0)
        self.read_ms.return_value = 575.4
        frozen = []
        with patch.object(viewer_session.time, "perf_counter", side_effect=[1.0, 1.025]):
            clock = self.session.audio(0, True, on_pause=frozen.append)
        self.assertAlmostEqual(frozen[0].at(2.), 580.)
        self.assertAlmostEqual(clock.at(1.035), 575.4)
        self.assertAlmostEqual(clock.at(1.165), 675.4)
        self.assertEqual([k for k, _ in self.messages[1:]], [3, 0, 4])
        self.assertFalse(any(self.messages[-2][1]["VolumeSetting"].values()))
