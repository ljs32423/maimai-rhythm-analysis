import QtQuick
import QtQuick.Controls

Popup {
    background: GlassPane {
        id: surface
        floating: true
        radius: Math.min(24, Math.min(width, height) / 4)
        density: 0.67
    }
    Overlay.modal: Rectangle { color: "#87030818" }
    // 入场不影响关闭与焦点归还，轻量模式下也无需额外动画。
    enter: Transition {
        enabled: surface.effects
        ParallelAnimation {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 120 }
            NumberAnimation { property: "scale"; from: 0.977; to: 1; duration: 180; easing.type: Easing.OutCubic }
        }
    }
}
