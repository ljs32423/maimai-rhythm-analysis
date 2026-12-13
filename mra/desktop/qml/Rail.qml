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
        color: "#3a4353"
        radius: 2
        Rectangle {
            width: parent.width * control.visualPosition
            height: parent.height
            radius: 2
            color: "#65e6cc"
        }
    }
    handle: Rectangle {
        x: control.leftPadding + control.availableWidth * control.visualPosition - width/2
        y: (control.height - height)/2
        width: control.pressed || control.hovered ? 13 : 10
        height: width; radius: width/2
        color: "#e0fff9"
    }
}
