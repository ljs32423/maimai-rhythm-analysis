import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: panel
    objectName: "libraryFilters"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 502; padding: 24
    modal: true; focus: true
    property var applied: ({})
    property string summary: ""
    signal filtered()
    readonly property var types: ["不限", "标准", "DX"]
    readonly property var charts: ["不限", "EASY", "BASIC", "ADVANCED", "EXPERT", "MASTER", "Re:MASTER", "UTOPIA"]
    readonly property bool validRange: (!levelMin.text || !levelMax.text || Number(levelMin.text) <= Number(levelMax.text))
                                      && (!bpmMin.text || !bpmMax.text || Number(bpmMin.text) <= Number(bpmMax.text))
    background: Rectangle { color: "#151b25"; radius: 16; border.color: "#343d4b" }
    Overlay.modal: Rectangle { color: "#9904070e" }

    function load(values) {
        typeBox.currentIndex = Math.max(0, types.indexOf(values.type))
        chartBox.currentIndex = values.difficulty || 0
        levelMin.text = values.levelMin || ""
        levelMax.text = values.levelMax || ""
        bpmMin.text = values.bpmMin || ""
        bpmMax.text = values.bpmMax || ""
    }
    function reset() {
        load({})
        apply()
    }
    function apply() {
        let values = {}, descriptions = []
        if (typeBox.currentIndex > 0) {
            values.type = typeBox.currentText
            descriptions.push(values.type)
        }
        if (chartBox.currentIndex > 0) {
            values.difficulty = chartBox.currentIndex
            descriptions.push(chartBox.currentText)
        }
        for (const pair of [[levelMin, levelMax, "level", "定数"], [bpmMin, bpmMax, "bpm", "BPM"]]) {
            const low = pair[0].text, high = pair[1].text
            if (!low && !high) continue
            if (low) values[pair[2] + "Min"] = low
            if (high) values[pair[2] + "Max"] = high
            descriptions.push(pair[3] + " " + (low && high ? low + " – " + high : low ? "≥ " + low : "≤ " + high))
        }
        applied = values
        summary = descriptions.join("   ·   ")
        library.setFilters(values)
        filtered()
        close()
    }
    onAboutToShow: load(applied)

    component RangeField: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 125; Layout.preferredHeight: 38
        font.pixelSize: 14; leftPadding: 12; selectByMouse: true
        color: "#edf2fa"; placeholderTextColor: "#778599"
        validator: RegularExpressionValidator { regularExpression: /[0-9]{1,4}(\.[0-9]{1,2})?/ }
        background: Rectangle {
            radius: 8; color: "#10151e"
            border.color: parent.activeFocus ? "#49d7ff" : "#303743"
        }
    }
    component Choice: ComboBox {
        Layout.fillWidth: true
        Layout.columnSpan: 3
        Layout.preferredHeight: 38
        leftPadding: 12
        palette.buttonText: "#edf2fa"; palette.text: "#edf2fa"
        palette.base: "#1e2836"; palette.window: "#1e2836"; palette.highlight: "#315268"
        background: Rectangle { radius: 8; color: "#10151e"; border.color: "#303743" }
    }
    contentItem: ColumnLayout {
        spacing: 18
        RowLayout {
            Ink { text: "筛选歌曲"; font.bold: true; font.pixelSize: 20 }
            Item { Layout.fillWidth: true }
            ActionButton { glyph: "close"; flat: true; hint: "关闭"; onClicked: panel.close() }
        }
        GridLayout {
            columns: 4; columnSpacing: 12; rowSpacing: 12
            Ink { text: "谱面类型"; Layout.preferredWidth: 80 }
            Choice { id: typeBox; objectName: "filterType"; model: panel.types; Accessible.name: "谱面类型" }
            Ink { text: "难度" }
            Choice { id: chartBox; objectName: "filterDifficulty"; model: panel.charts; Accessible.name: "难度" }
            Ink { text: "定数" }
            RangeField { id: levelMin; objectName: "levelMin"; placeholderText: "最低"; Accessible.name: "最低定数" }
            Ink { text: "—"; color: "#778599" }
            RangeField { id: levelMax; objectName: "levelMax"; placeholderText: "最高"; Accessible.name: "最高定数" }
            Ink { text: "BPM" }
            RangeField { id: bpmMin; objectName: "bpmMin"; placeholderText: "最低"; Accessible.name: "最低 BPM" }
            Ink { text: "—"; color: "#778599" }
            RangeField { id: bpmMax; objectName: "bpmMax"; placeholderText: "最高"; Accessible.name: "最高 BPM" }
        }
        Ink {
            Layout.fillWidth: true
            color: panel.validRange ? "#98a7ba" : "#ff92a2"
            text: panel.validRange ? "留空表示不限。定数按谱面数值筛选，BPM 取歌曲标注值。" : "最低值不能大于最高值。"
        }
        RowLayout {
            ActionButton { text: "重置"; flat: true; onClicked: panel.reset() }
            Item { Layout.fillWidth: true }
            ActionButton { text: "取消"; onClicked: panel.close() }
            ActionButton {
                objectName: "applyFilters"
                text: "应用筛选"; highlighted: true
                enabled: panel.validRange && [levelMin, levelMax, bpmMin, bpmMax].every(f => !f.text || f.acceptableInput)
                onClicked: panel.apply()
            }
        }
    }
}
