import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Mra 1.0

GlassPopup {
    id: panel
    objectName: "coverPicker"
    required property var player
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: Math.min(960, parent.width - 64)
    padding: 24
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape

    property bool manual: false
    property real playhead: 0
    readonly property var point: preview.selection
    readonly property bool hasPrevious: point.index > 0
    readonly property bool hasNext: point.index + 1 < point.count

    function show(index) {
        if (!player.canChooseCover) return
        playhead = player.chartMs / 1000
        manual = index >= 0 || desk.coverStart != null
        const ready = index >= 0 ? preview.select(index)
                    : manual ? preview.seek(desk.coverStart) : preview.automatic()
        if (!ready) {
            player.message("当前谱面没有可选的节奏点")
            return
        }
        if (player.playing) player.toggle()
        open()
    }
    function step(delta) {
        if (preview.select(point.index + delta)) manual = true
    }
    function save(exportImages) {
        if (!desk.setCoverStart(manual ? point.index : -1)) return
        close()
        if (exportImages) player.exportCovers()
        else player.message(manual ? "已保存封面起点 · " + stamp(point.seconds) : "已恢复自动选段")
    }
    function stamp(seconds) {
        const ms = Math.round(seconds * 1000)
        return player.stamp(ms) + "." + String(ms % 1000).padStart(3, "0")
    }
    Shortcut { sequence: "Left"; enabled: panel.opened; onActivated: panel.step(-1) }
    Shortcut { sequence: "Right"; enabled: panel.opened; onActivated: panel.step(1) }

    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            spacing: 16
            Ink { text: "封面选段"; font.pixelSize: 20; font.bold: true }
            Ink {
                Layout.fillWidth: true
                text: (panel.player.song.title || "") + "   ·   " + (panel.player.song.difficultyName || "")
                color: panel.muted
            }
            ActionButton { flat: true; glyph: "close"; hint: "取消"; onClicked: panel.close() }
        }
        RowLayout {
            spacing: 10
            ActionButton {
                objectName: "coverAuto"
                text: "自动选取"; glyph: "wave"; checked: !panel.manual
                hint: "选取当前难度中节奏最复杂的五拍"
                onClicked: if (preview.automatic()) panel.manual = false
            }
            ActionButton {
                objectName: "coverHere"
                text: "从播放位置选取"; glyph: "recent"
                enabled: panel.player.hasMedia
                hint: "以播放位置附近最近的节奏点为起点"
                onClicked: if (preview.seek(panel.playhead)) panel.manual = true
            }
            Item { Layout.fillWidth: true }
            Ink { text: panel.manual ? "手动起点" : "自动起点"; color: panel.accent; font.bold: true }
            Ink {
                text: panel.stamp(panel.point.seconds || 0)
                font.family: "Consolas"; font.pixelSize: 18; font.bold: true
            }
            Ink {
                text: "第 " + (panel.point.measure || 1) + " 小节   ·   " + (panel.point.hits || 0) + " 个节奏点"
                color: panel.muted
            }
        }
        CoverStripPreview {
            id: preview
            objectName: "coverStripPreview"
            Layout.fillWidth: true
            Layout.preferredHeight: width / 10
            onChanged: if (panel.visible && selection.index === undefined) panel.close()
        }
        RowLayout {
            spacing: 14
            ActionButton {
                text: "上一个点"; glyph: "back"; autoRepeat: true
                enabled: panel.hasPrevious; onClicked: panel.step(-1)
            }
            Rail {
                id: position
                objectName: "coverPosition"
                Layout.fillWidth: true
                Accessible.name: "封面起点（谱面秒数）"
                from: panel.point.first || 0
                to: panel.point.last || 0
                enabled: panel.point.count > 1
                Binding on value {
                    when: !position.pressed
                    value: panel.point.seconds || 0
                    restoreMode: Binding.RestoreNone
                }
                onMoved: if (preview.seek(value)) panel.manual = true
            }
            ActionButton {
                text: "下一个点"; glyph: "next"; autoRepeat: true
                enabled: panel.hasNext; onClicked: panel.step(1)
            }
        }
        Ink {
            Layout.alignment: Qt.AlignHCenter
            text: "拖动滑块选择起点，按 ← / → 逐点微调。两张封面共用从起点开始的五拍。"
            color: panel.muted
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.line }
        RowLayout {
            spacing: 10
            Ink {
                Layout.fillWidth: true
                text: "为当前难度记住选段，单曲和批量导出时生效。"
                color: panel.muted
            }
            ActionButton { text: "取消"; flat: true; onClicked: panel.close() }
            ActionButton {
                text: "保存并导出封面"; glyph: "picture"
                enabled: desk.coverJob.status !== "running"
                hint: "仅生成两张 JPG，同名时自动编号"
                onClicked: panel.save(true)
            }
            ActionButton { text: "保存选段"; highlighted: true; onClicked: panel.save(false) }
        }
    }
}
