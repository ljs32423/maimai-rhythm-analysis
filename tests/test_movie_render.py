"""桌面逐帧导出的录制协议、原曲零点和帧顺序。"""
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from mra import movie_render as render
from mra.simai_parser import parse_inote


@pytest.mark.parametrize("fps", [24, 30, 59, 60, 119, 120])
def test_origin_uses_consensus_not_a_fixed_intro_or_first_readable_stamp(fps):
    zero = 5 * fps + 2
    samples = [(zero - 1, None), (zero, None), (zero + 1, 0.)]
    samples += [(zero + i, round(i * 1000 / fps, 1)) for i in range(2, 12)]
    assert render._origin(samples, fps) == zero
    with pytest.raises(RuntimeError, match="零点"):
        render._origin(samples[:4], fps)
    with pytest.raises(RuntimeError, match="零点"):
        render._origin([(i, 0.) for i in range(20)], fps)


def test_render_is_silent_and_extends_only_the_viewer_copy(tmp_path):
    song = tmp_path / "曲库 #1"
    output = tmp_path / "临时"
    song.mkdir()
    output.mkdir()
    fumen = "(120){4}1,E3, || E 是结束标记\n(180){8}1-4[8:1],2h[4:1],E"
    text = "&wholebpm=120\n&first=-0.25\n&inote_5=" + fumen
    (song / "maidata.txt").write_text(text, encoding="utf-8")
    (song / "track.mp3").touch()
    (song / "Cover.png").touch()
    (output / "temp.wav").touch()
    with patch.object(render, "ViewerSession") as factory:
        path = render.render_disc(song, 5, 1190, 119, work=output, bpm=120, tap_speed=8., progress=Mock())
    session = factory.return_value
    session.close.assert_called_once()
    settings, load, play = session.start_recording.call_args.args
    assert path == output / "temp.mp4"
    assert set(settings["VolumeSetting"].values()) == {0.}
    view = settings["ViewSetting"]
    assert (view["TapSpeed"], view["TouchSpeed"], view["OutputFps"]) == (8., 8., 119)
    assert load["TrackPath"] == str(song / "track.mp3")
    assert load["ImagePath"] == str(song / "Cover.png")
    assert play["MaidataPath"] == str(output)
    assert (play["Mode"], play["Offset"], play["Speed"]) == (2, -.25, 1.)
    notes = parse_inote(play["Fumen"], 120)[0]
    assert notes[:-1] == parse_inote(fumen.replace(" || E 是结束标记", ""), 120)[0]
    assert notes[-1].time_sec + play["Offset"] >= 16.
    assert (song / "maidata.txt").read_text(encoding="utf-8") == text


def test_stalled_or_exited_viewer_does_not_start_composing(tmp_path):
    session = Mock()
    session.alive.return_value = False
    with pytest.raises(RuntimeError, match="意外退出"):
        render._wait_for_video(session, tmp_path, 300, 60, Mock())
    session.alive.return_value = True
    with patch.object(render.time, "monotonic", side_effect=[1., 122.]), \
            pytest.raises(TimeoutError, match="停滞"):
        render._wait_for_video(session, tmp_path, 300, 60, Mock())


def test_sequential_frames_include_zero_and_cross_read_ahead_boundary(tmp_path):
    video = Mock()
    props = {cv2.CAP_PROP_FRAME_WIDTH: 1080, cv2.CAP_PROP_FRAME_HEIGHT: 1080,
             cv2.CAP_PROP_FPS: 60, cv2.CAP_PROP_FRAME_COUNT: 331}
    video.get.side_effect = props.get

    def images():
        for i in range(35):
            yield True, np.full((2, 2, 3), i, np.uint8)

    def stamp(image):
        frame = int(image[0, 0, 0]) - 5
        return frame * 1000 / 60 if frame > 0 else None

    with patch.object(cv2, "VideoCapture", return_value=video), patch.object(render, "_timestamp", stamp):
        video.read.side_effect = images()
        path = tmp_path / "圆盘.mp4"
        decoded = list(render.disc_frames(path, 30, 60))
        video.set.assert_called_once_with(cv2.CAP_PROP_POS_FRAMES, 296)
        assert [int(image[0, 0, 0]) for image in decoded] == list(range(5, 35))
        assert all(image.shape == (2, 2, 4) for image in decoded)
        video.read.side_effect = images()
        with pytest.raises(RuntimeError, match="提前结束"):
            next(render.disc_frames(path, 31, 60))
        with pytest.raises(RuntimeError, match="119 fps"):
            next(render.disc_frames(path, 30, 119))
        assert video.release.call_count == 3
