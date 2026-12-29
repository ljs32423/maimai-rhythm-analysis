"""只在隔离目录测试占用、异常退出和旧预览音轨回收。"""
import os
from pathlib import Path
import time
import wave

import pytest

from mra.desktop import preview_temp as preview


@pytest.fixture
def locations(tmp_path, monkeypatch):
    roots = [tmp_path / "预览", tmp_path / "后备"]
    monkeypatch.setattr(preview, "_locations", lambda: iter(roots))
    return roots


def test_preview_uses_fallback_and_only_removes_own_files(locations):
    locations[0].write_bytes(b"existing file")
    work = preview.PreviewDirectory()
    path = Path(work.name)
    assert path.parent == locations[1]
    (path / "a.wav").write_bytes(b"partial")
    (path / "b.wav").touch()
    work.cleanup()
    assert not path.exists()
    assert locations[0].read_bytes() == b"existing file"


@pytest.mark.skipif(os.name != "nt", reason="依赖 Windows 文件共享语义")
def test_active_preview_and_open_audio_survive_another_launch(locations):
    work = preview.PreviewDirectory()
    path = Path(work.name)
    track = path / "a.wav"
    track.write_bytes(b"partial")
    try:
        preview.clear_stale_previews()
        assert track.exists()
        with track.open("rb"):
            work._lease.close()  # 模拟主进程已退出，播放器仍在读取音轨。
            preview.clear_stale_previews()
            assert track.exists()
        preview.clear_stale_previews()
        assert not path.exists()
    finally:
        work.cleanup()


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 扫描旧混音")
def test_legacy_cleanup_requires_age_exact_layout_and_a_valid_mix(locations):
    def folder(suffix, *, age=2 * 86400, rate=48000, extra=False):
        path = locations[0] / ("mra-preview-" + suffix)
        path.mkdir(parents=True)
        track = path / "a.wav"
        with wave.open(str(track), "wb") as output:
            output.setparams((2, 2, rate, 0, "NONE", ""))
            output.writeframes(bytes(40))
        if extra:
            (path / "maidata.txt").write_text("keep")
        stamp = time.time() - age
        for item in [track, path]:
            os.utime(item, (stamp, stamp))
        return path

    stale = folder("abcde_12")
    locked = folder("oldabcde")
    keep = [folder("my-recordings"), folder("recent00", age=3),
            folder("unknown0", rate=44100), folder("data____", extra=True)]
    work = preview.PreviewDirectory()
    keep.append(Path(work.name))
    (keep[-1] / "config.json").touch()
    work.cleanup()
    with (locked / "a.wav").open("rb"):
        preview.clear_stale_previews()
        assert not stale.exists() and locked.exists()
    preview.clear_stale_previews()
    assert not locked.exists()
    assert all(path.exists() for path in keep)
    assert (keep[-1] / "config.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="只在 Windows 扫描预览目录")
def test_preview_never_follows_a_link(locations):
    work = preview.PreviewDirectory()
    path = Path(work.name)
    outside = locations[0] / "original"
    outside.write_bytes(b"keep")
    os.link(outside, path / "a.wav")
    work.cleanup()
    preview.clear_stale_previews()
    assert (path / "a.wav").samefile(outside)
