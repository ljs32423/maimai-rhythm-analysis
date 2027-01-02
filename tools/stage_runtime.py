"""从构建用的嵌入式 Python 复制桌面运行组件，保留原环境供下次构建使用。"""
from __future__ import annotations

from pathlib import Path
import shutil
import sys


# 与 requirements-runtime.txt 中的 PySide6 配套。QtQuick 也会导入 OpenGL 和 Network。
_BINDINGS = {
    "Core", "Gui", "Multimedia", "Network", "OpenGL", "Qml", "Quick",
    "QuickControls2",
}
_LIBRARIES = _BINDINGS | {
    "LabsFolderListModel", "MultimediaQuick", "QmlCore", "QmlMeta", "QmlModels",
    "QmlWorkerScript", "QuickControls2Basic", "QuickControls2BasicStyleImpl",
    "QuickControls2Impl", "QuickDialogs2", "QuickDialogs2QuickImpl", "QuickDialogs2Utils",
    "QuickEffects", "QuickLayouts", "QuickShapes", "QuickTemplates2", "Svg",
}
_PLUGINS = {"iconengines", "imageformats", "multimedia", "networkinformation", "platforms", "tls"}
# 应用固定使用 Basic 控件风格。文件对话框还需要非原生回退组件和目录模型。
_QML = {
    "Qt", "Qt/labs", "Qt/labs/folderlistmodel", "QtCore", "QtMultimedia",
    "QtQml", "QtQml/Models", "QtQml/WorkerScript", "QtQuick", "QtQuick/Controls",
    "QtQuick/Controls/Basic", "QtQuick/Controls/Basic/impl", "QtQuick/Controls/impl",
    "QtQuick/Dialogs", "QtQuick/Dialogs/quickimpl", "QtQuick/Dialogs/quickimpl/qml",
    "QtQuick/Effects", "QtQuick/Layouts", "QtQuick/Shapes", "QtQuick/Templates",
    "QtQuick/Window",
}
_PACKAGES = Path("Lib/site-packages")
_QT = _PACKAGES / "PySide6"


def _qt_file(path: Path) -> bool:
    if len(path.parts) == 1:
        name = path.name
        if name.startswith("Qt6") and name.endswith(".dll"):
            return name[3:-4] in _LIBRARIES
        if name.endswith(".pyd"):
            return name[2:-4] in _BINDINGS
        # 保留 PySide、音视频解码及 VC 运行库。桌面使用 D3D11 或 Qt 软件渲染。
        return (name in {"plugins", "support", "translations"}
                or name.endswith(".py") or (name.endswith(".dll") and name != "opengl32sw.dll"))
    if path.parts[0] == "plugins":
        return path.parts[1] in _PLUGINS and path.name not in {"qpdf.dll", "qdirect2d.dll"}
    if path.parts[0] == "translations":
        return path.name.startswith(("qt_zh_", "qtbase_zh_", "qtdeclarative_zh_", "qtmultimedia_zh_"))
    return path.parts[0] == "support"


def stage(source: Path, target: Path, qml: Path) -> None:
    def ignore(directory, names):
        parent = Path(directory).relative_to(source)
        skip = {name for name in names if name == "__pycache__" or name.endswith((".pyc", ".pyi", ".whl"))}
        if parent == _PACKAGES:
            # 允许复用升级前的构建环境，不能误删 NumPy 自己的 BLAS 动态库。
            skip.update(name for name in names if name in {"bin", "scipy", "scipy.libs"}
                        or name.startswith("scipy-") and name.endswith(".dist-info"))
        elif parent.is_relative_to(_QT):
            skip.update(n for n in names if not _qt_file(parent.relative_to(_QT) / n))
        elif parent == _PACKAGES / "shiboken6":
            skip.update({"include", "lib", "shiboken6.abi3.lib"})
        elif parent == _PACKAGES / "numpy/_core/tests":
            # numpy.testing 在运行时直接导入这个辅助类型。
            skip.update(set(names) - {"_natype.py", "__init__.py"})
        elif parent.is_relative_to(_PACKAGES) and parent != _PACKAGES / "numpy/_core":
            skip.add("tests")
        return skip

    # 浅路径可避免 Windows 在长安装目录下找不到嵌套的 QML 插件。
    modules = source / _QT / "qml"

    def ignore_qml(directory, names):
        parent = Path(directory).relative_to(modules)
        return {n for n in names if n.endswith(".qmltypes") or
                ((Path(directory) / n).is_dir() and (parent / n).as_posix() not in _QML)}

    shutil.copytree(source, target, ignore=ignore)
    shutil.copytree(modules, qml, ignore=ignore_qml)


if __name__ == "__main__":
    stage(*map(Path, sys.argv[1:]))
