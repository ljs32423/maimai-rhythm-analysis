import QtQuick
import QtQuick.Controls

Button {
    id: control
    property string glyph: ""
    property string hint: ""
    property color accent: "#85e6ff"
    property color ink: highlighted ? "#062337" : checked ? accent : flat && !hovered ? "#cbd0d8" : "#f6f7fa"
    property int iconSize: 17
    property real rounding: height / 2
    implicitWidth: text ? contentItem.implicitWidth + 28 : implicitHeight
    implicitHeight: 36
    leftPadding: 0
    rightPadding: 0
    hoverEnabled: true
    focusPolicy: Qt.TabFocus
    font.pixelSize: 13 * prefs.fontFactor
    opacity: enabled ? 1 : .46
    scale: down ? .965 : 1
    Behavior on scale { NumberAnimation { duration: 100; easing.type: Easing.OutCubic } }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    Accessible.name: text || hint
    ToolTip.visible: hint && hovered
    ToolTip.delay: 400
    ToolTip.text: hint
    contentItem: Item {
        implicitWidth: row.implicitWidth
        implicitHeight: row.implicitHeight
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 7
            Glyph {
                visible: control.glyph !== ""
                symbol: control.glyph
                tint: control.ink
                width: control.iconSize; height: width
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                visible: !!control.text
                text: control.text
                anchors.verticalCenter: parent.verticalCenter
                font: control.font
                color: control.ink
                textFormat: Text.PlainText
            }
        }
    }
    background: Rectangle {
        id: surface
        radius: control.rounding
        property color base: control.highlighted ? (control.down ? Qt.darker(control.accent, 1.15)
                                        : control.hovered ? Qt.lighter(control.accent, 1.1) : control.accent)
                             : control.checked ? Qt.alpha(control.accent, control.hovered ? .25 : .16)
                             : control.down ? "#40c5d5da" : control.hovered ? "#30ebf5ff"
                             : control.flat ? "transparent" : "#15ffffff"
        Behavior on base { ColorAnimation { duration: 110 } }
        gradient: Gradient {
            GradientStop { position: 0; color: control.highlighted ? Qt.lighter(surface.base, 1.18)
                : Qt.tint(surface.base, control.flat ? "transparent" : "#0effffff") }
            GradientStop { position: 1; color: surface.base }
        }
        border.color: control.visualFocus ? "#e7f5ff" : control.checked ? Qt.alpha(control.accent,.55)
                      : control.highlighted ? "#a8ffffff" : control.flat ? "transparent"
                      : control.hovered ? "#70e8f8ff" : "#33ffffff"
        border.width: control.visualFocus ? 2 : 1
    }
}
