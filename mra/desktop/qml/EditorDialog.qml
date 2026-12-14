import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: panel
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    focus: true
    closePolicy: dirty ? Popup.NoAutoClose : Popup.CloseOnEscape | Popup.CloseOnPressOutside
    width: Math.min(780, parent.width - 48)
    height: Math.min(590, parent.height - 48)
    padding: 24
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 14
    background: Rectangle { color: "#151a24"; border.color: "#303743"; radius: 16 }
    Overlay.modal: Rectangle { color: "#ab05080e" }
    palette.highlight: "#286054"
    palette.highlightedText: "#f1f4fa"
    palette.text: "#f1f4fa"

    signal saved()
    property string songId
    property int difficulty
    property string songTitle
    property int tab: 0
    property string revision
    property string defaultMeter
    property string baseline
    property bool meterChanged: false
    readonly property bool dirty: tab === 0 ? meterChanged : sweep.text !== baseline
    property string error
    property string notice
    property string difficultyLabel
    property int pendingTab: -1
    ListModel { id: sections }

    function show(songId, difficulty, title, tabIndex) {
        panel.songId = songId
        panel.difficulty = difficulty
        panel.songTitle = title
        load(tabIndex)
        open()
    }

    function load(index) {
        tab = index
        notice = ""
        apply(editor.loadChart(songId, difficulty, tab))
    }

    function apply(result) {
        error = result.error || ""
        revision = result.revision || ""
        difficultyLabel = result.label || ""
        sections.clear()
        if (tab === 0 && !error) {
            defaultMeter = result.default
            for (let row of result.sections) {
                sections.append({beat: String(row.start_beat), meter: row.signature,
                                 confidence: row.confidence, source: row.source})
            }
        }
        meterChanged = false
        baseline = result.content || ""
        if (tab === 1 && !error && !result.exists && !result.saved)
            notice = "已预填 " + result.markers + " 个扫键标记，保存后生效。"
        sweep.text = baseline
        sweep.cursorPosition = 0
        sweepView.contentItem.contentY = 0
        sweepView.contentItem.contentX = 0
    }

    function save() {
        if (!revision) return
        let data = {content: sweep.text}
        if (tab === 0) {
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
            data = {default: defaultMeter, sections: points}
        }
        let result = editor.saveChart(songId, difficulty, tab, revision, data)
        if (result.error) { error = result.error; return }
        apply(result)
        notice = (tab === 1 ? "已保存 " + result.markers + " 个扫键标记。" : "已保存。") + "导出文件需重新生成。"
        saved()
    }

    function leave(next) {
        if (dirty) {
            pendingTab = next
            confirmDiscard.open()
        } else if (next < 0) close()
        else load(next)
    }

    function editPoint(index, key, value) {
        sections.setProperty(index, key, value)
        sections.setProperty(index, "source", "manual")
        sections.setProperty(index, "confidence", 1.0)
        meterChanged = true
    }

    // 谱面按当前拍号一行一小节。头字段、空行和末尾独立的 E 不占小节。
    function numbers(text) {
        let inChart = false
        let n = 0
        return text.split("\n").map(line => {
            if (/^\s*&/.test(line)) {
                inChart = /^\s*&inote_[1-7]=/.test(line)
                line = line.slice(line.indexOf("=") + 1)
                n = 0
            }
            if (!inChart || !line.trim()) return ""
            const body = line.replace(/\([^)]*\)|\{[^}]*\}|\[[^\]]*\]|\s+/g, "")
            if (body.endsWith("E")) inChart = false
            return body === "E" ? "" : String(++n)
        }).join("\n")
    }

    component Caption: Text {
        font.family: "Microsoft YaHei UI"
        color: "#949fb3"
        font.pixelSize: 13
        textFormat: Text.PlainText
    }

    component Cell: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        implicitHeight: 36
        leftPadding: 12
        color: "#f1f4fa"
        font.family: "Consolas"
        font.pixelSize: 16
        selectByMouse: true
        background: Rectangle {
            color: "#10151e"
            border.color: parent.activeFocus ? "#65e6cc" : "#303743"
            radius: 7
        }
    }

    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            spacing: 12
            Caption { text: "谱面编辑"; color: "#f1f4fa"; font.pixelSize: 21; font.bold: true }
            Caption {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                text: panel.songTitle
            }
            Caption { text: panel.difficultyLabel; color: "#65e6cc"; font.bold: true }
        }
        RowLayout {
            spacing: 8
            Repeater {
                model: ["拍号", "扫键标记"]
                ActionButton {
                    required property int index
                    required property string modelData
                    text: modelData
                    flat: panel.tab !== index
                    checked: panel.tab === index
                    onClicked: if (panel.tab !== index) panel.leave(index)
                }
            }
            Item { Layout.fillWidth: true }
            Caption {
                text: panel.tab === 0 ? "以四分音符为一拍，起始拍从 0 开始递增。"
                                      : "仅可增删 /S 标记，保留原谱面。"
            }
        }
        ColumnLayout {
            visible: panel.tab === 0 && !!panel.revision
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
        Rectangle {
            visible: panel.tab === 1 && !!panel.revision
            Layout.fillWidth: true
            Layout.fillHeight: true
            color: "#10151e"
            radius: 9
            border.color: sweep.activeFocus ? "#65e6cc" : "#303743"
            Item {
                id: gutter
                anchors { left: parent.left; top: parent.top; bottom: parent.bottom; margins: 6 }
                width: 41
                clip: true
                TextEdit {
                    y: sweep.topPadding - sweepView.contentItem.contentY
                    width: parent.width - 8
                    font: sweep.font
                    color: "#73849d"
                    horizontalAlignment: Text.AlignRight
                    readOnly: true
                    text: panel.numbers(sweep.text)
                }
            }
            ScrollView {
                id: sweepView
                anchors { left: gutter.right; right: parent.right; top: parent.top; bottom: parent.bottom; margins: 6 }
                clip: true
                TextArea {
                    id: sweep
                    objectName: "sweepText"
                    padding: 6
                    selectByMouse: true
                    color: "#f1f4fa"
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.NoWrap
                    font.family: "Consolas"
                    font.pixelSize: 16
                    background: null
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
                color: panel.error ? "#ff979d" : panel.dirty ? "#f4c574" : "#65e6cc"
                text: panel.error || (panel.dirty ? "有未保存的修改" : panel.notice)
            }
            ActionButton { text: "关闭"; onClicked: panel.leave(-1) }
            ActionButton {
                text: panel.tab === 0 ? "保存拍号" : "保存标记"
                enabled: !!panel.revision
                highlighted: true
                onClicked: panel.save()
            }
        }
    }

    Shortcut { sequences: [StandardKey.Save]; enabled: panel.opened && !confirmDiscard.visible; onActivated: panel.save() }
    Shortcut { sequence: "Escape"; enabled: panel.opened && panel.dirty && !confirmDiscard.visible; onActivated: panel.leave(-1) }
    Popup {
        id: confirmDiscard
        parent: Overlay.overlay
        anchors.centerIn: parent
        modal: true
        focus: true
        padding: 20
        background: Rectangle { color: "#1d2330"; radius: 12; border.color: "#303743" }
        Overlay.modal: Rectangle { color: "#9805080e" }
        contentItem: ColumnLayout {
            spacing: 18
            Caption { text: "放弃本次未保存的修改？"; color: "#f1f4fa"; font.pixelSize: 16 }
            RowLayout {
                spacing: 12
                ActionButton {
                    text: "放弃修改"
                    onClicked: {
                        confirmDiscard.close()
                        if (panel.pendingTab < 0) panel.close()
                        else panel.load(panel.pendingTab)
                    }
                }
                ActionButton { text: "继续编辑"; highlighted: true; onClicked: confirmDiscard.close() }
            }
        }
    }
}
