import QtQuick
import QtQuick.Controls
import QtQuick.Effects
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

    readonly property color line: "#2e8d97b5"
    readonly property color muted: "#98a0b7"
    readonly property color accent: "#ff765c"
    readonly property color cyan: "#49d7ff"
    readonly property var colors: ["#49d7ff", "#45c8ff", "#9ade51", "#ffd54f",
                                   "#ff7d7d", "#cf8bff", "#f2ecff"]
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

    component Eyebrow: Ink {
        font.pixelSize: 11; font.letterSpacing: 2.42; font.weight: Font.ExtraBold
        color: page.accent
    }
    component WebButton: Button {
        id: button
        implicitHeight: 42
        implicitWidth: label.implicitWidth + 36
        hoverEnabled: true
        focusPolicy: Qt.TabFocus
        opacity: enabled ? 1 : 0.5
        font.pixelSize: 16; font.weight: Font.ExtraBold
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        contentItem: Ink {
            id: label
            horizontalAlignment: Text.AlignHCenter
            font: button.font
            color: button.highlighted ? "#160c09" : "#f5f7fb"
            text: button.text
        }
        background: Rectangle {
            radius: 11
            color: button.highlighted ? (button.hovered ? "#ff866d" : page.accent)
                                      : (button.hovered ? "#1cffffff" : "#0fffffff")
            border.color: button.visualFocus ? page.cyan : button.highlighted ? "transparent" : page.line
            border.width: button.visualFocus ? 2 : 1
        }
    }
    component ImportButton: WebButton {
        text: desk.importing ? "导入中…" : "导入歌曲"
        highlighted: true
        enabled: !desk.scanning && !desk.importing
        onClicked: page.importRequested()
    }

    // 网页左上与右上的径向渐变只在尺寸变化时重绘。
    Canvas {
        anchors.fill: parent
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onPaint: {
            const ctx = getContext("2d")
            ctx.fillStyle = "#080a10"
            ctx.fillRect(0, 0, width, height)
            function glow(x,y,r,color) {
                const g = ctx.createRadialGradient(x,y,0,x,y,r)
                g.addColorStop(0,color)
                g.addColorStop(1,"transparent")
                ctx.fillStyle = g
                ctx.fillRect(0,0,width,height)
            }
            glow(width*.15, 0, width*.52, "rgba(65,121,255,0.17)")
            glow(width*.88, height*.12, width*.46, "rgba(255,90,110,0.13)")
        }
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
            readonly property bool lit: hover.hovered || activeFocus
            readonly property var picks: page.selecting && batchExport.count ? batchExport.picked(songKey) : []
            Accessible.role: Accessible.Button
            Accessible.name: songName + "  " + chartType + "  " + artistName
            Accessible.onPressAction: page.openSong(songKey)
            HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
            MouseArea {
                anchors.fill: parent
                onClicked: page.openSong(card.songKey)
            }
            Rectangle {
                width: parent.width; height: parent.height
                y: card.lit ? -3 : 0
                radius: 18; color: "#d1161924"
                Behavior on y { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                Rectangle {
                    id: corners
                    anchors.fill: parent
                    radius: parent.radius
                    visible: false
                    layer.enabled: true
                }
                Image {
                    anchors.fill: parent
                    source: card.artwork
                    cache: false
                    asynchronous: true
                    sourceSize: Qt.size(480, 320)
                    fillMode: Image.PreserveAspectCrop
                    clip: true
                    opacity: card.lit ? .5 : .38
                    layer.enabled: true
                    layer.effect: MultiEffect { maskEnabled: true; maskSource: corners }
                    Behavior on opacity { NumberAnimation { duration: 180 } }
                }
                Rectangle {
                    anchors.fill: parent; radius: 18
                    border.color: card.picks.length ? page.cyan : card.lit ? "#7349d7ff" : page.line
                    border.width: card.picks.length ? 2 : 1
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: "#f7080a10" }
                        GradientStop { position: 1; color: "#ad080a10" }
                    }
                }
                Column {
                    x: 19; y: 18; width: parent.width - 38
                    Item {
                        width: parent.width
                        height: title.implicitHeight + 7
                        Ink {
                            id: title
                            width: parent.width - (typeBadge.visible ? typeBadge.width + 10 : 0)
                            text: card.songName
                            color: "#f5f7fb"
                            font.pixelSize: 20; font.bold: true
                            wrapMode: Text.Wrap; maximumLineCount: 2
                            ToolTip.visible: truncated && hover.hovered
                            ToolTip.text: text; ToolTip.delay: 450
                        }
                        Rectangle {
                            id: typeBadge
                            readonly property bool dx: card.chartType === "DX"
                            visible: !!card.chartType
                            anchors.right: parent.right
                            y: 2; width: 46; height: 24; radius: 7
                            color: dx ? "#412819" : "#102c40"
                            border.color: dx ? "#995927" : "#28678a"
                            Ink {
                                objectName: "chartTypeLabel"
                                anchors.centerIn: parent
                                text: card.chartType
                                color: typeBadge.dx ? "#ffb563" : "#78d6ff"
                                font.pixelSize: 12; font.weight: Font.ExtraBold
                            }
                        }
                    }
                    Ink { width: parent.width - 36; color: page.muted; text: card.artistName || "未知艺术家" }
                    Ink { width: parent.width - 36; color: page.muted; text: "BPM " + card.songBpm }
                    Item {
                        width: 1
                        height: Math.max(0, Math.min(23, card.height - parent.y - y - pills.height - 15))
                    }
                    Flow {
                        id: pills
                        width: parent.width
                        spacing: 6
                        readonly property bool compact: card.badges.length > 4 && width < 288
                        Repeater {
                            model: card.badges
                            Rectangle {
                                required property var modelData
                                objectName: "difficultyBadge" + modelData.id
                                readonly property color tint: page.colors[modelData.id] || page.cyan
                                readonly property bool selected: card.picks.includes(modelData.id)
                                width: tag.implicitWidth + (pills.compact ? 7 : 16)
                                height: 25; radius: height / 2
                                color: selected ? tint : Qt.alpha(tint, .14)
                                border.color: page.selecting ? Qt.alpha(tint, .65) : "transparent"
                                Ink {
                                    id: tag
                                    anchors.centerIn: parent
                                    text: modelData.name + " · " + modelData.level
                                    color: parent.selected ? "#08101d" : parent.tint
                                    font.pixelSize: pills.compact ? 10 : 11
                                    font.weight: Font.ExtraBold
                                }
                                MouseArea {
                                    enabled: page.selecting
                                    anchors.fill: parent
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: batchExport.toggle(card.songKey, parent.modelData.id)
                                }
                            }
                        }
                    }
                }
                ActionButton {
                    objectName: "favoriteButton"
                    anchors.right: parent.right; anchors.rightMargin: 19; y: 53
                    width: 32; height: 32; flat: true
                    glyph: card.favorite ? "favorite" : "star"
                    hint: card.favorite ? "取消收藏" : "收藏歌曲"
                    ink: card.favorite ? "#ffcc62" : hovered ? "white" : "#b4bed0"
                    onClicked: prefs.toggleFavorite(card.songKey)
                }
            }
        }
    }

    GridView {
        id: grid
        objectName: "library"
        readonly property int columns: Math.max(1, Math.floor(width / 296))
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: 8
        width: Math.max(1, Math.min(1496, parent.width - 32))
        height: parent.height - (selectionBar.visible ? selectionBar.height : 0)
        cellWidth: Math.floor(width / columns)
        cellHeight: 230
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
            Column {
                id: titleBlock
                y: 42
                spacing: 8
                Eyebrow { text: "LOCAL RHYTHM WORKSPACE" }
                Ink {
                    readonly property int headingSize: Math.round(Math.min(56, Math.max(30, page.width * .04)))
                    text: "Maimai Rhythm Analysis"
                    color: "#f5f7fb"
                    font.family: "Segoe UI"
                    font.pixelSize: headingSize
                    font.letterSpacing: -headingSize * .04
                    font.bold: true
                }
            }
            Ink {
                anchors.right: parent.right
                anchors.bottom: titleBlock.bottom
                anchors.bottomMargin: 3
                color: page.muted
                text: desk.scanning ? "正在读取歌曲…" : "桌面版 · MajdataViewX 实时预览"
            }
            Rectangle {
                id: divider
                y: titleBlock.y + titleBlock.height + 24
                width: parent.width; height: 1; color: page.line
            }
            Rectangle {
                id: toolbar
                width: parent.width; height: 72
                y: divider.y + 25
                color: "#d1161924"; radius: 18; border.color: page.line
                RowLayout {
                    anchors.fill: parent; anchors.margins: 15
                    spacing: 12
                    TextField {
                        id: search
                        objectName: "search"
                        Layout.fillWidth: true; Layout.preferredHeight: 42
                        placeholderText: "搜索曲名、艺术家、谱面，如 DX 14.5"
                        placeholderTextColor: "#80838f"; color: "#f5f7fb"
                        leftPadding: 12; rightPadding: 36
                        font.pixelSize: 16
                        selectByMouse: true
                        background: Rectangle {
                            color: "#d907090f"; radius: 11
                            border.color: search.activeFocus ? page.cyan : "#40949ebb"
                        }
                        ActionButton {
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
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
                    ImportButton { objectName: "importSongsButton" }
                    WebButton { text: "刷新歌曲"; enabled: !desk.scanning && !desk.importing; onClicked: desk.scan(true) }
                    WebButton { text: "运行设置"; onClicked: page.settings() }
                    WebButton { text: "返回分析"; visible: page.canReturn; onClicked: page.browse() }
                }
            }
            Column {
                id: heading
                x: 2; y: toolbar.y + toolbar.height + 24
                spacing: 8
                Eyebrow { text: "SONG LIBRARY" }
                Ink { text: "歌曲库"; color: "#f5f7fb"; font.pixelSize: 26; font.bold: true }
            }
            RowLayout {
                anchors.left: heading.right; anchors.leftMargin: 22
                anchors.right: parent.right; anchors.bottom: heading.bottom
                spacing: 5
                Repeater {
                    model: [["", "全部"], ["favorites", "收藏"], ["played", "最近播放"], ["imports", "最近导入"]]
                    ActionButton {
                        required property var modelData
                        text: modelData[1]; checked: page.collection === modelData[0]
                        flat: !checked; accent: page.cyan
                        onClicked: page.showCollection(modelData[0])
                    }
                }
                Ink {
                    Layout.fillWidth: true
                    horizontalAlignment: Text.AlignRight
                    Layout.rightMargin: 10
                    color: desk.importing ? page.cyan : page.muted
                    text: desk.importing ? desk.importStatus : desk.scanning ? "正在加载歌曲…"
                        : grid.count < songs.items.count ? grid.count + " / " + songs.items.count + " 首"
                        : grid.count + " 首"
                }
                ActionButton {
                    objectName: "filterSongs"
                    glyph: "filter"; text: "筛选"; checked: !!filters.summary
                    onClicked: filters.open()
                }
                ActionButton {
                    objectName: "batchButton"
                    glyph: "download"; accent: page.cyan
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
            WebButton {
                id: more
                visible: grid.count < songs.items.count
                anchors.horizontalCenter: parent.horizontalCenter
                y: 6; text: "再显示 120 首"
                onClicked: { page.limit += page.batch; songs.showPage() }
            }
            Rectangle {
                visible: !grid.count
                width: parent.width; height: 166
                radius: 18; color: "#d1161924"; border.color: page.line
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
                        WebButton {
                            text: desk.errorText ? "重试" : "打开歌曲目录"
                            onClicked: desk.errorText ? desk.scan(true) : desk.openFolder("root")
                        }
                    }
                }
            }
        }
    }
    Rectangle {
        id: selectionBar
        anchors.bottom: parent.bottom
        visible: page.selecting || batchExport.running
        width: page.width; height: 76
        color: "#151b28"
        Rectangle { width: parent.width; height: 1; color: "#344258" }
        RowLayout {
            anchors.centerIn: parent
            width: grid.width - 24; spacing: 10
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
