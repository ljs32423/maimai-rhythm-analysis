"""用微型 ZIP 编译并运行真正的 Windows 单文件启动器，不接触日常缓存和配置。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "nt" or not shutil.which("pwsh"), reason="需要 Windows 和 pwsh")


@pytest.fixture(scope="module")
def launchers(tmp_path_factory):
    directory = tmp_path_factory.mktemp("launcher")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = directory / "Stub.cs"
    source.write_text(r"""
using System;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Threading;
class Stub {
    static int Main() {
        string wait = Environment.GetEnvironmentVariable("MRA_TEST_HOLD");
        using (File.OpenRead(".ready")) {
            if (Environment.GetEnvironmentVariable("MRA_TEST_FAIL") != null) return 42;
            string signal = Environment.GetEnvironmentVariable("MRA_START_SIGNAL");
            if (signal != null)
                using (var map = MemoryMappedFile.OpenExisting(signal))
                using (var view = map.CreateViewAccessor()) view.Write(0, (byte)1);
            if (wait != null) {
                File.WriteAllText(wait + ".path", Directory.GetCurrentDirectory());
                for (int n = 0; n < 1200 && File.Exists(wait); n++) Thread.Sleep(100);
            }
        }
        return 0;
    }
}
""", encoding="utf-8")
    exe = directory / "Stub.exe"
    subprocess.run([compiler, "/nologo", "/target:winexe", f"/out:{exe}", source], check=True)
    files = {
        "app/节奏分析桌面版.exe": exe.read_bytes(),
        "app/mra/desktop/__main__.py": b"print(1)",
        "app/mra/desktop/qml/Main.qml": b"Item {}",
        "required-programs/qml/QtQuick/qtquick2plugin.dll": b"qml",
        "required-programs/.tools/python/3.12.10/python.exe": b"python",
        "required-programs/.tools/python/3.12.10/python312.dll": b"dll",
        "required-programs/.tools/python/3.12.10/Lib/site-packages/sitecustomize.py": b"site",
        "required-programs/.tools/majdataviewx/6.0.0/MajdataView.exe": b"viewer",
        "required-programs/.tools/majdataviewx/6.0.0/UnityPlayer.dll": b"unity",
        "required-programs/.tools/majdataviewx/6.0.0/GameAssembly.dll": b"assembly",
        "required-programs/.tools/majdataviewx/6.0.0/MajdataView_Data/StreamingAssets/ffmpeg.exe": b"ffmpeg",
    }
    result = []
    for n in range(3):
        version = "v1.0.0" if n < 2 else "v1.0.1"
        name = f"maimai-rhythm-analysis-{version}-windows-x64"
        archive = directory / (name + ".zip")
        with ZipFile(archive, "w") as package:
            package.writestr(name + "/VERSION", version)
            package.writestr(name + "/app/README.md", str(n))
            if n == 2:
                files["required-programs/.tools/python/3.12.10/python.exe"] = b"PYTHON"
            for path in sorted(files, reverse=bool(n)):
                package.writestr(name + "/" + path, files[path])
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        Path(str(archive) + ".sha256").write_text(digest, encoding="ascii")
        subprocess.run(["pwsh", "-NoProfile", "-File", ROOT / "tools/build_single_exe.ps1",
                        "-Version", version, "-OutputDirectory", directory], check=True, timeout=120)
        assert not list(directory.glob(".s-*"))
        result.append((directory / "节奏分析.exe").rename(directory / f"{n}.exe"))
    return result


@pytest.fixture
def cache(tmp_path, monkeypatch):
    target = tmp_path / "运行目录"
    config = tmp_path / "config.json"
    config.write_bytes(b"unchanged")
    monkeypatch.setenv("MRA_CACHE_DIR", str(target))
    monkeypatch.setenv("MRA_CONFIG", str(config))
    yield target
    assert config.read_bytes() == b"unchanged"


def run(path):
    subprocess.run([path, "--smoke-test"], check=True, timeout=60)


def setup(exe, tmp_path, target=None, mode="install"):
    """加载真实安装窗口，驱动按钮和消息循环。配置与快捷方式均落在测试目录。"""
    desktop = tmp_path / "desktop"
    desktop.mkdir(exist_ok=True)
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Xaml
$flags = [Reflection.BindingFlags]'Instance, Public, NonPublic'
$asm = [Reflection.Assembly]::LoadFrom($env:SETUP_EXE)
$model = [Activator]::CreateInstance($asm.GetType('Installation'), $flags, $null,
                                    @($env:SETUP_HOME, $env:SETUP_DESKTOP), $null)
$page = [Activator]::CreateInstance($asm.GetType('Setup'), $flags, $null, @($model), $null)
$window = $page.GetType().GetField('Window', $flags).GetValue($page)
$button = $window.FindName('Primary')
$folder = $window.FindName('Folder')
$check = $window.FindName('Shortcut')
$info = @{suggested=$folder.Text; shortcut=$check.IsChecked}
foreach ($bad in @('relative', 'C:\', 'C:\a\..\b', 'C:\nul', 'C:\a:b', ('C:\' + 'a'*260))) {
    $folder.Text = $bad
    if ($button.IsEnabled -or !$window.FindName('Error').Text) { throw "Accepted $bad" }
}
$folder.Text = if ($env:SETUP_FOLDER) { $env:SETUP_FOLDER } else { $info.suggested }
$info.enabled = $button.IsEnabled
$info.space = $window.FindName('Space').Text
if ($env:SETUP_MODE -ne 'check' -and $button.IsEnabled) {
    $check.IsChecked = $env:SETUP_MODE -ne 'plain'
    $frame = [Windows.Threading.DispatcherFrame]::new()
    $timer = [Windows.Threading.DispatcherTimer]::new()
    $timer.Interval = [TimeSpan]::FromMilliseconds(20)
    $timer.Add_Tick({
        if ($null -eq $page.GetType().GetField('active', $flags).GetValue($page)) {
            $frame.Continue = $false
        }
    })
    $window.Dispatcher.Invoke([Action]{
        if ($env:SETUP_MODE -eq 'cancel') {
            $gate = $asm.GetType('Cache').GetMethod('Gate').Invoke($null, @($true))
            [void]$gate.WaitOne()
        }
        try {
            $button.RaiseEvent([Windows.RoutedEventArgs]::new([Windows.Controls.Button]::ClickEvent))
            if ($env:SETUP_MODE -eq 'cancel') { $window.Close() }
        } finally {
            if ($gate) { $gate.ReleaseMutex(); $gate.Dispose() }
        }
    })
    $timer.Start()
    [Windows.Threading.Dispatcher]::PushFrame($frame)
    $timer.Stop()
}
$info.error = $window.FindName('Error').Text
$info.done = $window.FindName('OpenFolder').Visibility.ToString() -eq 'Visible'
$info.progress = $window.FindName('Percent').Text
$shell = New-Object -ComObject WScript.Shell
$info.links = @(Get-ChildItem -LiteralPath $env:SETUP_DESKTOP -Filter '*.lnk' | ForEach-Object {
    $shell.CreateShortcut($_.FullName).TargetPath
})
$window.Close()
$info | ConvertTo-Json -Compress
"""
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", script],
        env=dict(os.environ, SETUP_EXE=str(exe), SETUP_HOME=str(tmp_path / "home"),
                 SETUP_DESKTOP=str(desktop), SETUP_FOLDER=str(target or ""), SETUP_MODE=mode),
        stdout=subprocess.PIPE, encoding="utf-8", check=True, timeout=60,
    )
    return json.loads(result.stdout)


def test_graphical_install_remembers_path_and_reuses_files_on_upgrade(launchers, cache, tmp_path):
    target = tmp_path / "音乐 游戏" / "节奏分析"
    first = setup(launchers[0], tmp_path, target)
    assert first["done"] and first["progress"] == "100%" and not first["error"], first
    assert "MB" in first["space"] and target.drive[0] in first["space"]
    entry = target / "节奏分析.exe"
    assert entry.stat().st_size < launchers[0].stat().st_size
    assert first["links"] == [str(entry)]
    run(entry)
    assert not cache.exists()
    app, = target.glob("r-*/app-*")
    interpreter = app.parent / "required-programs/.tools/python/3.12.10/python.exe"
    identity = interpreter.stat().st_ino, interpreter.stat().st_mtime_ns
    upgraded = setup(launchers[1], tmp_path)
    assert upgraded["done"] and upgraded["suggested"] == str(target) and upgraded["shortcut"]
    assert upgraded["links"] == first["links"]
    assert app.exists()  # 新版启动成功前保留原程序。
    run(entry)
    assert not app.exists() and (interpreter.stat().st_ino, interpreter.stat().st_mtime_ns) == identity
    assert not cache.exists()
    other = tmp_path / "另一个目录"
    assert setup(launchers[2], tmp_path, other, "plain")["done"]
    assert not setup(launchers[2], tmp_path, mode="check")["shortcut"]
    assert entry.exists() and (other / entry.name).exists()


def test_setup_never_overwrites_unrelated_files_or_shortcuts(launchers, cache, tmp_path):
    target = tmp_path / "应用"
    target.mkdir()
    user = target / "曲库.txt"
    user.write_bytes(b"keep")
    blocked = setup(launchers[0], tmp_path, target)
    assert not blocked["enabled"] and blocked["error"] and user.read_bytes() == b"keep"
    other = tmp_path / "新目录"
    cancelled = setup(launchers[0], tmp_path, other, "cancel")
    assert not cancelled["done"] and not other.exists() and not (tmp_path / "home").exists()
    link = tmp_path / "desktop/节奏分析.lnk"
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LINK); "
                    "$link.TargetPath = $env:PROGRAM; $link.Save()"],
                   env=dict(os.environ, LINK=str(link), PROGRAM=str(launchers[0])), check=True)
    saved = link.read_bytes()
    result = setup(launchers[0], tmp_path, other)
    entry = other / "节奏分析.exe"
    assert result["done"] and set(result["links"]) == {str(launchers[0]), str(entry)}
    assert link.read_bytes() == saved
    entry.write_bytes(b"another app")
    assert not setup(launchers[1], tmp_path, other)["enabled"]
    assert entry.read_bytes() == b"another app"


def test_setup_rolls_back_failed_update_and_repairs_incomplete_install(launchers, cache, tmp_path):
    target = tmp_path / "installed"
    entry = target / "节奏分析.exe"
    assert setup(launchers[0], tmp_path, target, "plain")["done"]
    saved = entry.read_bytes()
    state = tmp_path / "home/install.txt"
    previous = state.read_bytes()
    original, = target.glob("r-*/app-*")
    with entry.open("rb"):
        failed = setup(launchers[2], tmp_path)
    assert failed["error"] and not failed["done"]
    assert state.read_bytes() == previous and entry.read_bytes() == saved
    assert list(target.glob("r-*/app-*")) == [original]
    assert list(target.glob("r-*")) == [original.parent]
    assert not list((tmp_path / "desktop").iterdir())
    run(entry)
    (original / "README.md").unlink()
    repaired = setup(launchers[0], tmp_path, mode="plain")
    assert repaired["done"] and not repaired["error"]
    run(entry)
    app, = target.glob("r-*/app-*")
    assert (app / "README.md").read_text() == "0"
    assert not cache.exists()


def test_repack_reuses_components_and_reclaims_superseded_app(launchers, cache):
    p = subprocess.Popen([launchers[0], "--smoke-test"])
    run(launchers[0])
    assert p.wait(timeout=60) == 0
    first, = cache.glob("r-*/app-*")
    python = first.parent / "required-programs/.tools/python/3.12.10/python.exe"
    identity = python.stat().st_ino, python.stat().st_mtime_ns
    run(launchers[1])
    second, = cache.glob("r-*/app-*")
    assert first != second and not first.exists()
    assert second.parent == first.parent
    assert (python.stat().st_ino, python.stat().st_mtime_ns) == identity
    run(launchers[2])
    family, = cache.glob("r-*")
    assert family != second.parent and not second.exists()


def test_upgrade_does_not_retire_a_live_instance(launchers, cache, tmp_path):
    wait = tmp_path / "hold"
    wait.touch()
    started = wait.with_suffix(".path")
    child = subprocess.Popen([launchers[0], "--smoke-test"], env={**os.environ, "MRA_TEST_HOLD": str(wait)})
    try:
        deadline = time.monotonic() + 45
        while (not started.exists() or not started.stat().st_size) and time.monotonic() < deadline:
            time.sleep(.05)
        app = Path(started.read_text(encoding="utf-8-sig"))
        assert app.parent.parent == cache
        run(launchers[1])
        assert (app / ".ready").is_file()
        run(launchers[2])
        assert (app / ".ready").is_file()
        assert len(list(cache.glob("r-*"))) == 2
    finally:
        wait.unlink()
        assert child.wait(timeout=60) == 0
    run(launchers[2])
    assert not app.exists()
    assert len(list(cache.glob("r-*"))) == 1


def test_only_a_successful_window_from_this_launch_can_retire_the_previous_app(launchers, cache):
    run(launchers[0])
    previous, = cache.glob("r-*/app-*")
    with (previous / ".ready").open("rb"):
        run(launchers[1])
    # 新版曾经启动成功，本次建窗失败时仍需保留上个版本。
    result = subprocess.run([launchers[1], "--portable"], env={**os.environ, "MRA_TEST_FAIL": "1"}, timeout=15)
    assert result.returncode == 42 and (previous / ".ready").is_file()
    subprocess.run([launchers[1], "--portable"], check=True, timeout=15)
    assert not previous.exists()
    assert len(list(cache.glob("r-*/app-*"))) == 1


def test_recover_interrupted_install_and_preserve_unrecognized_data(launchers, cache):
    run(launchers[0])
    app, = cache.glob("r-*/app-*")
    (app / ".ready").unlink()
    (app / "mra/desktop/__main__.py").write_bytes(b"part")
    run(launchers[0])
    assert not app.exists()
    app, = cache.glob("r-*/app-*")
    assert (app / "mra/desktop/__main__.py").read_bytes() == b"print(1)"
    song = app / "songs/用户/maidata.txt"
    song.parent.mkdir(parents=True)
    song.write_bytes(b"keep")
    unrelated = cache / "r-1234567890abcdef/required-programs/mine"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"keep")
    run(launchers[2])
    assert song.read_bytes() == unrelated.read_bytes() == b"keep"
    assert (app / ".ready").is_file()


def test_repair_missing_viewer_without_overwriting_a_live_cache(launchers, cache):
    run(launchers[0])
    app, = cache.glob("r-*/app-*")
    viewer = Path("required-programs/.tools/majdataviewx/6.0.0/UnityPlayer.dll")
    (app.parent / viewer).unlink()
    with (app / ".ready").open("rb"):
        run(launchers[0])
        assert not (app.parent / viewer).exists()
        assert len(list(cache.glob("r-*"))) == 2
    run(launchers[0])
    family, = cache.glob("r-*")
    assert family != app.parent and (family / viewer).read_bytes() == b"unity"


def test_legacy_requires_consistent_identity_complete_layout_and_idle_files(launchers, cache):
    run(launchers[0])
    app, = cache.glob("r-*/app-*")

    def legacy(index):
        digest = hashlib.sha256(str(index).encode()).hexdigest()
        folder = cache / digest[:16]
        for source, name in ((app, "app"), (app.parent / "required-programs", "required-programs")):
            shutil.copytree(source, folder / name, ignore=shutil.ignore_patterns(".ready", ".mra-files"))
        (folder / ".ready").write_text(digest)
        (folder / "VERSION").write_text("v0.9.0\n")
        return folder

    expired, busy, bad, changed, songs, unknown = map(legacy, range(6))
    pyc = expired / "app/mra/desktop/__pycache__/__main__.cpython-312.pyc"
    pyc.parent.mkdir()
    pyc.write_bytes(b"generated")
    (bad / ".ready").write_text("0" * 64)
    (changed / "app/mra/desktop/__main__.py").unlink()
    data = songs / "app/songs/曲目/track.mp3"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"my track")
    (unknown / "required-programs/memo.txt").write_bytes(b"not generated")
    (cache / "profiles").mkdir()
    profile = cache / "profiles/user.json"
    profile.write_bytes(b"keep")
    with (busy / "app/mra/desktop/__main__.py").open("rb"):
        run(launchers[1])
        assert not expired.exists()
        assert (busy / "VERSION").exists()
    run(launchers[1])
    assert not busy.exists()
    assert all((folder / "VERSION").exists() for folder in (bad, changed, songs, unknown))
    assert data.read_bytes() == b"my track"
    assert profile.read_bytes() == b"keep"


def test_directory_junction_inside_a_cache_prevents_retirement(launchers, cache, tmp_path):
    run(launchers[0])
    app, = cache.glob("r-*/app-*")
    target = tmp_path / "outside"
    target.mkdir()
    file = target / "keep.txt"
    file.write_bytes(b"keep")
    link = app / "linked"
    subprocess.run(["pwsh", "-NoProfile", "-Command",
                    "New-Item -ItemType Junction -Path $env:MRA_LINK -Target $env:MRA_TARGET | Out-Null"],
                   env={**os.environ, "MRA_LINK": str(link), "MRA_TARGET": str(target)}, check=True)
    try:
        run(launchers[2])
        assert link.is_junction() and file.read_bytes() == b"keep"
        assert (app / ".ready").is_file()
    finally:
        link.rmdir()
