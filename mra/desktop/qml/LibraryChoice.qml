import QtQuick
import QtQuick.Controls

ComboBox {
    id: control
    property bool inPanel: false
    property bool compact: false
    property real menuScale: prefs.uiFactor
    property bool active: currentIndex > 0
    property string hint: ""
    implicitHeight: 40
    leftPadding: compact ? 10 : inPanel ? 12 : 16
    rightPadding: compact ? 26 : 36
    font.pixelSize: 14 * prefs.fontFactor
    hoverEnabled: true
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    ToolTip.visible: hovered && !popup.visible && (!!hint || label.truncated)
    ToolTip.text: hint || displayText
    ToolTip.delay: 450
    contentItem: Ink {
        id: label
        text: control.displayText
        font: control.font
        color: control.active ? "#95ecff" : "#edf2fa"
    }
    indicator: Glyph {
        x: control.width - width - (control.compact ? 7 : 13); y: (control.height - height) / 2
        width: 15; height: width
        symbol: "chevronDown"; rotation: control.popup.visible ? 180 : 0
        tint: label.color
    }
    background: Rectangle {
        radius: control.inPanel ? 9 : height / 2
        color: control.active ? "#203edaff" : control.inPanel ? "#70000000" : "#17191d"
        border.color: control.visualFocus || control.popup.visible ? "#95ecff"
                    : control.hovered ? "#90b9d2" : control.active ? "#6795ecff" : "#40ffffff"
    }
    delegate: ItemDelegate {
        id: entry
        required property int index
        width: ListView.view.width - 6; height: 35
        highlighted: index === control.highlightedIndex
        text: control.textAt(index)
        leftPadding: 12; rightPadding: 30
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        contentItem: Ink {
            text: entry.text
            color: entry.index === control.currentIndex ? "#95ecff" : "#edf2fa"
        }
        background: Rectangle {
            radius: 8
            color: entry.highlighted ? "#26b1edff" : "transparent"
            Glyph {
                visible: entry.index === control.currentIndex
                anchors.right: parent.right; anchors.rightMargin: 8; anchors.verticalCenter: parent.verticalCenter
                symbol: "check"; tint: "#95ecff"; width: 16; height: width
            }
        }
    }
    popup: Popup {
        objectName: control.objectName + "Menu"
        scale: control.menuScale
        transformOrigin: Popup.TopLeft
        x: Math.min(0, control.width - width)
        y: control.height + 5
        width: Math.max(control.width, 196)
        implicitHeight: Math.min(350, control.count * 35) + 12
        margins: 8; padding: 6
        background: GlassPane {
            floating: !control.inPanel
            interactive: true
            density: .64
            radius: 16
        }
        contentItem: ListView {
            clip: true
            model: control.delegateModel
            currentIndex: control.highlightedIndex
            boundsBehavior: Flickable.StopAtBounds
            highlightMoveDuration: 0
            ScrollBar.vertical: ScrollBar {
                width: 7; padding: 1
                policy: size < 1 ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                contentItem: Rectangle { radius: 3; color: parent.pressed ? "#95ecff" : "#87919f" }
            }
        }
    }
}
