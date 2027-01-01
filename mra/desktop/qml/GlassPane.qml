import QtQuick

// 歌曲面板复用封面纹理，浮层折射下方快照。没有底图的控件只计算光照。
Item {
    id: pane
    readonly property bool refined: true
    property real radius: refined ? 18 : 22
    property color tint: refined ? "#101722" : "#121418"
    property real density: floating ? 0.68 : 0.49
    property bool floating: false
    property Image artwork: null
    // 同级控件提供的局部纹理（分类栏或多选栏），与面板共用父坐标系。
    property ShaderEffectSource localTexture: null
    property real travel: 0
    property bool interactive: false
    property bool selected: false
    readonly property var host: Window.window
    readonly property bool effects: !!host && !!host.glassEnabled
    readonly property bool hot: interactive && tracker.hovered
    property real glow: effects && hot ? 1 : 0
    Behavior on glow { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
    // 弹窗以左上角为原点缩放，着色器中的位置和视口需用相同的逻辑像素。
    readonly property real snapshotScale: floating && !localTexture && parent ? parent.scale : 1
    readonly property point topLeft: {
        let dx = 0, dy = 0
        if (floating && !localTexture && effects && visible) {
            for (let item = pane; item; item = item.parent) {
                dx = item.x + dx * item.scale
                dy = item.y + dy * item.scale
            }
        }
        return Qt.point(dx / snapshotScale, dy / snapshotScale)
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
            GradientStop { position: 0; color: pane.hot ? "#30353a" : pane.refined ? "#202938" : "#25272b" }
            GradientStop { position: 1; color: pane.floating ? "#1b1c20" : pane.refined ? "#121924" : "#141518" }
        }
        border.color: pane.hot ? "#839299" : pane.refined ? "#384454" : "#505157"
    }
    ShaderEffect {
        id: glass
        anchors.fill: parent
        visible: pane.effects
        property var field: pane.localTexture || (pane.floating && pane.host ? pane.host.dialogTexture : pane.artwork)
        readonly property bool hasCover: !!pane.artwork && pane.artwork.status === Image.Ready
        readonly property int mode: pane.floating ? 2 : pane.localTexture ? 3 : hasCover ? 1 : 0
        property vector2d extent: Qt.vector2d(width, height)
        readonly property var sourceArea: pane.localTexture || (pane.floating ? pane.host : null)
        property vector2d viewport: sourceArea ? Qt.vector2d(Math.max(1, sourceArea.width / pane.snapshotScale),
                                                           Math.max(1, sourceArea.height / pane.snapshotScale))
                                             : Qt.vector2d(1, 1)
        property vector2d origin: pane.localTexture ? Qt.vector2d(pane.x - pane.localTexture.x, pane.y - pane.localTexture.y)
                                                    : Qt.vector2d(pane.topLeft.x, pane.topLeft.y)
        property vector2d pointer: pane.effects && pane.interactive
                                   ? Qt.vector2d(tracker.point.position.x, tracker.point.position.y) : Qt.vector2d(0, 0)
        property vector4d material: Qt.vector4d(pane.radius, mode, pane.density,
                                               hasCover ? pane.artwork.sourceSize.width : pane.travel)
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
