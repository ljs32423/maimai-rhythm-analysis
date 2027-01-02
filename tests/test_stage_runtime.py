"""用小型目录验证打包筛选，无需下载 Qt 或修改构建环境。"""
from tools.stage_runtime import stage


def test_stage_keeps_desktop_and_licenses_but_not_sdk_or_cached_dependencies(tmp_path):
    source = tmp_path / "python"
    target = tmp_path / "package" / "python"
    modules = tmp_path / "package" / "qml"
    site = "Lib/site-packages/"
    qt = site + "PySide6/"
    keep = ["python.exe", "LICENSE.txt", site + "numpy.libs/libscipy_openblas64_test.dll",
            site + "numpy/testing/__init__.py", site + "numpy/_core/tests/_natype.py",
            site + "pyside6-6.11.1.dist-info/licenses/LICENSE", qt + "translations/qtbase_zh_CN.qm",
            qt + "QtQuick.pyd", qt + "Qt6QuickControls2BasicStyleImpl.dll", qt + "Qt6Multimedia.dll",
            qt + "pyside6.abi3.dll", qt + "avcodec-61.dll", qt + "plugins/platforms/qwindows.dll",
            qt + "plugins/imageformats/qjpeg.dll", qt + "plugins/multimedia/ffmpegmediaplugin.dll"]
    qml = ["QtQuick/qtquick2plugin.dll", "QtQuick/Controls/Basic/impl/qmldir",
           "QtQuick/Dialogs/quickimpl/qml/FolderDialog.qml", "Qt/labs/folderlistmodel/qmldir"]
    drop = [site + "numpy/tests/test_array.py", site + "scipy.libs/dll", site + "scipy/__init__.py",
            site + "scipy-1.15.3.dist-info/METADATA", site + "numpy.whl", qt + "designer.exe",
            qt + "Qt6Quick3D.dll", qt + "QtWebEngineCore.pyd", qt + "plugins/imageformats/qpdf.dll",
            site + "numpy/_core/tests/test_dtype.py", qt + "QtWidgets.pyd", qt + "Qt6Test.dll",
            qt + "plugins/styles/qmodernwindowsstyle.dll", qt + "translations/qt_help_zh_CN.qm",
            qt + "qml/QtQuick3D/qmldir", qt + "qml/QtQuick/Controls/Material/qmldir"]
    original = keep + drop + [qt + "qml/" + item for item in qml]
    for name in original:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")

    def files(folder):
        return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}

    stage(source, target, modules)
    assert files(target) == set(keep)
    assert files(modules) == set(qml)
    assert files(source) == set(original)
