"""不把离屏回归测试的播放记录写入用户配置目录。"""
import pytest


@pytest.fixture(autouse=True)
def isolate_profile(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("MRA_PROFILE_DIR", str(tmp_path_factory.getbasetemp() / "profiles"))
