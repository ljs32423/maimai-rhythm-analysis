import QtQuick

// 一块玻璃只采样共享的背景，不为每张卡片复制窗口或生成模糊贴图。
Item {
    id: pane
    property real radius: 22
    property real blur: floating ? 10 : 5
    property color tint: "#071226"
    property real density: floating ? 0.68 : 0.49
    property bool floating: false
    property bool interactive: false
    property bool selected: false
    readonly property var host: Window.window
    readonly property bool effects: !!host && !!host.glassEnabled
    readonly property bool hot: interactive && tracker.hovered
    property real glow: effects && hot ? 1 : 0
    Behavior on glow { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
    // 沿父级累加布局坐标，绑定到滚动容器的偏移。按压缩放时，取样区域随面板一起缩放。
    readonly property point topLeft: {
        let dx = 0, dy = 0
        if (effects && visible) {
            for (let item = pane; item; item = item.parent) {
                dx += item.x
                dy += item.y
            }
        }
        return Qt.point(dx, dy)
    }

    HoverHandler { id: tracker; enabled: pane.interactive; blocking: false }

    Rectangle {
        x: 0; y: pane.floating ? 7 : 4
        width: pane.width; height: pane.height
        radius: pane.radius
        color: pane.floating ? "#29020919" : "#1d000815"
    }
    Rectangle {
        anchors.fill: parent
        visible: !pane.effects || glass.status === ShaderEffect.Error
        radius: pane.radius
        gradient: Gradient {
            GradientStop { position: 0; color: pane.hot ? "#273950" : "#203049" }
            GradientStop { position: 1; color: pane.floating ? "#111b2b" : "#121e32" }
        }
        border.color: "#485d76"
    }
    ShaderEffect {
        id: glass
        anchors.fill: parent
        visible: pane.effects
        property var field: !pane.host ? null : pane.floating ? pane.host.dialogTexture : pane.host.glassTexture
        property vector2d extent: Qt.vector2d(width, height)
        property vector2d viewport: pane.effects ? Qt.vector2d(Math.max(1, pane.host.width), Math.max(1, pane.host.height)) : Qt.vector2d(1,1)
        property vector2d origin: Qt.vector2d(pane.topLeft.x, pane.topLeft.y)
        property vector2d pointer: pane.effects && pane.interactive
                                   ? Qt.vector2d(tracker.point.position.x, tracker.point.position.y) : Qt.vector2d(0, 0)
        property vector4d material: Qt.vector4d(pane.radius, pane.blur, pane.density, 13)
        property color tint: pane.tint
        property real hover: pane.glow
        fragmentShader: Qt.resolvedUrl("shaders/glass.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error && pane.host) pane.host.disableGlass()
    }
    Rectangle {
        radius: pane.radius
        anchors.fill: parent
        visible: pane.selected
        color: "#1038dfff"
        border.color: "#a5efff"
        border.width: 2
    }
}
