"""Windows 桌面预览和视频导出共用的 MajdataViewX。完整包只读本地文件。"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from typing import Callable
import urllib.request
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "6.0.0"
VIEWER = Path("majdataviewx") / VERSION
URL = f"https://github.com/re-poem/MajdataViewX/releases/download/v{VERSION}/MajdataX-v{VERSION}-hotfix.zip"
SHA256 = "e32f77502ba0ca348d8db9cfd2b0c39308ceae0106c006c1d38c80088aab95a1"
# 官方 ZIP 同时包含独立编辑器。只带播放器，防止 Unity 连带打开编辑器。
COMPONENTS = (
    "MajdataView.exe", "UnityPlayer.dll", "GameAssembly.dll", "baselib.dll",
    "UnityCrashHandler64.exe", "MajdataView_Data", "Skin", "SFX",
)
REQUIRED = (
    "MajdataView.exe", "UnityPlayer.dll", "GameAssembly.dll",
    "MajdataView_Data/globalgamemanagers", "MajdataView_Data/il2cpp_data/Metadata/global-metadata.dat",
    "MajdataView_Data/Plugins/x86_64/bass.dll", "MajdataView_Data/StreamingAssets/ffmpeg.exe",
    "Skin/tap.png", "SFX/tap_perfect.wav",
)


def check_viewer(home: Path) -> Path:
    for name in REQUIRED:
        path = home / name
        if not path.is_file() or not path.stat().st_size:
            raise FileNotFoundError(f"MajdataViewX 缺少 {name}，请重新完整解压 Windows x64 完整包。")
    return home


def _archive(tools: Path, work: Path, notify, check_abort, offline: bool) -> Path:
    cache = tools / "downloads" / f"MajdataViewX-{VERSION}.zip"
    if cache.is_file():
        with cache.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == SHA256:
                return cache
    if offline:
        raise FileNotFoundError(f"未找到可用的 MajdataViewX 离线安装包 {cache}")
    archive = work / "viewer.zip"
    notify("首次使用，正在下载 MajdataViewX…")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(URL, timeout=12) as response, archive.open("wb") as target:
            while chunk := response.read(1024 * 1024):
                check_abort()
                digest.update(chunk)
                target.write(chunk)
                notify(f"正在下载 MajdataViewX… {target.tell() // (1024 * 1024)} MB")
    except InterruptedError:
        raise
    except OSError as exc:
        raise RuntimeError(f"无法准备 MajdataViewX，请检查网络后重试，或使用离线完整包。{exc}") from exc
    if digest.hexdigest() != SHA256:
        raise ValueError("MajdataViewX 下载校验失败，请重试或使用离线完整包。")
    return archive


def _copy_player(source: Path, target: Path, copy_file=shutil.copy2):
    target.mkdir()
    for name in COMPONENTS:
        path = source / name
        if path.is_dir():
            shutil.copytree(path, target / name, copy_function=copy_file)
        elif path.is_file():
            copy_file(path, target / name)
    check_viewer(target)


def _link_or_copy(source, target):
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def prepare_source(tools: Path, notify: Callable[[str], None] = print,
                   check_abort: Callable[[], None] = lambda: None, *, offline=False) -> Path:
    """新克隆首次使用时准备播放器，保留开发者已经解压的原版编辑器。"""
    original = tools / VIEWER
    has_editor = (original / "MajdataEdit-Neo.exe").is_file()
    home = original.with_name(f"{VERSION}-player") if has_editor else original
    if home.exists():
        return check_viewer(home)
    check_abort()
    home.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".prepare-") as tmp:
        work = Path(tmp)
        staged = work / "player"
        if has_editor:
            _copy_player(original, staged, _link_or_copy)
        else:
            archive = _archive(tools, work, notify, check_abort, offline)
            notify("正在准备 MajdataViewX…")
            with ZipFile(archive) as package:
                for item in package.infolist():
                    check_abort()
                    if item.filename.partition("/")[0] in COMPONENTS:
                        package.extract(item, staged)
            check_viewer(staged)
        check_abort()
        try:
            staged.rename(home)
        except FileExistsError:
            # 另一个启动进程已经准备完毕。
            check_viewer(home)
    notify("")
    return home


def require_viewer(notify: Callable[[str], None] = print,
                   check_abort: Callable[[], None] = lambda: None) -> Path:
    if os.name != "nt":
        raise RuntimeError("MajdataViewX 实时预览需要 Windows。")
    bundle = ROOT.parent / "required-programs"
    if bundle.is_dir():
        return check_viewer(bundle / ".tools" / VIEWER)
    if override := os.environ.get("MAJDATA_HOME"):
        return check_viewer(Path(override).expanduser().resolve())
    return prepare_source(ROOT / ".tools", notify, check_abort)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="准备 Windows 版 MajdataViewX")
    parser.add_argument("--stage", type=Path, help="发行包运行时目录")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    source = prepare_source(ROOT / ".tools", offline=args.offline)
    if args.stage:
        destination = args.stage / VIEWER
        destination.parent.mkdir(parents=True, exist_ok=True)
        _copy_player(source, destination)
    print(f"MajdataViewX {VERSION} ready")
