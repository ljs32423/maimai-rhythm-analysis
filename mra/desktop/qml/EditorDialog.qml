import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    parent: Overlay.overlay
    modal: true
    focus: true
    closePolicy: dirty ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
    width: Math.min(780, parent.width - 48)
    height: Math.min(590, parent.height - 48)
    padding: 24
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 14 * prefs.fontFactor

    signal saved()
    property string songId
    property int difficulty
    property string songTitle
    property string revision
    property string defaultMeter
    property bool meterChanged: false
    readonly property bool dirty: meterChanged
    property string error
    property string notice
    property string difficultyLabel
    ListModel { id: sections }

    function show(songId, difficulty, title) {
        panel.songId = songId
        panel.difficulty = difficulty
        panel.songTitle = title
        notice = ""
        apply(editor.loadChart(songId, difficulty, 0))
        open()
    }

    function apply(result) {
        error = result.error || ""
        revision = result.revision || ""
        difficultyLabel = result.label || ""
        sections.clear()
        if (!error) {
            defaultMeter = result.default
            for (let row of result.sections) {
                sections.append({beat: String(row.start_beat), meter: row.signature,
                                 confidence: row.confidence, source: row.source})
            }
        }
        meterChanged = false
    }

    function save() {
        if (!revision) return
        let points = []
        for (let i = 0; i < sections.count; ++i) {
            const row = sections.get(i)
            if (!row.beat.trim() || !row.meter.trim()) {
                error = "请填写第 " + (i + 1) + " 行的起始拍和拍号。"
                return
            }
            points.push({start_beat: row.beat, signature: row.meter,
                         source: row.source, confidence: row.confidence})
        }
        let result = editor.saveChart(songId, difficulty, 0, revision, {default: defaultMeter, sections: points})
        if (result.error) { error = result.error; return }
        apply(result)
        notice = "拍号已保存。"
        saved()
    }

    function leave() {
        if (dirty) confirmDiscard.open()
        else close()
    }

    function editPoint(index, key, value) {
        sections.setProperty(index, key, value)
        sections.setProperty(index, "source", "manual")
        sections.setProperty(index, "confidence", 1.0)
        meterChanged = true
    }

    component Caption: Text {
        font.family: "Microsoft YaHei UI"
        color: panel.muted
        font.pixelSize: 13 * prefs.fontFactor
        textFormat: Text.PlainText
    }

    component Cell: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        implicitHeight: 36
        leftPadding: 12
        color: "#f1f4fa"
        font.family: "Consolas"
        font.pixelSize: 16 * prefs.fontFactor
        selectByMouse: true
        background: Rectangle {
            color: panel.well
            border.color: parent.activeFocus ? panel.accent : panel.line
            radius: 10
        }
    }

    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            spacing: 12
            Caption { text: "编辑拍号"; color: "#f1f4fa"; font.pixelSize: 21 * prefs.fontFactor; font.bold: true }
            Caption {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                text: panel.songTitle
            }
            Caption { text: panel.difficultyLabel; color: panel.accent; font.bold: true }
        }
        Caption { text: "以四分音符为一拍，起始拍从 0 开始递增。" }
        ColumnLayout {
            visible: !!panel.revision
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8
            RowLayout {
                spacing: 12
                Caption { Layout.preferredWidth: 40; text: "序号" }
                Caption { Layout.fillWidth: true; Layout.preferredWidth: 1; text: "起始拍" }
                Caption { Layout.fillWidth: true; Layout.preferredWidth: 1; text: "拍号" }
                Item { Layout.preferredWidth: 80 }
            }
            ListView {
                id: meterList
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                spacing: 8
                model: sections
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}
                delegate: RowLayout {
                    required property int index
                    required property string beat
                    required property string meter
                    width: meterList.width - 12
                    spacing: 12
                    Caption { Layout.preferredWidth: 40; text: index + 1 }
                    Cell {
                        text: beat
                        Accessible.name: "起始拍"
                        validator: RegularExpressionValidator { regularExpression: /[0-9]*\.?[0-9]*/ }
                        onTextEdited: panel.editPoint(index, "beat", text)
                    }
                    Cell {
                        text: meter
                        Accessible.name: "拍号"
                        validator: RegularExpressionValidator { regularExpression: /[0-9]*\/?[0-9]*/ }
                        onTextEdited: panel.editPoint(index, "meter", text)
                    }
                    ActionButton {
                        text: "移除"
                        flat: true
                        enabled: sections.count > 1
                        Layout.preferredWidth: 68
                        onClicked: { sections.remove(index); panel.meterChanged = true }
                    }
                }
            }
            ActionButton {
                glyph: "plus"
                text: "添加拍号变化"
                onClicked: {
                    sections.append({beat: "", meter: "", source: "manual", confidence: 1.0})
                    panel.meterChanged = true
                    Qt.callLater(meterList.positionViewAtEnd)
                }
            }
        }
        Caption {
            visible: !panel.revision
            Layout.fillWidth: true
            Layout.fillHeight: true
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            text: "无法读取谱面"
        }
        RowLayout {
            spacing: 10
            Caption {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                color: panel.error ? "#ff979d" : panel.dirty ? "#f4c574" : panel.accent
                text: panel.error || (panel.dirty ? "有未保存的修改" : panel.notice)
            }
            ActionButton { text: "关闭"; onClicked: panel.leave() }
            ActionButton {
                text: "保存拍号"
                enabled: !!panel.revision
                highlighted: true
                onClicked: panel.save()
            }
        }
    }

    Shortcut { sequences: [StandardKey.Save]; enabled: panel.opened && !confirmDiscard.visible; onActivated: panel.save() }
    Shortcut { sequence: "Escape"; enabled: panel.opened && panel.dirty && !confirmDiscard.visible; onActivated: panel.leave() }
    GlassPopup {
        id: confirmDiscard
        parent: Overlay.overlay
        modal: true
        focus: true
        padding: 20
        contentItem: ColumnLayout {
            spacing: 18
            Caption { text: "放弃本次未保存的修改？"; color: "#f1f4fa"; font.pixelSize: 16 * prefs.fontFactor }
            RowLayout {
                spacing: 12
                ActionButton {
                    text: "放弃修改"
                    onClicked: {
                        confirmDiscard.close()
                        panel.close()
                    }
                }
                ActionButton { text: "继续编辑"; highlighted: true; onClicked: confirmDiscard.close() }
            }
        }
    }
}
