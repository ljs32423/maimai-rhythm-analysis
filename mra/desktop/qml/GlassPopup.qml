import QtQuick
import QtQuick.Controls

Popup {
    // Qt 把浮层挂在未缩放的 Overlay 上。大对话框需给窗口四边留出操作空间。
    readonly property var hostWindow: parent ? parent.Window.window : null
    readonly property real fitScale: hostWindow && width > 0 && height > 0
        ? Math.min((hostWindow.width - 24) / width, (hostWindow.height - 24) / height) : 1
    // 内置居中只在打开时读取缩放值。用实际显示尺寸对齐，调整期间无需关窗。
    x: modal && parent ? (parent.width - width * scale) / 2 : 0
    y: modal && parent ? (parent.height - height * scale) / 2 : 0
    margins: modal ? -1 : 8
    transformOrigin: Popup.TopLeft
    scale: Math.min(prefs.uiFactor, fitScale)
    readonly property color muted: "#c5c8d0"
    readonly property color accent: "#86e8ff"
    readonly property color well: "#70000000"
    readonly property color line: "#36ffffff"
    palette.base: "#141518"
    palette.button: "#25272b"
    palette.window: "#25272b"
    palette.buttonText: "#f1f4fa"
    palette.text: "#f1f4fa"
    palette.windowText: "#f1f4fa"
    palette.highlight: "#28566a"
    palette.highlightedText: "#f1f4fa"

    background: GlassPane {
        id: surface
        floating: true
        interactive: true
        radius: Math.min(28, Math.min(width, height) / 4)
        density: 0.73
    }
    Overlay.modal: Rectangle { color: "#96000000" }
    // 入场不影响关闭与焦点归还，轻量模式下也无需额外动画。
    enter: Transition {
        enabled: surface.effects
        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 120 }
    }
}
