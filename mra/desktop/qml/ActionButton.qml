import QtQuick
import QtQuick.Controls

Button {
    id: control
    property string glyph: ""
    property string hint: ""
    property color accent: "#65e6cc"
    property color ink: highlighted ? "#0a2527" : checked ? accent : flat && !hovered ? "#a3afc2" : "#e8edf6"
    property int iconSize: 17
    property real rounding: 8
    implicitWidth: text ? contentItem.implicitWidth + 28 : implicitHeight
    implicitHeight: 36
    leftPadding: 0
    rightPadding: 0
    hoverEnabled: true
    focusPolicy: Qt.TabFocus
    font.pixelSize: 13
    opacity: enabled ? 1 : .38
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
        radius: control.rounding
        color: control.highlighted ? (control.down ? Qt.darker(control.accent,1.2) :
                                      control.hovered ? Qt.lighter(control.accent,1.12) : control.accent)
              : control.checked ? Qt.alpha(control.accent,.12)
              : control.down ? "#384352" : control.hovered ? "#2a3342"
              : control.flat ? "transparent" : "#202734"
        border.color: control.visualFocus ? "#e7f5ff" : control.checked ? Qt.alpha(control.accent,.38)
                      : control.highlighted || control.flat ? "transparent" : "#323c4c"
        Behavior on color { ColorAnimation { duration: 100 } }
    }
}
