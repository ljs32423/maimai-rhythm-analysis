import QtQuick

Item {
    id: jacket
    property alias source: cover.source
    property real rounding: Math.min(16, width * 0.17)
    readonly property bool loaded: cover.status === Image.Ready
    readonly property var host: Window.window
    readonly property bool effects: !!host && !!host.glassEnabled
    // 保持纹理提供者不变，卡片复用时只更换图片。
    readonly property alias texture: cover
    Rectangle {
        anchors.fill: parent
        radius: jacket.rounding
        visible: !jacket.loaded
        gradient: Gradient {
            GradientStop { position: 0; color: "#674585ec" }
            GradientStop { position: 1; color: "#7443ced9" }
        }
        border.color: "#50d4e7ff"
        Glyph {
            anchors.centerIn: parent
            width: parent.width * .46; height: width
            symbol: "music"; tint: "#d4ecff"
        }
    }
    Image {
        id: cover
        anchors.fill: parent
        visible: jacket.loaded && (!jacket.effects || rounded.status === ShaderEffect.Error)
        asynchronous: true
        mipmap: jacket.effects
        sourceSize: Qt.size(240, 240)
        fillMode: Image.PreserveAspectCrop
        clip: true
        smooth: true
    }
    ShaderEffect {
        id: rounded
        anchors.fill: parent
        visible: jacket.loaded && jacket.effects
        property var image: cover
        property vector2d dimensions: Qt.vector2d(width, height)
        property real ratio: cover.sourceSize.width / Math.max(1, cover.sourceSize.height)
        property vector2d crop: Qt.vector2d(Math.min(1, 1 / Math.max(.001, ratio)), Math.min(1, ratio))
        property real radius: jacket.rounding
        fragmentShader: Qt.resolvedUrl("shaders/artwork.frag.qsb")
    }
}
