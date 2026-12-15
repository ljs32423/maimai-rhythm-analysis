import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQml.Models

Item {
    id: page
    property bool canReturn: false
    signal choose(string key)
    signal settings()
    signal browse()
    signal importRequested()
    signal showQueue()
    signal showExport()

    readonly property color muted: "#c5c8d0"
    readonly property color cyan: "#95ecff"
    readonly property var colors: ["#95ecff", "#73d9ff", "#b2f180", "#ffdb73",
                                   "#ff999e", "#dda4ff", "#f6e9ff", "#ffa9d0"]
    readonly property int batch: 120
    property int limit: batch
    property string query: ""
    property string collection: ""
    readonly property bool menuOpen: filters.visible
    readonly property bool restricted: !!collection || !!query || !!filters.summary
    readonly property bool selecting: batchExport.mode === "selecting"
    readonly property bool hasQueue: batchExport.running || batchExport.mode === "finished"

    function showCollection(name) {
        collection = name
        limit = batch
        library.showCollection(name)
        grid.positionViewAtBeginning()
    }
    function resetSearch() {
        showCollection("")
        filters.reset()
        if (grid.headerItem) grid.headerItem.clearSearch()
    }
    LibraryFilters {
        id: filters
        onFiltered: { page.limit = page.batch; grid.positionViewAtBeginning() }
    }

    function focusSearch() {
        grid.positionViewAtBeginning()
        if (grid.headerItem) grid.headerItem.focusSearch()
    }
    function showImported() {
        resetSearch()
        grid.positionViewAtBeginning()
    }
    function openSong(key) {
        grid.forceActiveFocus()
        if (selecting) batchExport.toggle(key, 0)
        else page.choose(key)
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

    // 仅把当前页范围加入视图。曲库继续在后台追加时保留已展开页和滚动位置。
    DelegateModel {
        id: songs
        model: library
        filterOnGroup: "listed"
        groups: [DelegateModelGroup { name: "listed"; includeByDefault: false }]
        items.onChanged: showPage()
        function showPage() {
            const n = Math.min(page.limit, items.count)
            if (n) items.addGroups(0, n, "listed")
        }
        delegate: Item {
            id: card
            required property string songName
            required property string artistName
            required property string chartType
            required property string songKey
            required property string songBpm
            required property string artwork
            required property var badges
            required property bool favorite
            width: grid.cellWidth - 16
            height: grid.cellHeight - 16
            readonly property var picks: page.selecting && batchExport.count ? batchExport.picked(songKey) : []
            Accessible.role: Accessible.Button
            Accessible.name: songName + "  " + chartType + "  " + artistName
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
                    x: 16; y: 16; width: 90; height: width
                    source: card.artwork
                }
                Column {
                    id: labels
                    anchors.left: jacket.right; anchors.leftMargin: 14
                    anchors.right: parent.right; anchors.rightMargin: 16
                    anchors.verticalCenter: jacket.verticalCenter
                    spacing: 5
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
                    Row {
                        id: details
                        spacing: 8
                        Rectangle {
                            id: typeBadge
                            readonly property bool dx: card.chartType === "DX"
                            visible: !!card.chartType
                            width: 39; height: 20; radius: 6
                            color: dx ? "#32ffac4f" : "#303bc1ff"
                            border.color: dx ? "#70ffac4f" : "#594ad0ff"
                            Ink {
                                objectName: "chartTypeLabel"
                                anchors.centerIn: parent
                                text: card.chartType
                                color: typeBadge.dx ? "#ffcd84" : "#95e2ff"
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
                    x: 16; width: tile.width - 32
                    anchors.bottom: parent.bottom; anchors.bottomMargin: 16
                    spacing: card.badges.length > 5 ? 4 : 6
                    readonly property real badgeWidth: (width + spacing) / Math.max(4, card.badges.length) - spacing
                    readonly property var shortNames: ["", "EAS", "BAS", "ADV", "EXP", "MAS", "Re:M", "UTO"]
                    Repeater {
                        model: card.badges
                        Rectangle {
                            id: badge
                            required property var modelData
                            objectName: "difficultyBadge" + modelData.id
                            readonly property color tint: page.colors[modelData.id] || page.cyan
                            readonly property bool selected: card.picks.includes(modelData.id)
                            Accessible.role: page.selecting ? Accessible.CheckBox : Accessible.StaticText
                            Accessible.name: modelData.name + " " + modelData.level
                            Accessible.checked: selected
                            Accessible.onPressAction: if (page.selecting) batchExport.toggle(card.songKey, modelData.id)
                            width: pills.badgeWidth; height: 47; radius: 11
                            color: selected ? tint : Qt.alpha(tint, hit.containsMouse ? .27 : .12)
                            border.color: Qt.alpha(tint, page.selecting ? .67 : .23)
                            Column {
                                anchors.centerIn: parent; width: parent.width - 4
                                spacing: 1
                                Ink {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: parent.width < 57 ? pills.shortNames[modelData.id] || modelData.name : modelData.name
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
                                enabled: page.selecting
                                hoverEnabled: enabled
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: batchExport.toggle(card.songKey, badge.modelData.id)
                            }
                        }
                    }
                }
            }
        }
    }

    GridView {
        id: grid
        objectName: "library"
        readonly property int columns: Math.max(1, Math.floor(width / 308))
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: 8
        width: Math.max(1, Math.min(1616, parent.width - 48))
        height: parent.height - (selectionBar.visible ? selectionBar.height + 20 : 0)
        cellWidth: Math.floor(width / columns)
        cellHeight: 202
        model: songs
        clip: true
        reuseItems: true
        currentIndex: -1
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { width: 9 }
        Keys.onReturnPressed: if (currentItem) page.openSong(currentItem.songKey)
        Keys.onEnterPressed: if (currentItem) page.openSong(currentItem.songKey)
        header: Item {
            width: grid.width - 16
            height: heading.y + heading.height + (filters.summary ? 56 : 16)
            onHeightChanged: if (grid.contentY < 0) Qt.callLater(grid.positionViewAtBeginning)
            function focusSearch() { search.forceActiveFocus(); search.selectAll() }
            function clearSearch() { search.clear() }
            Row {
                anchors.left: parent.left
                y: 26; spacing: 13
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
                    font.pixelSize: 29; font.letterSpacing: -.8; font.bold: true
                }
            }
            Row {
                anchors.right: parent.right
                y: 27; spacing: 10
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
                width: parent.width; height: 48
                y: 94; spacing: 12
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
                        page.limit = page.batch
                        library.search(text)
                        grid.positionViewAtBeginning()
                    }
                    onAccepted: if (songs.items.count) page.openSong(library.keyAt(0))
                    Keys.onEscapePressed: grid.forceActiveFocus()
                }
                ToolbarButton {
                    objectName: "filterSongs"
                    Layout.fillHeight: true
                    glyph: "filter"; text: "筛选"; checked: !!filters.summary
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
                x: 2; y: toolbar.y + toolbar.height + 21
                width: parent.width - 2
                spacing: 14
                Ink { text: "歌曲库"; color: "#ffffff"; font.pixelSize: 23; font.bold: true }
                Ink {
                    Layout.fillWidth: true
                    color: desk.importing ? page.cyan : page.muted
                    text: desk.importing ? desk.importStatus : desk.scanning ? "正在加载歌曲…"
                        : grid.count < songs.items.count ? grid.count + " / " + songs.items.count + " 首"
                        : grid.count + " 首"
                }
                GlassPane {
                    id: collections
                    implicitWidth: tabs.width + 8; implicitHeight: 44
                    radius: height / 2
                    density: .55
                    readonly property var choices: [["", "全部", "grid"], ["favorites", "收藏", "star"],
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
            }
            Row {
                visible: !!filters.summary
                anchors.left: parent.left; anchors.top: heading.bottom; anchors.topMargin: 9
                spacing: 12
                Ink { text: filters.summary; color: page.cyan; height: 32 }
                ActionButton {
                    text: "清除筛选"; flat: true; height: 32; iconSize: 13; glyph: "close"
                    onClicked: filters.reset()
                }
            }
        }
        footer: Item {
            width: grid.width - 16
            height: !grid.count ? 225 : more.visible ? 128 : 64
            ToolbarButton {
                id: more
                visible: grid.count < songs.items.count
                anchors.horizontalCenter: parent.horizontalCenter
                y: 6; text: "再显示 120 首"
                onClicked: { page.limit += page.batch; songs.showPage() }
            }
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
                            : filters.summary ? "没有符合筛选条件的歌曲"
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
                enabled: !!songs.items.count && !desk.scanning
                hint: "包含未展开的歌曲，每首选择一张匹配的谱面"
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
