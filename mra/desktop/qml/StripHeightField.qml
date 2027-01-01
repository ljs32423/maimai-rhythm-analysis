import QtQuick
import QtQuick.Controls

// 拖动线和播放选项共用同一数值。编辑时允许暂时清空，确认后显示实际生效的高度。
TextField {
    id: field
    required property var track
    property real textScale: prefs.fontFactor
    readonly property int pixels: track.height
    implicitWidth: 74 * Math.max(1, field.textScale)
    implicitHeight: 28
    leftPadding: 7; rightPadding: 27 * Math.max(1, field.textScale)
    topPadding: 0; bottomPadding: 0
    horizontalAlignment: TextInput.AlignHCenter
    verticalAlignment: TextInput.AlignVCenter
    font.family: "Consolas"; font.pixelSize: 14 * field.textScale; font.bold: true
    color: "#ffffff"
    selectionColor: "#326681"
    selectedTextColor: "#ffffff"
    selectByMouse: true
    hoverEnabled: true
    Accessible.name: "轨道高度（逻辑像素）"
    inputMethodHints: Qt.ImhDigitsOnly
    validator: RegularExpressionValidator { regularExpression: /[0-9]{0,3}/ }
    ToolTip.visible: hovered && !activeFocus
    ToolTip.delay: 500
    ToolTip.text: "输入 " + track.minHeightPx + "–" + track.maxHeightPx + " px，↑ ↓ 微调 1 px"

    function apply(delta) {
        track.setHeightPx((text.length ? Number(text) : pixels) + delta)
        text = String(pixels)
    }
    onPixelsChanged: text = String(pixels)
    onActiveFocusChanged: {
        if (activeFocus) Qt.callLater(() => { if (activeFocus) selectAll() })
        else apply(0)
    }
    onAccepted: focus = false
    Keys.onEscapePressed: { text = String(pixels); focus = false }
    Keys.onUpPressed: apply(1)
    Keys.onDownPressed: apply(-1)

    background: Rectangle {
        radius: 8
        color: "#90000000"
        border.color: field.activeFocus ? "#86e8ff" : field.hovered ? "#88c7eeff" : "#42ffffff"
        Ink {
            anchors.right: parent.right; anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            text: "px"; font.pixelSize: 11 * field.textScale
            color: field.activeFocus ? "#86e8ff" : "#bfc6d2"
        }
    }
}
