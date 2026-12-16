import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "playbackOptions"
    required property var player
    required property var audio
    readonly property alias volume: level.value
    readonly property var sweeps: desk.sweepInfo
    readonly property bool canMark: player.canEditSweep && !desk.savingSweep
    padding: 15
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    onClosed: heightInput.focus = false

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
            ActionButton {
                objectName: "playerMovieSettings"
                text: "导出设置"; glyph: "download"; font.pixelSize: 12
                implicitHeight: 30
                onClicked: { panel.close(); player.showMovieSettings() }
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
            Ink { text: "轨道高度" }
            Ink {
                text: Math.round(player.stripModel.height / player.stripModel.baseHeight * 100) + "%"
                color: panel.muted; font.pixelSize: 12
            }
            Item { Layout.fillWidth: true }
            StepButton {
                objectName: "stripHeightMinus"
                glyph: "minus"; hint: "降低 1 px"; autoRepeat: true
                enabled: player.stripModel.height > player.stripModel.minHeightPx
                onClicked: heightInput.apply(-1)
            }
            StripHeightField {
                id: heightInput
                objectName: "stripHeightInput"
                track: player.stripModel
            }
            StepButton {
                objectName: "stripHeightPlus"
                glyph: "plus"; hint: "增加 1 px"; autoRepeat: true
                enabled: player.stripModel.height < player.stripModel.maxHeightPx
                onClicked: heightInput.apply(1)
            }
            StepButton {
                objectName: "resetStripHeight"
                glyph: "refresh"; hint: "恢复默认高度"
                enabled: player.zoom !== 1
                onClicked: player.zoom = 1
            }
        }
        RowLayout {
            Choice { glyph: "back"; text: "上一首"; onClicked: { panel.close(); player.skip(-1) } }
            Choice { glyph: "next"; text: "下一首"; onClicked: { panel.close(); player.skip(1) } }
        }
        Separator {}
        RowLayout {
            Choice { text: "编辑拍号"; glyph: "edit"; enabled: !player.exporting && !desk.savingSweep
                     onClicked: { panel.close(); player.editMeter() } }
            Choice {
                objectName: "chooseCover"
                text: "封面选段"; glyph: "picture"
                enabled: player.canChooseCover
                checked: desk.coverStart != null
                hint: checked ? "已手动选段，点击调整或恢复自动" : "预览或选择封面底部的五拍"
                onClicked: { panel.close(); player.chooseCover(-1) }
            }
            Choice { text: "歌曲目录"; glyph: "folder"; onClicked: desk.openFolder("song") }
        }
        Separator {}
        RowLayout {
            spacing: 8
            Ink {
                text: "扫键标记"; font.bold: true
                SweepShortcuts { enabled: panel.opened && panel.canMark && !heightInput.activeFocus }
            }
            Ink { text: panel.sweeps.count + " 个"; color: panel.accent }
            Item { Layout.fillWidth: true }
            Ink {
                text: !panel.sweeps.editable ? "只读" : desk.savingSweep ? "正在保存…"
                      : panel.sweeps.isAuto ? "自动识别"
                      : (panel.sweeps.count ? "已修正" : "已清空") + " · 自动识别 " + panel.sweeps.autoCount + " 个"
                color: panel.muted
                font.pixelSize: 12
            }
        }
        RowLayout {
            spacing: 6
            enabled: panel.canMark
            Choice {
                objectName: "undoSweep"; text: "撤销"; glyph: "undo"; hint: "撤销  Ctrl + Z"
                enabled: panel.sweeps.canUndo; onClicked: desk.changeSweeps("undo")
            }
            Choice {
                objectName: "redoSweep"; text: "重做"; glyph: "redo"; hint: "重做  Ctrl + Y"
                enabled: panel.sweeps.canRedo; onClicked: desk.changeSweeps("redo")
            }
            Choice {
                objectName: "clearSweeps"; text: "清空"; hint: "清空当前难度的全部扫键标记，可撤销"
                enabled: panel.sweeps.count > 0; onClicked: desk.changeSweeps("clear")
            }
            Choice {
                objectName: "restoreSweeps"; text: "恢复自动识别"; hint: "移除当前难度的人工修正，可撤销"
                enabled: !panel.sweeps.isAuto; onClicked: desk.changeSweeps("auto")
            }
        }
        Ink {
            text: "暂停后右键点击节奏点即可增删标记，修改自动保存"
            font.pixelSize: 12; color: panel.muted
        }
    }
}
