import QtQuick

// 全部玻璃共用一张背景。仅在弹窗可见时取一帧曲库或右栏，避开谱面和节奏条。
Item {
    id: backdrop
    required property bool analyzing
    required property Item panel
    property bool failed: false
    readonly property bool available: GraphicsInfo.api !== GraphicsInfo.Software
                                      && GraphicsInfo.api !== GraphicsInfo.Unknown && !failed
    readonly property bool effects: prefs.glass && available
    readonly property alias backgroundTexture: background
    readonly property alias dialogTexture: frosted

    ShaderEffect {
        id: sky
        anchors.fill: parent
        visible: false
        property real aspect: width / Math.max(1, height)
        property real stage: backdrop.analyzing ? 1 : 0
        fragmentShader: Qt.resolvedUrl("shaders/aurora.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error) backdrop.failed = true
    }
    ShaderEffectSource {
        id: background
        anchors.fill: parent
        visible: backdrop.effects
        sourceItem: backdrop.effects ? sky : null
        textureSize: Qt.size(Math.min(1800, width), Math.min(1200, height))
        smooth: true
    }

    ShaderEffectSource {
        id: snapshot
        visible: false
        live: false
        sourceItem: backdrop.effects ? backdrop.panel : null
        sourceRect: sourceItem ? Qt.rect(-sourceItem.x, -sourceItem.y, backdrop.width, backdrop.height)
                               : Qt.rect(0, 0, 0, 0)
        textureSize: Qt.size(Math.max(1, backdrop.width / 3), Math.max(1, backdrop.height / 3))
        smooth: true
        onSourceItemChanged: if (sourceItem) scheduleUpdate()
        onSourceRectChanged: if (sourceItem) scheduleUpdate()
    }
    ShaderEffect {
        id: diffuse
        anchors.fill: parent
        visible: false
        property var field: snapshot
        property var skyTexture: background
        property vector2d pixel: Qt.vector2d(1 / snapshot.textureSize.width, 1 / snapshot.textureSize.height)
        fragmentShader: Qt.resolvedUrl("shaders/diffuse.frag.qsb")
        onStatusChanged: if (status === ShaderEffect.Error) backdrop.failed = true
    }
    ShaderEffectSource {
        id: frosted
        visible: false
        sourceItem: snapshot.sourceItem ? diffuse : null
        textureSize: Qt.size(Math.max(1, backdrop.width / 6), Math.max(1, backdrop.height / 6))
        smooth: true
    }
}
