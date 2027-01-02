"""使用 python -m mra.desktop 启动原生播放器。"""
from __future__ import annotations

import argparse
from contextlib import suppress
import mmap
import os
import sys
from ctypes.wintypes import MSG
from functools import cache
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QIcon, QWindow
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickControls2 import QQuickStyle

from ..config import load_config, resolve_songs_root
from ..file_retry import retry_file_operation
from ..song_library import PROJECT_ROOT
from .cache_cleanup import start_cache_cleanup
from .editor import Editor
from .playfield import PlayfieldMask
from .strip import RhythmStrip
from .workspace import Workspace


WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCLBUTTONDBLCLK = 0xA1, 0xA2, 0xA3
WM_CANCELMODE, WM_LBUTTONUP, WM_CAPTURECHANGED = 0x1F, 0x202, 0x215
HTMAXBUTTON = 9
_BUTTON_MESSAGES = (WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCLBUTTONDBLCLK,
                    WM_CANCELMODE, WM_LBUTTONUP, WM_CAPTURECHANGED)


class _MaximizeButton(QAbstractNativeEventFilter):
    """只接管主窗口的最大化方框，保留双击标题栏、贴靠和还原。"""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.pressed = False

    def nativeEventFilter(self, event_type, message):
        if event_type != b"windows_generic_MSG":
            return False, 0
        msg = MSG.from_address(int(message))
        if msg.message not in _BUTTON_MESSAGES or msg.hWnd != self.window.winId():
            return False, 0
        # 最大化与还原共用 HTMAXBUTTON。拦下按下事件，避免先进入普通最大化。
        maximize = msg.wParam == HTMAXBUTTON and self.window.visibility() == QWindow.Windowed
        if msg.message in (WM_NCLBUTTONDOWN, WM_NCLBUTTONDBLCLK):
            self.pressed = maximize
            return maximize, 0
        # 移开后松手或系统取消操作都要清除按下状态。
        clicked = self.pressed and msg.message == WM_NCLBUTTONUP and maximize
        self.pressed = False
        if clicked and self.window.property("canToggleFullScreen"):
            self.window.toggleFullScreen()
        return clicked, 0


@cache
def _register_types():
    qmlRegisterType(PlayfieldMask, "Mra", 1, 0, "PlayfieldMask")
    qmlRegisterType(RhythmStrip, "Mra", 1, 0, "RhythmStrip")


def create_engine(workspace: Workspace):
    _register_types()
    engine = QQmlApplicationEngine()
    bundled_qml = PROJECT_ROOT.parent / "required-programs" / "qml"
    if bundled_qml.is_dir():
        engine.addImportPath(str(bundled_qml))
    context = engine.rootContext()
    context.setContextProperty("desk", workspace)
    context.setContextProperty("library", workspace.library)
    context.setContextProperty("prefs", workspace.preferences)
    context.setContextProperty("liveView", workspace.live)
    return engine


class _ZoomInput(QObject):
    """在窗口分发事件前处理缩放，避免滚动曲库、改动滑块或输入框。"""

    def __init__(self, window, preferences):
        super().__init__(window)
        self.preferences = preferences
        self.remainder = 0
        window.installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in (QEvent.Type.Wheel, QEvent.Type.KeyPress):
            return False
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        if kind == QEvent.Type.Wheel:
            if modifiers != ctrl:
                self.remainder = 0
                return False
            # 高精度滚轮一次刻度可能分成多次事件。触控板也可能只提供像素位移。
            delta = event.angleDelta().y() or event.pixelDelta().y() * 3
            if event.phase() == Qt.ScrollPhase.ScrollBegin or self.remainder * delta < 0:
                self.remainder = 0
            self.remainder += delta
            steps = int(self.remainder / 120)
            if steps:
                self.remainder -= steps * 120
                self.preferences.step_ui_scale(steps)
        elif (modifiers in (ctrl, ctrl | Qt.KeyboardModifier.ShiftModifier)
              and event.key() in (Qt.Key_Plus, Qt.Key_Equal)):
            self.preferences.step_ui_scale(1)
        elif modifiers == ctrl and event.key() == Qt.Key_Minus:
            self.preferences.step_ui_scale(-1)
        elif modifiers == ctrl and event.key() == Qt.Key_0:
            self.preferences.uiScale = 100
        else:
            return False
        event.accept()
        return True


def create_window(workspace: Workspace):
    engine = create_engine(workspace)
    workspace.editor = Editor(workspace.root, workspace)
    engine.rootContext().setContextProperty("editor", workspace.editor)
    # Windows 图形启动器不一定能收到 Qt 的调试输出，保留实际出错的组件和行号。
    errors = []
    connection = engine.warnings.connect(lambda issues: errors.extend(issue.toString() for issue in issues))
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parent / "qml" / "Main.qml")))
    engine.warnings.disconnect(connection)
    if not engine.rootObjects():
        raise RuntimeError("\n".join(["无法加载桌面界面 Main.qml", *errors]))
    window = engine.rootObjects()[0]
    _ZoomInput(window, workspace.preferences)
    app = QGuiApplication.instance()
    if app.platformName() == "windows":
        maximize = _MaximizeButton(window)
        app.installNativeEventFilter(maximize)
        window.destroyed.connect(lambda: app.removeNativeEventFilter(maximize))
    workspace.live.attach(window.findChild(QQuickItem, "viewerViewport"))
    workspace.sceneReady.connect(window.findChild(RhythmStrip, "strip").set_scene)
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
    # Windows 在最后一个实例退出前保护此目录。
    lease = None
    if os.environ.get("MRA_CACHE_ROOT") and (PROJECT_ROOT / ".ready").is_file():
        lease = retry_file_operation(lambda: (PROJECT_ROOT / ".ready").open("rb"))
    if args.smoke_test:
        # 帮助页按需加载，打包检查时也要确认它和配套的脚本可用。
        window.showHelp()
        results = window.findChild(QQuickItem, "helpResults")
        if not results or not results.property("count"):
            raise RuntimeError("无法加载桌面界面中的使用帮助，请检查 HelpDialog.qml 和 HelpContent.js")
        QTimer.singleShot(120, app.quit)
    else:
        window.show()
        # 每次启动使用单独的一字节共享内存。进程退出后即释放，不在磁盘留下成功标记。
        signal = os.environ.pop("MRA_START_SIGNAL", "")
        if lease and os.name == "nt" and signal.startswith("Local\\MRA.Start."):
            with suppress(OSError), mmap.mmap(-1, 1, tagname=signal) as confirmation:
                confirmation[0] = 1
        cache = QStandardPaths.writableLocation(QStandardPaths.CacheLocation)
        qml = Path(cache) / "qmlcache" if cache and not os.environ.get("QML_DISK_CACHE_PATH") else None
        cleanup = start_cache_cleanup(workspace.catalog.cache_path, qml)
        app.aboutToQuit.connect(cleanup.set)
        workspace.scan()
        for warning in warnings:
            workspace.notice.emit(warning)
    result = app.exec()
    # 让界面先于其上下文对象销毁，以免退出过程中仍有绑定访问已释放的对象。
    del window, engine
    if lease:
        lease.close()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
