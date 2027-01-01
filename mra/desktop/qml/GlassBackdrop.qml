import QtQuick

// 纯黑底色由窗口绘制。仅在弹窗可见时取一帧曲库或右栏，避开谱面和节奏条。
Item {
    id: backdrop
    required property Item panel
    property bool failed: false
    readonly property bool available: GraphicsInfo.api !== GraphicsInfo.Software
                                      && GraphicsInfo.api !== GraphicsInfo.Unknown && !failed
    readonly property bool effects: prefs.glass && available
    readonly property alias dialogTexture: snapshot

    ShaderEffectSource {
        id: snapshot
        visible: false
        live: false
        sourceItem: backdrop.effects ? backdrop.panel : null
        sourceRect: sourceItem ? Qt.rect(-sourceItem.x / sourceItem.scale, -sourceItem.y / sourceItem.scale,
                                         backdrop.width / sourceItem.scale, backdrop.height / sourceItem.scale)
                               : Qt.rect(0, 0, 0, 0)
        // 玻璃边缘读取细节，中心读取同一帧的低分辨率层。
        textureSize: Qt.size(Math.max(1, backdrop.width / 2), Math.max(1, backdrop.height / 2))
        mipmap: true
        smooth: true
        onSourceItemChanged: if (sourceItem) scheduleUpdate()
        onSourceRectChanged: if (sourceItem) scheduleUpdate()
    }
}
