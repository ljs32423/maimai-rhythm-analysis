import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: panel
    objectName: "navigationPopup"
    required property var player
    required property var strip
    readonly property int count: player.song.measureCount || 0
    focus: true; padding: 16
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    background: Rectangle { color: "#121621"; border.color: "#354052"; radius: 14 }

    onOpened: {
        target.text = String(strip.measure)
        target.forceActiveFocus()
        target.selectAll()
    }
    onClosed: player.forceActiveFocus()
    function go(number) {
        if (number < 1 || number > count) return
        close()
        player.jumpMeasure(number)
    }
    component Jump: ActionButton {
        required property string kind
        required property int direction
        Layout.fillWidth: true
        implicitHeight: 32
        font.pixelSize: 12
        onClicked: {
            panel.close()
            panel.player.jumpEvent(kind, direction)
        }
    }
    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Ink { text: "小节定位"; font.pixelSize: 16; font.bold: true }
            Item { Layout.fillWidth: true }
            Ink { text: "Shift + ← / →  前后小节"; color: "#99a7bc"; font.pixelSize: 12 }
            ActionButton { glyph: "close"; hint: "关闭"; flat: true; implicitHeight: 28; onClicked: panel.close() }
        }
        RowLayout {
            spacing: 8
            TextField {
                id: target
                objectName: "measureTarget"
                Accessible.name: "目标小节"
                Layout.fillWidth: true
                Layout.preferredHeight: 36
                selectByMouse: true; leftPadding: 12
                font.pixelSize: 16; color: "#f5f7fb"
                validator: IntValidator { bottom: 1; top: Math.max(1, panel.count) }
                onAccepted: if (acceptableInput) panel.go(Number(text))
                background: Rectangle {
                    color: "#090e16"; radius: 8
                    border.color: !target.acceptableInput ? "#e47f88" : target.activeFocus ? "#49d7ff" : "#343e52"
                }
            }
            Ink { text: "/  " + panel.count; color: "#a3afc2" }
            ActionButton {
                text: "跳转"; highlighted: true; enabled: target.acceptableInput
                onClicked: panel.go(Number(target.text))
            }
        }
        RowLayout {
            spacing: 5
            Jump { text: "上个变速"; kind: "bpm"; direction: -1; hint: "Ctrl + ←" }
            Jump { text: "下个变速"; kind: "bpm"; direction: 1; hint: "Ctrl + →" }
            Jump { text: "上个扫键"; kind: "sweep"; direction: -1; hint: "Alt + ←" }
            Jump { text: "下个扫键"; kind: "sweep"; direction: 1; hint: "Alt + →" }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: "#283142" }
        RowLayout {
            Ink { text: "小节书签"; font.bold: true }
            Item { Layout.fillWidth: true }
            ActionButton {
                implicitHeight: 28; flat: true
                text: (panel.player.marked ? "移除第 " : "标记第 ") + panel.strip.measure + " 小节"
                hint: "Ctrl + B"; glyph: panel.player.marked ? "minus" : "plus"
                onClicked: panel.player.toggleBookmark()
            }
        }
        ScrollView {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(95, Math.max(36, markList.implicitHeight))
            visible: panel.player.bookmarks.length > 0
            clip: true
            contentWidth: availableWidth
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            Flow {
                id: markList
                width: parent.width - 12
                spacing: 5
                Repeater {
                    model: panel.player.bookmarks
                    ActionButton {
                        required property int modelData
                        text: String(modelData)
                        implicitHeight: 30
                        checked: panel.strip.measure === modelData
                        hint: "跳至第 " + modelData + " 小节"
                        onClicked: panel.go(modelData)
                    }
                }
            }
        }
        Ink {
            visible: !panel.player.bookmarks.length
            color: "#99a7bc"; text: "按 Ctrl + B 标记当前小节，再点书签返回。"
        }
    }
}
