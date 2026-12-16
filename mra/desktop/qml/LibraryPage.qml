import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: page
    property bool canReturn: false
    signal choose(string key, int difficulty)
    signal settings()
    signal browse()
    signal importRequested()
    signal showQueue()
    signal showExport()

    readonly property color muted: "#c5c8d0"
    readonly property color cyan: "#95ecff"
    readonly property var colors: ["#95ecff", "#73d9ff", "#b2f180", "#ffdb73",
                                   "#ff999e", "#dda4ff", "#f6e9ff", "#ffa9d0"]
    property string query: ""
    property string collection: ""
    readonly property bool menuOpen: filters.visible || !!(grid.headerItem && grid.headerItem.choosing)
    readonly property bool restricted: !!collection || !!query || filters.chips.length > 0
    readonly property var sorts: [
        ["", "默认顺序"], ["version", "收录版本"], ["title", "曲名"], ["artist", "艺术家"],
        ["bpm", "BPM"], ["level", "谱面定数"], ["genre", "歌曲分类"], ["chart_type", "谱面类型"],
        ["charts", "谱面数量"], ["short_id", "歌曲编号"]
    ]
    property int sortIndex: 0
    property bool descending: false
    readonly property string sortKey: sorts[sortIndex][0]
    readonly property bool selecting: batchExport.mode === "selecting"
    readonly property bool hasQueue: batchExport.running || batchExport.mode === "finished"

    function showCollection(name) {
        collection = name
        library.showCollection(name)
        grid.positionViewAtBeginning()
    }
    function sortBy(index, reverse) {
        sortIndex = index
        descending = reverse
        library.setSort(sortKey, reverse)
        grid.positionViewAtBeginning()
    }
    function resetSearch() {
        showCollection("")
        filters.reset()
        if (grid.headerItem) grid.headerItem.clearSearch()
    }
    LibraryFilters {
        id: filters
        onFiltered: grid.positionViewAtBeginning()
    }

    function focusSearch() {
        grid.positionViewAtBeginning()
        if (grid.headerItem) grid.headerItem.focusSearch()
    }
    function showImported() {
        if (sortIndex || descending) sortBy(0, false)
        resetSearch()
        grid.positionViewAtBeginning()
    }
    function openSong(key, difficulty) {
        grid.forceActiveFocus()
        if (selecting) batchExport.toggle(key, difficulty || 0)
        else page.choose(key, difficulty || 0)
    }

    component ToolbarButton: ActionButton {
        id: tool
        implicitHeight: 42
        implicitWidth: contentItem.implicitWidth + 34
        font.pixelSize: 14
        font.weight: Font.DemiBold
        background: GlassPane {
            radius: tool.height / 2
            interactive: true
            selected: tool.visualFocus || tool.checked
        }
    }
    component ImportButton: ActionButton {
        text: desk.importing ? "导入中…" : "导入歌曲"
        glyph: "plus"
        highlighted: true
        font.pixelSize: 14; font.bold: true
        implicitHeight: 42
        implicitWidth: contentItem.implicitWidth + 36
        enabled: !desk.scanning && !desk.importing
        onClicked: page.importRequested()
    }

    // GridView 只实例化视口附近的卡片，直接滚动到任意结果，无需逐页展开。
    GridView {
        id: grid
        objectName: "library"
        readonly property int columns: Math.max(1, Math.floor(width / 308))
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: 8
        width: Math.max(1, Math.min(1616, parent.width - 48))
        height: parent.height - (selectionBar.visible ? selectionBar.height + 20 : 0)
        cellWidth: Math.floor(width / columns)
        cellHeight: 204
        model: library
        clip: true
        reuseItems: true
        currentIndex: -1
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {
            parent: page
            anchors.top: grid.top; anchors.right: grid.right
            anchors.bottom: grid.bottom; anchors.bottomMargin: 50
            width: 10
            minimumSize: Math.min(1, 36 / Math.max(1, height))
        }
        Keys.onReturnPressed: if (currentItem) page.openSong(currentItem.songKey)
        Keys.onEnterPressed: if (currentItem) page.openSong(currentItem.songKey)
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
                if (event.key === Qt.Key_Home) positionViewAtBeginning()
                else positionViewAtEnd()
                event.accepted = true
            }
        }
        delegate: Item {
            id: card
            required property string songName
            required property string artistName
            required property string chartType
            required property string songKey
            required property string songBpm
            required property string songVersion
            required property string songGenre
            required property string songNumber
            required property int matchedChart
            required property string artwork
            required property var badges
            required property bool favorite
            width: grid.cellWidth - 16
            height: grid.cellHeight - 16
            readonly property var picks: page.selecting && batchExport.count ? batchExport.picked(songKey) : []
            Accessible.role: Accessible.Button
            Accessible.name: songName + "  " + chartType + "  " + artistName + "  " + songVersion
            Accessible.onPressAction: page.openSong(songKey)
            MouseArea {
                anchors.fill: parent
                cursorShape: Qt.PointingHandCursor
                onClicked: page.openSong(card.songKey)
            }
            GlassPane {
                id: tile
                width: parent.width; height: parent.height
                y: effects && (hot || card.activeFocus) ? -3 : 0
                interactive: true
                selected: !!card.picks.length || card.activeFocus
                Behavior on y { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                Artwork {
                    id: jacket
                    x: 14; y: 14; width: 100; height: width
                    source: card.artwork
                }
                Column {
                    id: labels
                    anchors.left: jacket.right; anchors.leftMargin: 12
                    anchors.right: parent.right; anchors.rightMargin: 14
                    anchors.verticalCenter: jacket.verticalCenter
                    spacing: 3
                    Ink {
                        width: parent.width
                        text: card.songName
                        color: "#ffffff"
                        font.pixelSize: 16; font.bold: true
                        wrapMode: Text.Wrap; maximumLineCount: 2
                        HoverHandler { id: titleHover }
                        ToolTip.visible: truncated && titleHover.hovered
                        ToolTip.text: text; ToolTip.delay: 500
                    }
                    Ink {
                        width: parent.width
                        color: page.muted; font.pixelSize: 13
                        text: card.artistName || "未知艺术家"
                        HoverHandler { id: artistHover }
                        ToolTip.visible: truncated && artistHover.hovered
                        ToolTip.text: text; ToolTip.delay: 500
                    }
                    Ink {
                        objectName: "versionLabel"
                        width: parent.width
                        text: page.sortKey === "genre" ? card.songGenre
                              : page.sortKey === "short_id" && card.songNumber ? "#" + card.songNumber + "   ·   " + card.songVersion
                              : card.songVersion
                        font.pixelSize: 12; font.weight: Font.DemiBold
                        color: page.cyan
                        HoverHandler { id: versionHover }
                        ToolTip.visible: versionHover.hovered
                        ToolTip.text: card.songVersion + "   ·   " + card.songGenre
                                      + (card.songNumber ? "   ·   #" + card.songNumber : "")
                        ToolTip.delay: 400
                    }
                    Row {
                        id: details
                        spacing: 8
                        Rectangle {
                            id: typeBadge
                            readonly property bool dx: card.chartType === "DX"
                            readonly property color tint: dx ? "#ffcd84" : card.chartType === "宴" ? "#ffa9d0" : "#95e2ff"
                            visible: !!card.chartType
                            width: 39; height: 20; radius: 6
                            color: Qt.alpha(tint, .14)
                            border.color: Qt.alpha(tint, .36)
                            Ink {
                                objectName: "chartTypeLabel"
                                anchors.centerIn: parent
                                text: card.chartType
                                color: typeBadge.tint
                                font.pixelSize: 11; font.weight: Font.ExtraBold
                            }
                        }
                        Ink {
                            width: Math.max(20, parent.parent.width - (typeBadge.visible ? 46 : 0) - 30)
                            height: 20
                            color: page.muted
                            font.pixelSize: 12; font.weight: Font.DemiBold
                            text: "BPM " + card.songBpm
                        }
                    }
                }
                ActionButton {
                    objectName: "favoriteButton"
                    anchors.right: parent.right; anchors.rightMargin: 10
                    y: labels.y + details.y + (details.height - height) / 2
                    width: 32; height: 32; flat: true
                    glyph: card.favorite ? "favorite" : "star"
                    hint: card.favorite ? "取消收藏" : "收藏歌曲"
                    ink: card.favorite ? "#ffcc62" : hovered ? "white" : "#cbd0d8"
                    onClicked: prefs.toggleFavorite(card.songKey)
                }
                Row {
                    id: pills
                    x: 14; width: tile.width - 28
                    anchors.bottom: parent.bottom; anchors.bottomMargin: 14
                    spacing: card.badges.length > 5 ? 4 : 6
                    readonly property real badgeWidth: (width + spacing) / Math.max(1, card.badges.length) - spacing
                    readonly property var shortNames: ["", "EAS", "BAS", "ADV", "EXP", "MAS", "Re:M", "UTO"]
                    Repeater {
                        model: card.badges
                        Rectangle {
                            id: badge
                            required property var modelData
                            objectName: "difficultyBadge" + modelData.id
                            readonly property color tint: card.chartType === "宴" ? "#ffa9d0" : page.colors[modelData.id] || page.cyan
                            readonly property bool selected: card.picks.includes(modelData.id)
                            readonly property bool matched: card.matchedChart === modelData.id && !page.selecting
                            Accessible.role: page.selecting ? Accessible.CheckBox : Accessible.Button
                            Accessible.name: modelData.name + " " + modelData.level
                            Accessible.checked: selected
                            Accessible.onPressAction: page.openSong(card.songKey, modelData.id)
                            width: pills.badgeWidth; height: 47; radius: 11
                            color: selected ? tint : Qt.alpha(tint, matched || hit.containsMouse ? .27 : .11)
                            border.color: Qt.alpha(tint, matched || hit.containsMouse ? .9 : page.selecting ? .67 : .23)
                            Column {
                                anchors.centerIn: parent; width: parent.width - 4
                                spacing: 1
                                Ink {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: parent.width < 57 && card.chartType !== "宴"
                                          ? pills.shortNames[modelData.id] || modelData.name : modelData.name
                                    color: badge.selected ? "#08101d" : badge.tint
                                    font.pixelSize: 10; font.weight: Font.Bold
                                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: 8
                                }
                                Ink {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: modelData.level
                                    color: badge.selected ? "#08101d" : "#ffffff"
                                    font.pixelSize: 15; font.weight: Font.Bold
                                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10
                                }
                            }
                            MouseArea {
                                id: hit
                                hoverEnabled: true
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: page.openSong(card.songKey, badge.modelData.id)
                            }
                        }
                    }
                }
            }
        }
        header: Item {
            readonly property bool choosing: sortBox.popup.visible
            width: grid.width - 16
            height: heading.y + heading.height + (chips.visible ? chips.implicitHeight + 22 : 14)
            onHeightChanged: if (grid.contentY < 0) Qt.callLater(grid.positionViewAtBeginning)
            function focusSearch() { search.forceActiveFocus(); search.selectAll() }
            function clearSearch() { search.clear() }
            Row {
                anchors.left: parent.left
                y: 18; spacing: 12
                Rectangle {
                    width: 44; height: width; radius: 22
                    gradient: Gradient {
                        GradientStop { position: 0; color: "#a2f7ff" }
                        GradientStop { position: .43; color: "#48bfff" }
                        GradientStop { position: 1; color: "#635bff" }
                    }
                    border.color: "#cdeeffff"
                    Rectangle {
                        anchors.fill: parent; anchors.margins: 4
                        radius: width / 2; color: "#72162c70"; border.color: "#80a1eeff"
                        Glyph {
                            anchors.centerIn: parent
                            width: 24; height: width
                            symbol: "wave"; tint: "#ffffff"
                        }
                    }
                }
                Ink {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "Maimai Rhythm Analysis"
                    color: "#ffffff"
                    font.family: "Segoe UI"
                    font.pixelSize: 26; font.letterSpacing: -.6; font.bold: true
                }
            }
            Row {
                anchors.right: parent.right
                y: 19; spacing: 10
                ToolbarButton { text: "返回分析"; glyph: "return"; visible: page.canReturn; onClicked: page.browse() }
                ToolbarButton {
                    glyph: "refresh"; text: "刷新歌曲"
                    enabled: !desk.scanning && !desk.importing
                    onClicked: desk.scan(true)
                }
                ToolbarButton {
                    objectName: "openSettings"
                    glyph: "settings"; text: "运行设置"; onClicked: page.settings()
                }
                ImportButton { objectName: "importSongsButton" }
            }
            RowLayout {
                id: toolbar
                width: parent.width; height: 44
                y: 80; spacing: 10
                TextField {
                    id: search
                    objectName: "search"
                    Layout.fillWidth: true; Layout.fillHeight: true
                    placeholderText: "搜索曲名、艺术家或谱面，如 DX 14.5"
                    placeholderTextColor: "#bdc0c9"; color: "#ffffff"
                    leftPadding: 50; rightPadding: 98
                    font.pixelSize: 15
                    selectByMouse: true
                    background: GlassPane {
                        radius: height / 2
                        density: .58
                        interactive: true
                        selected: search.activeFocus
                    }
                    Glyph {
                        x: 18; anchors.verticalCenter: parent.verticalCenter
                        width: 21; height: width
                        symbol: "search"; tint: search.activeFocus ? page.cyan : "#eef1f5"
                    }
                    Rectangle {
                        visible: !search.text && !search.activeFocus
                        anchors.right: parent.right; anchors.rightMargin: 16
                        anchors.verticalCenter: parent.verticalCenter
                        width: 64; height: 25; radius: 8
                        color: "#12ffffff"; border.color: "#37ffffff"
                        Ink { anchors.centerIn: parent; font.pixelSize: 12; text: "Ctrl + F" }
                    }
                    ActionButton {
                        anchors.right: parent.right; anchors.rightMargin: 7; anchors.verticalCenter: parent.verticalCenter
                        visible: !!search.text; flat: true; glyph: "close"
                        hint: "清空搜索"
                        onClicked: { search.clear(); search.forceActiveFocus() }
                    }
                    onTextChanged: {
                        page.query = text.trim()
                        library.search(text)
                        grid.positionViewAtBeginning()
                    }
                    onAccepted: if (grid.count) page.openSong(library.keyAt(0))
                    Keys.onEscapePressed: grid.forceActiveFocus()
                }
                ToolbarButton {
                    objectName: "filterSongs"
                    Layout.fillHeight: true
                    glyph: "filter"; text: "筛选"; checked: filters.chips.length > 0
                    onClicked: filters.open()
                }
                ToolbarButton {
                    objectName: "batchButton"
                    Layout.fillHeight: true
                    glyph: "download"
                    checked: page.selecting || desk.exporting
                    text: desk.exporting ? "导出中" : page.hasQueue ? "导出结果"
                        : page.selecting ? "退出多选" : "批量导出"
                    onClicked: {
                        if (desk.exporting && !batchExport.running) page.showExport()
                        else if (page.hasQueue) page.showQueue()
                        else batchExport.selectMode(!page.selecting)
                    }
                }
            }
            RowLayout {
                id: heading
                y: toolbar.y + toolbar.height + 14
                width: parent.width
                spacing: 12
                GlassPane {
                    id: collections
                    implicitWidth: tabs.width + 8; implicitHeight: 44
                    radius: height / 2
                    density: .55
                    readonly property var choices: [["", "全部歌曲", "grid"], ["favorites", "收藏", "star"],
                                                    ["played", "最近播放", "recent"], ["imports", "最近导入", "folder"]]
                    readonly property Item current: buttons.count
                        ? buttons.itemAt(choices.findIndex(option => option[0] === page.collection)) : null
                    Rectangle {
                        anchors.verticalCenter: parent.verticalCenter
                        x: tabs.x + (collections.current ? collections.current.x : 0)
                        width: collections.current ? collections.current.width : 0
                        height: 36; radius: 18
                        border.color: "#80bcf2ff"
                        gradient: Gradient {
                            GradientStop { position: 0; color: "#459cecff" }
                            GradientStop { position: 1; color: "#1630ceff" }
                        }
                        Behavior on x {
                            enabled: collections.effects
                            NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
                        }
                        Behavior on width {
                            enabled: collections.effects
                            NumberAnimation { duration: 160; easing.type: Easing.OutCubic }
                        }
                    }
                    Row {
                        id: tabs
                        anchors.centerIn: parent
                        Repeater {
                            id: buttons
                            model: collections.choices
                            ActionButton {
                                id: tab
                                required property var modelData
                                objectName: "collection_" + modelData[0]
                                text: modelData[1]; glyph: modelData[2]; iconSize: 15
                                checked: page.collection === modelData[0]
                                font.weight: checked ? Font.Bold : Font.Normal
                                flat: true; accent: "#eafcff"
                                background: Rectangle {
                                    radius: height / 2
                                    color: tab.hovered ? "#1bffffff" : "transparent"
                                    border.color: tab.visualFocus ? "#e7f5ff" : "transparent"
                                }
                                onClicked: page.showCollection(modelData[0])
                            }
                        }
                    }
                }
                Ink {
                    Layout.fillWidth: true
                    objectName: "resultCount"
                    color: desk.importing || page.query || filters.chips.length ? page.cyan : page.muted
                    text: desk.importing ? desk.importStatus : desk.scanning ? "正在加载歌曲…"
                        : (page.query || filters.chips.length ? "匹配 " : "共 ") + grid.count + " 首"
                }
                Ink {
                    color: page.muted
                    text: page.sortKey === "level" && heading.width > 1100 ? "按匹配谱面中的最高定数排序" : "排序"
                }
                LibraryChoice {
                    id: sortBox
                    objectName: "sortField"
                    Accessible.name: "排序依据"
                    Layout.preferredWidth: 126
                    model: page.sorts.map(pair => pair[1])
                    currentIndex: page.sortIndex
                    hint: page.sortKey === "level" ? "取匹配谱面中的最高定数，点击歌曲打开高亮谱面" : ""
                    onActivated: index => page.sortBy(index, ["level", "version", "bpm", "charts"].includes(page.sorts[index][0]))
                }
                ActionButton {
                    objectName: "sortDirection"
                    text: page.descending ? "降序" : "升序"
                    glyph: page.descending ? "descending" : "ascending"
                    implicitHeight: 40
                    hint: page.descending ? "切换为升序" : "切换为降序"
                    onClicked: page.sortBy(page.sortIndex, !page.descending)
                }
            }
            Flow {
                id: chips
                visible: filters.chips.length > 0
                anchors.left: parent.left; anchors.top: heading.bottom; anchors.topMargin: 9
                width: parent.width
                spacing: 8
                Repeater {
                    model: filters.chips
                    ActionButton {
                        id: chip
                        required property var modelData
                        objectName: "clear_" + modelData.keys[0]
                        text: fontMetrics.elidedText(modelData.label, Qt.ElideRight, 160)
                        hint: "移除 " + modelData.label
                        glyph: "close"; iconSize: 13
                        implicitHeight: 30; checked: true
                        FontMetrics { id: fontMetrics; font: chip.font }
                        onClicked: filters.remove(modelData.keys)
                    }
                }
                ActionButton {
                    objectName: "resetFilters"
                    text: "清除筛选"; flat: true; implicitHeight: 30
                    onClicked: filters.reset()
                }
            }
        }
        footer: Item {
            width: grid.width - 16
            height: !grid.count ? 225 : 8
            GlassPane {
                visible: !grid.count
                width: parent.width; height: 166
                Column {
                    anchors.centerIn: parent; spacing: 14; width: parent.width - 40
                    Ink {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        color: page.muted; font.pixelSize: 16
                        text: desk.importing ? "正在将歌曲复制到曲库…" : desk.scanning ? "正在加载歌曲…"
                            : page.query ? "没有匹配「" + page.query + "」的歌曲"
                            : filters.chips.length ? "没有符合筛选条件的歌曲"
                            : page.collection === "favorites" ? "点歌曲卡片上的星标，即可加入收藏"
                            : page.collection === "played" ? "播放过的歌曲会显示在这里"
                            : page.collection === "imports" ? "新导入的歌曲会显示在这里"
                            : desk.errorText || "歌曲库为空"
                    }
                    ActionButton {
                        visible: page.restricted && !desk.scanning
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "显示全部歌曲"; onClicked: page.resetSearch()
                    }
                    Ink {
                        visible: actions.visible && !desk.errorText
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: "选择单曲或曲包文件夹。每首歌需包含 maidata.txt 和 track.mp3，导入时会复制到曲库，保留原文件。"
                    }
                    Row {
                        id: actions
                        visible: !desk.scanning && !desk.importing && !page.restricted
                        anchors.horizontalCenter: parent.horizontalCenter
                        spacing: 12
                        ImportButton { visible: !desk.errorText }
                        ToolbarButton {
                            text: desk.errorText ? "重试" : "打开歌曲目录"
                            onClicked: desk.errorText ? desk.scan(true) : desk.openFolder("root")
                        }
                    }
                }
            }
        }
    }
    ActionButton {
        objectName: "backToTop"
        visible: grid.contentY > grid.height / 2
        anchors.right: grid.right; anchors.rightMargin: -12
        anchors.bottom: grid.bottom; anchors.bottomMargin: 14
        width: 26; height: width
        glyph: "top"; highlighted: true
        hint: "回到顶部"
        onClicked: grid.positionViewAtBeginning()
    }
    GlassPane {
        id: selectionBar
        anchors.bottom: parent.bottom; anchors.bottomMargin: 10
        anchors.horizontalCenter: parent.horizontalCenter
        visible: page.selecting || batchExport.running
        width: grid.width - 16; height: 76
        density: .72
        RowLayout {
            anchors.centerIn: parent
            width: parent.width - 36; spacing: 10
            ColumnLayout {
                spacing: 4; Layout.fillWidth: true
                Ink {
                    Layout.fillWidth: true; font.bold: true; font.pixelSize: 15
                    text: batchExport.running ? "批量导出   " + (batchExport.state.done || 0) + " / " + batchExport.count
                        : "已选 " + batchExport.songCount + " 首歌曲  ·  " + batchExport.count + " 张谱面"
                }
                Ink {
                    Layout.fillWidth: true; color: page.muted; font.pixelSize: 12
                    text: batchExport.running ? (batchExport.state.stopping ? "正在停止…" : batchExport.state.step || "")
                        : "点击卡片选择匹配难度（默认 MASTER），点击难度标签可多选。"
                }
            }
            ActionButton {
                visible: page.selecting; text: "清空"; flat: true
                enabled: !!batchExport.count
                onClicked: batchExport.clear()
            }
            ActionButton {
                objectName: "addResults"
                visible: page.selecting; text: "全选搜索结果"
                enabled: !!grid.count && !desk.scanning
                hint: "每首选择一张匹配的谱面"
                onClicked: batchExport.addResults()
            }
            ActionButton {
                visible: page.selecting; text: "退出多选"
                onClicked: batchExport.selectMode(false)
            }
            Ink {
                visible: batchExport.running; color: page.cyan; font.bold: true
                text: Math.floor(100 * (batchExport.state.progress || 0)) + "%"
            }
            ActionButton {
                objectName: "showQueue"
                text: batchExport.running ? "查看进度" : "确认队列"; highlighted: true
                enabled: !!batchExport.count && (!desk.exporting || batchExport.running)
                accent: page.cyan
                onClicked: page.showQueue()
            }
        }
    }
}
