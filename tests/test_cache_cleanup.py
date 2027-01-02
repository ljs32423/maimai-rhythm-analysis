"""只在隔离目录中运行定期清理，验证文件归属、过期时间和 Windows 占用保护。"""
import json
import os
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

from mra.desktop import cache_cleanup as cleanup
from mra.desktop import preview_temp
from mra.song_store import _SongCatalogIndex


def _age(path: Path, days: int):
    stamp = time.time() - days * 86400
    os.utime(path, (stamp, stamp))
    return path


def _run_once(catalog, qml):
    stop = Mock()
    stop.is_set.return_value = False
    stop.wait.return_value = True
    cleanup._run(stop, catalog, qml)
    stop.wait.assert_called_once_with(1800)


def test_regular_sweeps_do_not_overlap_and_stop_on_exit(tmp_path, monkeypatch):
    stop = Mock()
    stop.is_set.return_value = False
    stop.wait.side_effect = [False, False, True]
    sweep = Mock()
    monkeypatch.setattr(cleanup, "clear_stale_previews", sweep)
    cleanup._run(stop, tmp_path / "current.json", None)
    assert sweep.call_count == stop.wait.call_count == 3
    assert all(c.args == (30 * 60,) for c in stop.wait.call_args_list)
    stop.is_set.return_value = True
    cleanup._run(stop, tmp_path / "current.json", None)
    assert sweep.call_count == 3


@pytest.mark.skipif(os.name != "nt", reason="使用 Windows 独占读取检查")
def test_expiry_only_removes_known_idle_files(tmp_path, monkeypatch):
    monkeypatch.setattr(preview_temp, "_locations", lambda: iter([tmp_path]))
    qml = tmp_path / "qmlcache"
    qml.mkdir()

    def compiled(key, days=8, content=b"qv4cdata-compiled"):
        file = qml / (key * 40 + ".qmlc")
        file.write_bytes(content)
        return _age(file, days)

    def catalog(key, days=31):
        index = _SongCatalogIndex(tmp_path / key)
        index.cache_path = tmp_path / index.cache_path.name
        index._save_persistent([{"id": "test"}], 66)
        return _age(index.cache_path, days)

    stale, busy = compiled("a"), compiled("b")
    linked = compiled("c")
    os.link(linked, tmp_path / "keep")
    old, current = catalog("旧曲库"), catalog("当前曲库")
    wrong = catalog("名字不符")
    wrong.write_bytes(old.read_bytes())
    bad = catalog("坏缓存")
    bad.write_bytes(b"{")
    extra = catalog("含有其他内容")
    extra.write_text(json.dumps({**json.loads(extra.read_text()), "notes": "keep"}))
    keep = [compiled("e", 6), compiled("f", content=b"mine"), compiled("z"), linked,
            current, catalog("最近使用", 28), _age(wrong, 31), _age(bad, 31), _age(extra, 31)]
    for name in ("config.json", "maidata.txt", "track.mp3", "bookmarks.json", "out.mp4"):
        item = tmp_path / name
        item.write_bytes(b"keep")
        keep.append(_age(item, 100))
    with busy.open("rb"):
        _run_once(current, qml)
        assert busy.exists() and not stale.exists() and not old.exists()
    _run_once(current, qml)
    assert not busy.exists() and all(p.is_file() for p in keep)


@pytest.mark.skipif(os.name != "nt", reason="使用 Windows 独占读取检查")
def test_only_released_previous_mix_can_be_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(preview_temp, "_locations", lambda: iter([tmp_path]))
    lease = preview_temp.PreviewDirectory()
    folder = Path(lease.name)
    previous, current = folder / "a.wav", folder / "b.wav"
    try:
        previous.write_bytes(b"previous")
        current.write_bytes(b"current")
        with previous.open("rb"):
            lease.discard_previous_mix(current)
            assert previous.exists()
        lease.discard_previous_mix(tmp_path / "b.wav")
        assert previous.exists()
        lease.discard_previous_mix(current)
        assert not previous.exists() and current.read_bytes() == b"current"
    finally:
        lease.cleanup()
