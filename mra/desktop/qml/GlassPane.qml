import QtQuick

// 普通面板只绘制玻璃高光，浮层再折射弹窗底下的快照。
Item {
    id: pane
    property real radius: 22
    property color tint: "#121418"
    property real density: floating ? 0.68 : 0.49
    property bool floating: false
    property bool interactive: false
    property bool selected: false
    readonly property var host: Window.window
    readonly property bool effects: !!host && !!host.glassEnabled
    readonly property bool hot: interactive && tracker.hovered
    property real glow: effects && hot ? 1 : 0
    Behavior on glow { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
    // 浮层快照以窗口为坐标系，普通面板无需跟踪滚动容器的偏移。
    readonly property point topLeft: {
        let dx = 0, dy = 0
        if (floating && effects && visible) {
            for (let item = pane; item; item = item.parent) {
                dx += item.x
                dy += item.y
            }
        }
        return Qt.point(dx, dy)
    }

    HoverHandler { id: tracker; enabled: pane.interactive; blocking: false }

    Rectangle {
        visible: pane.floating
        y: 7
        width: pane.width; height: pane.height
        radius: pane.radius
        color: "#55000000"
    }
    Rectangle {
        anchors.fill: parent
        visible: !pane.effects || glass.status === ShaderEffect.Error
        radius: pane.radius
        gradient: Gradient {
            GradientStop { position: 0; color: pane.hot ? "#30353a" : "#25272b" }
            GradientStop { position: 1; color: pane.floating ? "#1b1c20" : "#141518" }
        }
        border.color: pane.hot ? "#839299" : "#505157"
    }
    ShaderEffect {
        id: glass
        anchors.fill: parent
        visible: pane.effects
        property var field: pane.floating && pane.host ? pane.host.dialogTexture : null
        property vector2d extent: Qt.vector2d(width, height)
        property vector2d viewport: pane.floating && pane.effects
                                    ? Qt.vector2d(Math.max(1, pane.host.width), Math.max(1, pane.host.height)) : Qt.vector2d(1, 1)
        property vector2d origin: Qt.vector2d(pane.topLeft.x, pane.topLeft.y)
        property vector2d pointer: pane.effects && pane.interactive
                                   ? Qt.vector2d(tracker.point.position.x, tracker.point.position.y) : Qt.vector2d(0, 0)
        property vector4d material: Qt.vector4d(pane.radius, pane.floating ? 10 : 0, pane.density, 13)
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
