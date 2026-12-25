import QtQuick
import QtQuick.Controls

Slider {
    id: control
    hoverEnabled: true
    focusPolicy: Qt.NoFocus
    implicitHeight: 24
    leftPadding: 6; rightPadding: 6
    background: Rectangle {
        x: control.leftPadding
        width: control.availableWidth
        height: 4
        y: (control.height - height) / 2
        color: "#48ffffff"
        radius: 2
        Rectangle {
            width: parent.width * control.visualPosition
            height: parent.height
            radius: 2
            color: "#84e7ff"
        }
    }
    handle: Rectangle {
        x: control.leftPadding + control.availableWidth * control.visualPosition - width/2
        y: (control.height - height)/2
        width: control.pressed || control.hovered ? 15 : 12
        height: width; radius: width/2
        color: "#ffffff"; border.color: "#aeeeff"
        Behavior on width { NumberAnimation { duration: 120 } }
    }
}
