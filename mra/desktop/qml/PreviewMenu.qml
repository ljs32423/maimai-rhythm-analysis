import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: panel
    objectName: "playbackOptions"
    required property var player
    required property var media
    required property var audio
    readonly property alias volume: level.value
    padding: 15
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    background: Rectangle { color: "#11121a"; border.color: "#303342"; radius: 14 }

    component Choice: ActionButton {
        Layout.fillWidth: true
        font.pixelSize: 12
        implicitHeight: 32
        accent: "#49d7ff"
    }
    component StepButton: ActionButton {
        flat: true
        implicitHeight: 30
        iconSize: 15
    }
    component Separator: Rectangle {
        Layout.fillWidth: true
        height: 1
        color: "#272a38"
    }

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            spacing: 10
            Ink { text: "播放选项"; font.pixelSize: 15; font.bold: true }
            Ink {
                visible: player.nativeView
                text: "MajdataViewX"
                color: "#49d7ff"
                font.pixelSize: 12
            }
            Item { Layout.fillWidth: true }
            StepButton {
                visible: !player.nativeView && liveView.supported && !!player.song.track
                text: "重试 MajdataViewX"
                onClicked: player.switchSource("viewer")
            }
            StepButton { glyph: "close"; hint: "关闭"; onClicked: panel.close() }
        }
        RowLayout {
            StepButton {
                glyph: audio.muted || !level.value ? "mute" : "volume"
                hint: audio.muted ? "取消静音" : "静音"
                onClicked: audio.muted = !audio.muted
            }
            Rail {
                id: level
                objectName: "volume"
                Layout.fillWidth: true
                value: .7
                onMoved: audio.muted = false
            }
            Ink { text: Math.round(level.value * 100) + "%"; Layout.preferredWidth: 40; horizontalAlignment: Text.AlignHCenter }
            ActionButton {
                objectName: "keys"
                enabled: !player.recorded
                glyph: "music"; text: "键音"; flat: true
                checked: player.nativeView ? player.viewerKeys : player.keys
                onClicked: {
                    if (player.nativeView) player.viewerKeys = !player.viewerKeys
                    else if (player.keys) { keySounds.reset(); player.keys = false }
                    else if (keySounds.prepare()) player.keys = true
                    else player.message("未找到 MajdataViewX 的 SFX 音效目录")
                }
            }
        }
        Separator {}
        RowLayout {
            enabled: !player.recorded
            opacity: enabled ? 1 : .5
            Ink { text: "音符流速" }
            Item { Layout.fillWidth: true }
            StepButton { glyph: "minus"; enabled: player.speed > 1; hint: "降低流速"; onClicked: player.speed -= .5 }
            Ink { text: player.speed.toFixed(1); font.bold: true; Layout.preferredWidth: 50; horizontalAlignment: Text.AlignHCenter }
            StepButton { glyph: "plus"; enabled: player.speed < 12; hint: "提高流速"; onClicked: player.speed += .5 }
        }
        RowLayout {
            Ink { text: "节奏条缩放" }
            Item { Layout.fillWidth: true }
            StepButton { glyph: "minus"; enabled: player.zoom > .51; hint: "缩小节奏条"; onClicked: player.zoom -= .1 }
            Ink { text: Math.round(player.zoom * 100) + "%"; font.bold: true; Layout.preferredWidth: 50; horizontalAlignment: Text.AlignHCenter }
            StepButton { glyph: "plus"; enabled: player.zoom < 1.99; hint: "放大节奏条"; onClicked: player.zoom += .1 }
        }
        RowLayout {
            Choice {
                glyph: "loop"
                checked: player.loopA >= 0
                text: player.loopB >= 0 ? "取消循环" : player.loopA >= 0 ? "标记 B" : "A–B 循环"
                enabled: media.seekable
                onClicked: player.mark()
            }
            StepButton {
                visible: player.loopA >= 0 && player.loopB < 0
                glyph: "close"; hint: "清除起点"; onClicked: player.loopA = -1
            }
            Choice { glyph: "back"; text: "上一首"; onClicked: { panel.close(); player.skip(-1) } }
            Choice { glyph: "next"; text: "下一首"; onClicked: { panel.close(); player.skip(1) } }
        }
        Separator {}
        RowLayout {
            Choice { text: "拍号"; glyph: "edit"; onClicked: { panel.close(); player.edit(0) } }
            Choice { text: "扫键标记"; glyph: "edit"; onClicked: { panel.close(); player.edit(1) } }
            StepButton { hint: "打开歌曲目录"; glyph: "folder"; onClicked: desk.openFolder("song") }
        }
    }
}
