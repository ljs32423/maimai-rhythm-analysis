import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "libraryFilters"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 514; padding: 24
    modal: true; focus: true
    property var applied: ({})
    readonly property var versions: options("全部版本", library.versionOptions, applied.version)
    readonly property var genres: options("全部分类", library.genreOptions, applied.genre)
    readonly property var chips: describe(applied)
    signal filtered()
    readonly property var types: ["不限", "标准", "DX", "宴"]
    readonly property var charts: ["不限", "EASY", "BASIC", "ADVANCED", "EXPERT", "MASTER", "Re:MASTER", "UTOPIA"]
    readonly property bool validRange: (!levelMin.text || !levelMax.text || Number(levelMin.text) <= Number(levelMax.text))
                                      && (!bpmMin.text || !bpmMax.text || Number(bpmMin.text) <= Number(bpmMax.text))

    function options(all, list, selected) {
        // 刷新后即使暂时没有匹配歌曲，也保留已选条件。
        const result = [all, ...list]
        if (selected && !result.includes(selected)) result.push(selected)
        return result
    }
    function describe(values) {
        const result = []
        if (values.version) result.push({ keys: ["version"], label: "版本 " + values.version })
        if (values.genre) result.push({ keys: ["genre"], label: "分类 " + values.genre })
        if (values.type) result.push({ keys: ["type"], label: values.type })
        if (values.difficulty) result.push({ keys: ["difficulty"], label: charts[values.difficulty] })
        for (const [key, title] of [["level", "定数"], ["bpm", "BPM"]]) {
            const low = values[key + "Min"], high = values[key + "Max"]
            if (!low && !high) continue
            result.push({keys: [key + "Min", key + "Max"],
                         label: title + " " + (low && high ? low + " – " + high : low ? "≥ " + low : "≤ " + high)})
        }
        return result
    }
    function load(values) {
        versionBox.model = versions
        genreBox.model = genres
        versionBox.currentIndex = Math.max(0, versions.indexOf(values.version))
        genreBox.currentIndex = Math.max(0, genres.indexOf(values.genre))
        typeBox.currentIndex = Math.max(0, types.indexOf(values.type))
        chartBox.currentIndex = values.difficulty || 0
        levelMin.text = values.levelMin || ""
        levelMax.text = values.levelMax || ""
        bpmMin.text = values.bpmMin || ""
        bpmMax.text = values.bpmMax || ""
    }
    function reset() {
        commit({})
    }
    function remove(keys) {
        const values = Object.assign({}, applied)
        for (const key of keys) delete values[key]
        commit(values)
    }
    function commit(values) {
        applied = values
        library.setFilters(values)
        filtered()
        close()
    }
    function apply() {
        const values = {}
        if (versionBox.currentIndex > 0) values.version = versionBox.currentText
        if (genreBox.currentIndex > 0) values.genre = genreBox.currentText
        if (typeBox.currentIndex > 0) values.type = typeBox.currentText
        if (chartBox.currentIndex > 0) values.difficulty = chartBox.currentIndex
        for (const pair of [[levelMin, levelMax, "level"], [bpmMin, bpmMax, "bpm"]]) {
            const low = pair[0].text, high = pair[1].text
            if (!low && !high) continue
            if (low) values[pair[2] + "Min"] = low
            if (high) values[pair[2] + "Max"] = high
        }
        commit(values)
    }
    onAboutToShow: load(applied)

    component RangeField: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 125; Layout.preferredHeight: 38
        font.pixelSize: 14; leftPadding: 12; selectByMouse: true
        color: "#edf2fa"; placeholderTextColor: "#a1a3ad"
        validator: RegularExpressionValidator { regularExpression: /[0-9]{1,4}(\.[0-9]{1,2})?/ }
        background: Rectangle {
            radius: 8; color: panel.well
            border.color: parent.activeFocus ? panel.accent : panel.line
        }
    }
    component Choice: LibraryChoice {
        inPanel: true
        Layout.fillWidth: true
        Layout.columnSpan: 3
        Layout.preferredHeight: 38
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
            Ink { text: "收录版本"; Layout.preferredWidth: 80 }
            Choice { id: versionBox; objectName: "filterVersion"; Accessible.name: "收录版本" }
            Ink { text: "歌曲分类" }
            Choice { id: genreBox; objectName: "filterGenre"; Accessible.name: "歌曲分类" }
            Ink { text: "谱面类型" }
            Choice { id: typeBox; objectName: "filterType"; model: panel.types; Accessible.name: "谱面类型" }
            Ink { text: "难度" }
            Choice {
                id: chartBox; objectName: "filterDifficulty"; model: panel.charts; Accessible.name: "难度"
                enabled: typeBox.currentText !== "宴"
                opacity: enabled ? 1 : .5
                onEnabledChanged: if (!enabled) currentIndex = 0
            }
            Ink { text: "定数" }
            RangeField { id: levelMin; objectName: "levelMin"; placeholderText: "最低"; Accessible.name: "最低定数" }
            Ink { text: "—"; color: "#a1a3ad" }
            RangeField { id: levelMax; objectName: "levelMax"; placeholderText: "最高"; Accessible.name: "最高定数" }
            Ink { text: "BPM" }
            RangeField { id: bpmMin; objectName: "bpmMin"; placeholderText: "最低"; Accessible.name: "最低 BPM" }
            Ink { text: "—"; color: "#a1a3ad" }
            RangeField { id: bpmMax; objectName: "bpmMax"; placeholderText: "最高"; Accessible.name: "最高 BPM" }
        }
        Ink {
            Layout.fillWidth: true
            color: panel.validRange ? panel.muted : "#ff92a2"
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
