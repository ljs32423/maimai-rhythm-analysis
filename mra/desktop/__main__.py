"""使用 python -m mra.desktop 启动原生播放器。"""
from __future__ import annotations

import argparse
from functools import cache
import sys
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle

from ..config import load_config, resolve_songs_root
from ..song_library import PROJECT_ROOT
from .cover_preview import CoverStripPreview
from .editor import Editor
from .playfield import PlayfieldMask
from .strip import RhythmStrip
from .workspace import Workspace


@cache
def _register_types():
    qmlRegisterType(CoverStripPreview, "Mra", 1, 0, "CoverStripPreview")
    qmlRegisterType(PlayfieldMask, "Mra", 1, 0, "PlayfieldMask")
    qmlRegisterType(RhythmStrip, "Mra", 1, 0, "RhythmStrip")


def create_window(workspace: Workspace):
    _register_types()
    engine = QQmlApplicationEngine()
    bundled_qml = PROJECT_ROOT.parent / "required-programs" / "qml"
    if bundled_qml.is_dir():
        engine.addImportPath(str(bundled_qml))
    context = engine.rootContext()
    context.setContextProperty("desk", workspace)
    context.setContextProperty("library", workspace.library)
    context.setContextProperty("batchExport", workspace.batch)
    context.setContextProperty("prefs", workspace.preferences)
    context.setContextProperty("liveView", workspace.live)
    workspace.editor = Editor(workspace.root, workspace)
    context.setContextProperty("editor", workspace.editor)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parent / "qml" / "Main.qml")))
    if not engine.rootObjects():
        raise RuntimeError("无法加载桌面界面 Main.qml")
    window = engine.rootObjects()[0]
    workspace.set_screen(window.screen())
    window.screenChanged.connect(workspace.set_screen)
    workspace.live.attach(window.findChild(QQuickItem, "viewerViewport"))
    workspace.sceneReady.connect(window.findChild(RhythmStrip, "strip").set_scene)
    workspace.sceneReady.connect(window.findChild(CoverStripPreview, "coverStripPreview").set_scene)
    return engine, window


def main(argv=None):
    parser = argparse.ArgumentParser(description="Maimai 节奏分析桌面版")
    parser.add_argument("--smoke-test", action="store_true", help="检查 Qt 组件后退出，不扫描曲库")
    args = parser.parse_args(argv)
    app = QGuiApplication([sys.argv[0]])
    app.setApplicationName("Maimai 节奏分析")
    QQuickStyle.setStyle("Basic")
    icon = PROJECT_ROOT / "maimai-rhythm-analysis.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    config, warnings = load_config()
    workspace = Workspace(resolve_songs_root(config))
    app.aboutToQuit.connect(workspace.close)
    engine, window = create_window(workspace)
    if args.smoke_test:
        QTimer.singleShot(120, app.quit)
    else:
        window.show()
        workspace.scan()
        for warning in warnings:
            workspace.notice.emit(warning)
    result = app.exec()
    # 让界面先于其上下文对象销毁，以免退出过程中仍有绑定访问已释放的对象。
    del window, engine
    return result


if __name__ == "__main__":
    raise SystemExit(main())
