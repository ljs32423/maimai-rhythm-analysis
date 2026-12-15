import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "playbackOptions"
    required property var player
    required property var audio
    readonly property alias volume: level.value
    padding: 15
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    component Choice: ActionButton {
        Layout.fillWidth: true
        font.pixelSize: 12
        implicitHeight: 32
        accent: panel.accent
    }
    component StepButton: ActionButton {
        flat: true
        implicitHeight: 30
        iconSize: 15
    }
    component Separator: Rectangle {
        Layout.fillWidth: true
        height: 1
        color: panel.line
    }

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            spacing: 10
            Ink { text: "播放选项"; font.pixelSize: 15; font.bold: true }
            Ink {
                visible: player.nativeView
                text: "MajdataViewX"
                color: panel.accent
                font.pixelSize: 12
            }
            Item { Layout.fillWidth: true }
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
                value: prefs.initialPlayback.volume
                onMoved: audio.muted = false
            }
            Ink { text: Math.round(level.value * 100) + "%"; Layout.preferredWidth: 40; horizontalAlignment: Text.AlignHCenter }
            ActionButton {
                objectName: "keys"
                enabled: player.nativeView
                glyph: "music"; text: "键音"; flat: true
                checked: player.nativeView && player.viewerKeys
                onClicked: player.viewerKeys = !player.viewerKeys
            }
        }
        Separator {}
        RowLayout {
            enabled: player.nativeView
            opacity: enabled ? 1 : .5
            Ink { text: "音符流速" }
            Item { Layout.fillWidth: true }
            StepButton { glyph: "minus"; enabled: player.speed > 1; hint: "降低流速"; onClicked: player.speed -= .5 }
            Ink { text: player.speed.toFixed(1); font.bold: true; Layout.preferredWidth: 50; horizontalAlignment: Text.AlignHCenter }
            StepButton { glyph: "plus"; enabled: player.speed < 12; hint: "提高流速"; onClicked: player.speed += .5 }
        }
        RowLayout {
            Ink { text: "节奏条缩放" }
            Ink {
                visible: player.stripModel.speedLimited
                text: "已限制滚速"
                font.pixelSize: 12
                color: panel.accent
                ToolTip.visible: speedHint.hovered
                ToolTip.text: "已按最高 BPM 和播放倍速缩小拍距。降低倍速可以放大节奏点。"
                HoverHandler { id: speedHint }
            }
            Item { Layout.fillWidth: true }
            StepButton {
                glyph: "minus"; enabled: player.stripModel.displayZoom > .5; hint: "缩小节奏条"
                onClicked: player.stripModel.adjustZoom(player.stripModel.displayZoom - .1)
            }
            Ink { text: Math.round(player.stripModel.displayZoom * 100) + "%"; font.bold: true; Layout.preferredWidth: 50; horizontalAlignment: Text.AlignHCenter }
            StepButton {
                glyph: "plus"; enabled: player.stripModel.displayZoom < player.stripModel.maxZoom
                hint: "放大节奏条"
                onClicked: player.stripModel.adjustZoom(player.stripModel.displayZoom + .1)
            }
        }
        RowLayout {
            Choice { glyph: "back"; text: "上一首"; onClicked: { panel.close(); player.skip(-1) } }
            Choice { glyph: "next"; text: "下一首"; onClicked: { panel.close(); player.skip(1) } }
        }
        Separator {}
        RowLayout {
            Choice { text: "拍号"; glyph: "edit"; enabled: !player.exporting; onClicked: { panel.close(); player.edit(0) } }
            Choice { text: "扫键标记"; glyph: "edit"; enabled: !player.exporting; onClicked: { panel.close(); player.edit(1) } }
            StepButton { hint: "打开歌曲目录"; glyph: "folder"; onClicked: desk.openFolder("song") }
        }
        Ink { text: "暂停后，右键点击节奏点可增删扫键标记"; font.pixelSize: 12; color: panel.muted }
    }
}
