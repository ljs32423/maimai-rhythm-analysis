import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "navigationPopup"
    required property var player
    required property var strip
    readonly property int count: player.song.measureCount || 0
    focus: true; padding: 16
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    onAboutToShow: {
        target.text = String(strip.measure)
        target.focus = true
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
        font.pixelSize: 12 * prefs.fontFactor
        onClicked: {
            panel.close()
            panel.player.jumpEvent(kind, direction)
        }
    }
    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Ink { text: "小节定位"; font.pixelSize: 16 * prefs.fontFactor; font.bold: true }
            Item { Layout.fillWidth: true }
            Ink { text: "Shift + ← / →  前后小节"; color: panel.muted; font.pixelSize: 12 * prefs.fontFactor }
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
                font.pixelSize: 16 * prefs.fontFactor; color: "#f5f7fb"
                validator: IntValidator { bottom: 1; top: Math.max(1, panel.count) }
                onAccepted: if (acceptableInput) panel.go(Number(text))
                background: Rectangle {
                    color: panel.well; radius: 8
                    border.color: !target.acceptableInput ? "#e47f88" : target.activeFocus ? panel.accent : panel.line
                }
            }
            Ink { text: "/  " + panel.count; color: panel.muted }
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
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.line }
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
            color: panel.muted; text: "按 Ctrl + B 标记当前小节，再点书签返回。"
        }
    }
}
