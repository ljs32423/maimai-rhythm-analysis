pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "libraryFilters"
    parent: Overlay.overlay
    width: Math.min(912, parent.width - 40); padding: 24
    modal: true; focus: true
    property var applied: ({})
    readonly property var chips: describe(applied)
    signal filtered()
    readonly property var charts: ["", "EASY", "BASIC", "ADVANCED", "EXPERT", "MASTER", "Re:MASTER", "UTOPIA"]
    readonly property bool validRange: (!levelMin.text || !levelMax.text || Number(levelMin.text) <= Number(levelMax.text))
                                      && (!bpmMin.text || !bpmMax.text || Number(bpmMin.text) <= Number(bpmMax.text))

    function options(list, selected) {
        // 刷新后即使暂时没有匹配歌曲，也保留已选条件。
        return [...new Set([...list, ...(selected || [])])]
    }
    function onlyUtage(types) {
        return types && types.length === 1 && types[0] === "宴"
    }
    function describe(values) {
        const result = []
        for (const [key, prefix] of [["version", "版本 "], ["genre", "分类 "], ["type", ""], ["difficulty", ""]]) {
            for (const value of values[key] || [])
                result.push({key, value, label: prefix + (key === "difficulty" ? charts[value] : value)})
        }
        for (const [key, title] of [["level", "定数"], ["bpm", "BPM"]]) {
            const low = values[key + "Min"], high = values[key + "Max"]
            if (!low && !high) continue
            const range = low && high ? low + " – " + high : low ? "≥ " + low : "≤ " + high
            result.push({key, label: title + " " + range})
        }
        return result
    }
    function load(values) {
        versionBox.selected = values.version || []
        genreBox.selected = values.genre || []
        typeBox.selected = values.type || []
        chartBox.selected = values.difficulty || []
        levelMin.text = values.levelMin || ""
        levelMax.text = values.levelMax || ""
        bpmMin.text = values.bpmMin || ""
        bpmMax.text = values.bpmMax || ""
    }
    function reset() {
        commit({})
    }
    function remove(chip) {
        const values = Object.assign({}, applied)
        const key = chip.key
        if (chip.value !== undefined) {
            values[key] = values[key].filter(value => value !== chip.value)
            if (!values[key].length) delete values[key]
        } else {
            delete values[key + "Min"]
            delete values[key + "Max"]
        }
        commit(values)
    }
    function commit(values) {
        if (onlyUtage(values.type)) delete values.difficulty
        applied = values
        library.setFilters(values)
        filtered()
        close()
    }
    function draftValues() {
        const values = {}
        if (versionBox.selected.length) values.version = versionBox.selected
        if (genreBox.selected.length) values.genre = genreBox.selected
        if (typeBox.selected.length) values.type = typeBox.selected
        if (chartBox.selected.length) values.difficulty = chartBox.selected
        for (const pair of [[levelMin, levelMax, "level"], [bpmMin, bpmMax, "bpm"]]) {
            const low = pair[0].text, high = pair[1].text
            if (!low && !high) continue
            if (low) values[pair[2] + "Min"] = low
            if (high) values[pair[2] + "Max"] = high
        }
        if (onlyUtage(values.type)) delete values.difficulty
        return values
    }
    readonly property bool validInput: validRange && [levelMin, levelMax, bpmMin, bpmMax].every(f => !f.text || f.acceptableInput)
    readonly property var draft: draftValues()
    readonly property var versions: options(library.versionOptions, [...(applied.version || []), ...versionBox.selected])
    property int count: 0
    property bool confirmingDelete: false
    onConfirmingDeleteChanged: if (confirmingDelete) deleteTimeout.restart()
    Timer { id: deleteTimeout; interval: 3500; onTriggered: panel.confirmingDelete = false }
    onDraftChanged: if (visible) recount.restart()
    Timer {
        id: recount
        interval: 75
        onTriggered: if (panel.visible && panel.validInput) panel.count = library.previewCount(panel.draft)
    }
    Connections {
        target: library
        function onCatalogChanged() { if (panel.visible) recount.restart() }
    }
    onAboutToShow: {
        load(applied)
        presetBox.currentIndex = 0
        presetName.clear()
        confirmingDelete = false
        count = library.previewCount(applied)
        scroll.contentItem.contentY = 0
    }

    component RangeField: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 125; Layout.preferredHeight: 38
        font.pixelSize: 14 * prefs.fontFactor; leftPadding: 12; selectByMouse: true
        color: "#edf2fa"; placeholderTextColor: "#a1a3ad"
        validator: RegularExpressionValidator { regularExpression: /[0-9]{1,4}(\.[0-9]{1,2})?/ }
        background: Rectangle {
            radius: 8; color: panel.well
            border.color: parent.activeFocus ? panel.accent : panel.line
        }
    }
    component Choices: Flow {
        id: group
        required property var options
        property var selected: []
        property var owner: group
        function toggle(value) {
            const items = owner.selected
            owner.selected = items.includes(value) ? items.filter(item => item !== value) : [...items, value]
        }
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        spacing: 6
        ActionButton {
            visible: group.owner === group
            text: "不限"
            implicitHeight: 32
            checked: !group.enabled || !group.selected.length
            onClicked: group.selected = []
        }
        Repeater {
            model: group.options
            ActionButton {
                id: choice
                required property var modelData
                readonly property string label: typeof modelData === "number" ? panel.charts[modelData] : modelData
                objectName: group.objectName + "_" + label
                FontMetrics { id: metrics; font: choice.font }
                text: metrics.elidedText(label, Qt.ElideRight, 260)
                hint: text === label ? "" : label
                implicitHeight: 32
                implicitWidth: contentItem.implicitWidth + 24
                checked: enabled && group.owner.selected.includes(modelData)
                highlighted: checked
                Accessible.role: Accessible.CheckBox
                Accessible.name: label
                Accessible.checked: checked
                onClicked: group.toggle(modelData)
            }
        }
    }
    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            spacing: 16
            Ink { text: "筛选歌曲"; font.bold: true; font.pixelSize: 20 * prefs.fontFactor }
            Ink { text: "每栏可多选，两个世代共用版本筛选"; color: panel.muted }
            Item { Layout.fillWidth: true }
            ActionButton { glyph: "close"; flat: true; hint: "关闭"; onClicked: panel.close() }
        }
        RowLayout {
            spacing: 10
            Ink { text: "常用筛选"; Layout.preferredWidth: 74 }
            LibraryChoice {
                id: presetBox
                objectName: "filterPresets"
                Layout.preferredWidth: 192; implicitHeight: 36
                inPanel: true; menuScale: panel.scale
                Accessible.name: "载入常用筛选"
                model: ["选择预设", ...prefs.presetNames]
                onActivated: index => {
                    panel.confirmingDelete = false
                    presetName.text = index > 0 ? currentText : ""
                    panel.load(index > 0 ? prefs.preset(currentText) : panel.applied)
                    scroll.contentItem.contentY = 0
                }
            }
            TextField {
                id: presetName
                objectName: "presetName"
                Layout.fillWidth: true; Layout.preferredHeight: 36
                placeholderText: "为当前条件命名"; Accessible.name: placeholderText
                maximumLength: 32; selectByMouse: true; leftPadding: 12
                color: "#edf2fa"; placeholderTextColor: "#a1a3ad"
                onTextChanged: panel.confirmingDelete = false
                background: Rectangle {
                    radius: 8; color: panel.well
                    border.color: presetName.activeFocus ? panel.accent : panel.line
                }
            }
            ActionButton {
                objectName: "savePreset"
                text: prefs.presetNames.includes(presetName.text.trim()) ? "更新预设" : "保存预设"
                enabled: panel.validInput && !!presetName.text.trim() && Object.keys(panel.draft).length > 0
                onClicked: {
                    const name = presetName.text.trim()
                    prefs.savePreset(name, panel.draft)
                    presetBox.currentIndex = prefs.presetNames.indexOf(name) + 1
                    panel.confirmingDelete = false
                }
            }
            ActionButton {
                objectName: "deletePreset"
                enabled: presetBox.currentIndex > 0 && presetBox.currentText === presetName.text.trim()
                text: panel.confirmingDelete ? "确认删除" : "删除预设"
                flat: true
                onClicked: {
                    if (!panel.confirmingDelete) { panel.confirmingDelete = true; return }
                    prefs.removePreset(presetBox.currentText)
                    presetBox.currentIndex = 0
                    presetName.clear()
                }
            }
        }
        RowLayout {
            spacing: 12
            Ink { text: "定数"; Layout.preferredWidth: 72 }
            RangeField { id: levelMin; objectName: "levelMin"; placeholderText: "最低"; Accessible.name: "最低定数" }
            Ink { text: "—"; color: "#a1a3ad" }
            RangeField { id: levelMax; objectName: "levelMax"; placeholderText: "最高"; Accessible.name: "最高定数" }
            Ink { text: "BPM"; Layout.leftMargin: 26 }
            RangeField { id: bpmMin; objectName: "bpmMin"; placeholderText: "最低"; Accessible.name: "最低 BPM" }
            Ink { text: "—"; color: "#a1a3ad" }
            RangeField { id: bpmMax; objectName: "bpmMax"; placeholderText: "最高"; Accessible.name: "最高 BPM" }
        }
        ScrollView {
            id: scroll
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(groups.implicitHeight, Math.max(180, panel.parent.height / Math.max(1, prefs.uiFactor) - 306))
            contentWidth: availableWidth
            clip: true
            ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
            GridLayout {
                id: groups
                width: scroll.availableWidth - 12
                columns: 2; columnSpacing: 12; rowSpacing: 14
                Ink { text: "谱面类型"; Layout.preferredWidth: 72 }
                Choices { id: typeBox; objectName: "filterType"; options: ["标准", "DX", "宴"] }
                Ink { text: "难度" }
                Choices {
                    id: chartBox; objectName: "filterDifficulty"
                    options: [1, 2, 3, 4, 5, 6, 7]
                    enabled: !panel.onlyUtage(typeBox.selected)
                }
                Ink { text: "DX 世代"; Layout.alignment: Qt.AlignTop; Layout.topMargin: 7 }
                Choices {
                    id: versionBox; objectName: "filterVersion"
                    options: panel.versions.filter(v => !library.classicVersions.includes(v))
                }
                Ink { text: "旧框世代"; visible: classic.visible; Layout.alignment: Qt.AlignTop; Layout.topMargin: 7 }
                Choices {
                    id: classic; objectName: "filterClassic"; owner: versionBox
                    options: panel.versions.filter(v => library.classicVersions.includes(v))
                    visible: options.length > 0
                }
                Ink { text: "歌曲分类"; Layout.alignment: Qt.AlignTop; Layout.topMargin: 7 }
                Choices {
                    id: genreBox; objectName: "filterGenre"
                    options: panel.options(library.genreOptions, [...(panel.applied.genre || []), ...selected])
                }
            }
        }
        RowLayout {
            ActionButton { text: "重置"; flat: true; onClicked: { panel.load({}); presetBox.currentIndex = 0; presetName.clear() } }
            Ink {
                Layout.fillWidth: true
                color: panel.validRange ? panel.muted : "#ff92a2"
                text: !panel.validRange ? "最低值不能大于最高值。"
                    : !chartBox.enabled ? "宴谱不区分常规难度。"
                    : "范围留空表示不限，难度和定数需匹配同一张谱面。"
            }
            Ink {
                objectName: "matchCount"
                color: panel.accent; font.bold: true
                text: panel.validInput ? "匹配 " + panel.count + " 首" : "请检查范围"
            }
            ActionButton { text: "取消"; onClicked: panel.close() }
            ActionButton {
                objectName: "applyFilters"
                text: "应用筛选"; highlighted: true
                enabled: panel.validInput
                onClicked: panel.commit(panel.draft)
            }
        }
    }
}
