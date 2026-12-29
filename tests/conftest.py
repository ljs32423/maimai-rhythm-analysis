"""把测试播放记录、临时曲库索引和封面缩略图放进 pytest 管理的目录。"""
import tempfile

import pytest


@pytest.fixture(autouse=True)
def isolate_app_data(tmp_path_factory, monkeypatch):
    base = tmp_path_factory.getbasetemp()
    monkeypatch.setenv("MRA_PROFILE_DIR", str(base / "profiles"))
    monkeypatch.setattr(tempfile, "tempdir", str(base))
