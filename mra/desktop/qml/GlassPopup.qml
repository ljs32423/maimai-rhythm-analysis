import QtQuick
import QtQuick.Controls

Popup {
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
        density: 0.56
    }
    Overlay.modal: Rectangle { color: "#96000000" }
    // 入场不影响关闭与焦点归还，轻量模式下也无需额外动画。
    enter: Transition {
        enabled: surface.effects
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 120 }
            NumberAnimation { property: "scale"; from: 0.977; to: 1; duration: 180; easing.type: Easing.OutCubic }
        }
    }
}
