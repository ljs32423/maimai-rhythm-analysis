import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: page
    property bool canReturn: false
    signal choose(string key, int difficulty)
    signal settings()
    signal helpRequested()
    signal browse()
    signal importRequested()

    readonly property color muted: "#adb9ca"
    readonly property color cyan: "#95ecff"
    readonly property var colors: ["#95ecff", "#73d9ff", "#b2f180", "#ffdb73",
                                   "#ff999e", "#dda4ff", "#f6e9ff", "#ffa9d0"]
    readonly property bool dense: prefs.cardSize === 0
    readonly property bool roomy: prefs.cardSize === 2
    readonly property int inset: dense ? 10 : roomy ? 16 : 13
    readonly property real extra: Math.max(0, prefs.fontFactor - 1)
    readonly property bool compactHeader: grid.width < 910 + 620 * extra
    readonly property bool narrowHeader: grid.width < 680 + 250 * extra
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
        page.choose(key, difficulty || 0)
    }

    component ToolbarButton: ActionButton {
        id: tool
        implicitHeight: 42
        implicitWidth: text ? contentItem.implicitWidth + 34 : implicitHeight
        font.pixelSize: 14 * prefs.fontFactor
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
        font.pixelSize: 14 * prefs.fontFactor; font.bold: true
        implicitHeight: 42
        implicitWidth: contentItem.implicitWidth + 36
        enabled: !desk.scanning && !desk.importing
        onClicked: page.importRequested()
    }

    // GridView 只实例化视口附近的卡片，直接滚动到任意结果，无需逐页展开。
    GridView {
        id: grid
        objectName: "library"
        readonly property int columns: Math.max(1, Math.floor(width / ((page.dense ? 260 : page.roomy ? 380 : 308)
                                                                     + 200 * page.extra)))
        // 换列时沿用第一行的歌曲，连续滚动缩放只在新布局完成后定位一次。
        property int pinnedIndex: -1
        function restorePosition() {
            forceLayout()
            if (pinnedIndex < 0) positionViewAtBeginning()
            else positionViewAtIndex(Math.min(pinnedIndex, count - 1), GridView.Beginning)
            pinnedIndex = -1
        }
        Connections {
            target: prefs
            function onScaleAboutToChange() {
                if (grid.pinnedIndex >= 0) return
                grid.cancelFlick()
                grid.pinnedIndex = grid.indexAt(grid.cellWidth / 2, grid.contentY + 1)
                Qt.callLater(grid.restorePosition)
            }
        }
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.horizontalCenterOffset: 8
        width: Math.max(1, Math.min(1616 / Math.min(1, page.scale), parent.width - 48))
        height: parent.height
        cellWidth: Math.floor(width / columns)
        cellHeight: (page.dense ? 172 : page.roomy ? 230 : 196) + Math.ceil(152 * page.extra)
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
                artwork: jacket.texture
                radius: page.dense ? 15 : 18
                density: .53
                tint: "#111822"
                y: effects && (hot || card.activeFocus) ? -3 : 0
                interactive: true
                selected: card.activeFocus
                Behavior on y { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
                Artwork {
                    id: jacket
                    x: page.inset; y: page.inset + Math.round(54 * page.extra)
                    width: page.dense ? 82 : page.roomy ? 116 : 99; height: width
                    source: card.artwork
                }
                Column {
                    id: labels
                    anchors.left: jacket.right; anchors.leftMargin: page.dense ? 9 : 13
                    anchors.right: parent.right; anchors.rightMargin: page.inset
                    anchors.verticalCenter: jacket.verticalCenter
                    spacing: page.dense ? 1 : page.roomy ? 5 : 3
                    Ink {
                        id: titleLabel
                        objectName: "cardTitle"
                        width: parent.width
                        text: balancedTitle(card.songName)
                        // 中日韩文字可逐字换行，短尾行优先在词组或字符类别交界处断开。
                        function balancedTitle(title) {
                            if (natural <= width * 1.12 || natural > width * 1.65
                                    || !/[一-龥ぁ-ヿ가-힣]/.test(title)) return title
                            const chars = Array.from(title)
                            let best = -1, cost = Infinity
                            for (let i = 2; i <= chars.length - 2; ++i) {
                                const left = chars[i - 1], right = chars[i]
                                if (/[a-z0-9]/i.test(left) && /[a-z0-9]/i.test(right)) continue
                                if (/[（「『【(]/.test(left) || /[、。！？）」』】)ーッャュョァィゥェォ]/.test(right)) continue
                                const a = titleMetrics.advanceWidth(chars.slice(0, i).join("").trim())
                                const b = titleMetrics.advanceWidth(chars.slice(i).join("").trim())
                                if (Math.max(a, b) > width) continue
                                const boundary = /\s/.test(left + right) || /[ァ-ヿ]/.test(left) !== /[ァ-ヿ]/.test(right)
                                const score = Math.abs(a - b) - (boundary ? baseSize * 2 : 0)
                                if (score < cost) { best = i; cost = score }
                            }
                            return best < 0 ? title : chars.slice(0, best).join("").trimEnd() + "\n"
                                + chars.slice(best).join("").trimStart()
                        }
                        color: "#ffffff"
                        readonly property int baseSize: Math.round((page.dense ? 14 : page.roomy ? 18 : 16) * prefs.fontFactor)
                        FontMetrics {
                            id: titleMetrics
                            font.family: titleLabel.font.family
                            font.bold: true; font.pixelSize: titleLabel.baseSize
                        }
                        // 接近一行的标题轻微收紧，避免单个标点被挤到下一行。
                        TextMetrics {
                            id: titleWidth
                            font: titleMetrics.font
                            text: card.songName
                        }
                        readonly property real natural: titleWidth.advanceWidth
                        font.pixelSize: natural > width && natural <= width * 1.12
                            ? Math.max(baseSize - 2, Math.floor(baseSize * width / natural)) : baseSize
                        font.bold: true
                        wrapMode: Text.Wrap; maximumLineCount: 2
                        HoverHandler { id: titleHover }
                        ToolTip.visible: (truncated || lineCount > 1) && titleHover.hovered
                        ToolTip.text: card.songName; ToolTip.delay: 500
                    }
                    Ink {
                        width: parent.width
                        color: page.muted; font.pixelSize: (page.dense ? 11 : 13) * prefs.fontFactor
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
                        font.pixelSize: (page.dense ? 10 : 11) * prefs.fontFactor; font.weight: Font.Medium
                        color: "#9fb6cb"
                        HoverHandler { id: versionHover }
                        ToolTip.visible: versionHover.hovered
                        ToolTip.text: card.songVersion + "   ·   " + card.songGenre
                                      + (card.songNumber ? "   ·   #" + card.songNumber : "")
                        ToolTip.delay: 400
                    }
                    Row {
                        id: details
                        spacing: 6
                        Rectangle {
                            id: typeBadge
                            readonly property bool dx: card.chartType === "DX"
                            readonly property color tint: dx ? "#ffcd84" : card.chartType === "宴" ? "#ffa9d0" : "#95e2ff"
                            visible: !!card.chartType
                            width: (page.dense ? 32 : 38) + 24 * page.extra
                            height: (page.dense ? 17 : 19) + 17 * page.extra; radius: 5
                            color: Qt.alpha(tint, .14)
                            border.color: Qt.alpha(tint, .36)
                            Ink {
                                objectName: "chartTypeLabel"
                                anchors.centerIn: parent
                                text: card.chartType
                                color: typeBadge.tint
                                font.pixelSize: 11 * prefs.fontFactor; font.weight: Font.ExtraBold
                            }
                        }
                        Ink {
                            width: Math.max(20, labels.width - (typeBadge.visible ? typeBadge.width + details.spacing : 0) - 26)
                            height: typeBadge.height
                            color: page.muted
                            font.pixelSize: (page.dense ? 11 : 12) * prefs.fontFactor; font.weight: Font.Medium
                            text: "BPM " + card.songBpm
                        }
                    }
                }
                ActionButton {
                    objectName: "favoriteButton"
                    anchors.right: parent.right; anchors.rightMargin: page.inset - 6
                    y: labels.y + details.y + (details.height - height) / 2
                    width: 28; height: 26; flat: true
                    glyph: card.favorite ? "favorite" : "star"
                    hint: card.favorite ? "取消收藏" : "收藏歌曲"
                    ink: card.favorite ? "#ffcc62" : hovered ? "white" : "#cbd0d8"
                    onClicked: prefs.toggleFavorite(card.songKey)
                }
                Row {
                    id: pills
                    x: page.inset; width: tile.width - 2 * x
                    anchors.bottom: parent.bottom; anchors.bottomMargin: page.inset
                    spacing: card.badges.length > 5 ? 2 : page.dense ? 4 : 6
                    readonly property real badgeWidth: (width + spacing) / Math.max(1, card.badges.length) - spacing
                    readonly property var shortNames: ["", "EAS", "BAS", "ADV", "EXP", "MAS", "Re:M", "UTO"]
                    Repeater {
                        model: card.badges
                        Rectangle {
                            id: badge
                            required property var modelData
                            objectName: "difficultyBadge" + modelData.id
                            readonly property color tint: card.chartType === "宴" ? "#ffa9d0" : page.colors[modelData.id] || page.cyan
                            readonly property bool matched: card.matchedChart === modelData.id
                            Accessible.role: Accessible.Button
                            Accessible.name: modelData.name + " " + modelData.level
                            Accessible.onPressAction: page.openSong(card.songKey, modelData.id)
                            width: pills.badgeWidth; radius: 9
                            height: (page.dense ? 39 : page.roomy ? 51 : 44) + Math.ceil(44 * page.extra)
                            color: Qt.alpha(tint, matched || hit.containsMouse ? .27 : .11)
                            border.color: Qt.alpha(tint, matched || hit.containsMouse ? .9 : .23)
                            Column {
                                anchors.centerIn: parent; width: parent.width - 4
                                spacing: 1
                                Ink {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: card.chartType !== "宴"
                                          ? pills.shortNames[modelData.id] || modelData.name : modelData.name
                                    color: badge.tint
                                    font.pixelSize: 10 * prefs.fontFactor; font.weight: Font.Bold
                                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: 8
                                }
                                Ink {
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    text: modelData.level
                                    color: "#ffffff"
                                    font.pixelSize: (page.dense ? 14 : page.roomy ? 18 : 16) * prefs.fontFactor; font.weight: Font.Bold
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
            readonly property bool choosing: sortBox.popup.visible || sizeBox.popup.visible
            width: grid.width - 16
            height: heading.y + heading.height + (chips.visible ? chips.implicitHeight + 22 : 14)
            onHeightChanged: if (grid.contentY < 0) Qt.callLater(grid.positionViewAtBeginning)
            function focusSearch() { search.forceActiveFocus(); search.selectAll() }
            function clearSearch() { search.clear() }
            Row {
                id: brand
                visible: grid.width >= 560
                width: visible ? implicitWidth : 0
                anchors.left: parent.left
                y: 16; spacing: 10
                Rectangle {
                    width: 40; height: width; radius: 20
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
                    visible: !page.narrowHeader
                    text: grid.width < 1250 + page.extra * 840 ? "MRA" : "Maimai Rhythm Analysis"
                    color: "#ffffff"
                    font.family: "Segoe UI"
                    font.pixelSize: 21 * prefs.fontFactor; font.letterSpacing: -.6; font.bold: true
                }
            }
            Row {
                id: actions
                anchors.right: parent.right
                y: 15; spacing: page.narrowHeader ? 4 : 8
                ToolbarButton { text: grid.width < 1450 + 840 * page.extra ? "" : "返回分析"; hint: "返回分析"; glyph: "return"; visible: page.canReturn; onClicked: page.browse() }
                ToolbarButton {
                    glyph: "refresh"; text: ""; hint: "刷新歌曲"; implicitWidth: 42
                    enabled: !desk.scanning && !desk.importing
                    onClicked: desk.scan(true)
                }
                ToolbarButton {
                    objectName: "libraryHelp"
                    glyph: "help"; hint: "使用帮助  F1"; iconSize: 20
                    onClicked: page.helpRequested()
                }
                ToolbarButton {
                    objectName: "openSettings"
                    glyph: "settings"; text: ""; hint: "运行设置  Ctrl + ,"; implicitWidth: 42; onClicked: page.settings()
                }
                ImportButton {
                    objectName: "importSongsButton"
                    text: page.compactHeader ? "" : hint
                    hint: desk.importing ? "导入中…" : "导入歌曲"
                    implicitWidth: text ? contentItem.implicitWidth + 36 : 42
                }
            }
            RowLayout {
                id: toolbar
                anchors.left: brand.right; anchors.leftMargin: page.narrowHeader ? 8 : 20
                anchors.right: actions.left; anchors.rightMargin: 8
                height: 42; y: 15; spacing: page.narrowHeader ? 4 : 8
                TextField {
                    id: search
                    objectName: "search"
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.minimumWidth: 120
                    placeholderText: width < 275 * prefs.fontFactor ? "搜索"
                        : width < 420 * prefs.fontFactor ? "搜索曲名、艺术家或谱面" : "搜索曲名、艺术家或谱面，如 DX 14.5"
                    placeholderTextColor: "#bdc0c9"; color: "#ffffff"
                    leftPadding: 46
                    rightPadding: text ? 42 : width >= 330 * prefs.fontFactor ? 92 * prefs.fontFactor : 12
                    font.pixelSize: 15 * prefs.fontFactor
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
                        visible: search.width >= 330 * prefs.fontFactor && !search.text && !search.activeFocus
                        anchors.right: parent.right; anchors.rightMargin: 16
                        anchors.verticalCenter: parent.verticalCenter
                        width: 64 * prefs.fontFactor; height: 25; radius: 8
                        color: "#12ffffff"; border.color: "#37ffffff"
                        Ink { anchors.centerIn: parent; font.pixelSize: 12 * prefs.fontFactor; text: "Ctrl + F" }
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
                    glyph: "filter"; text: page.narrowHeader ? "" : "筛选"; hint: "筛选歌曲"
                    checked: filters.chips.length > 0
                    onClicked: filters.open()
                }
            }
            RowLayout {
                id: heading
                y: toolbar.y + toolbar.height + 12
                width: parent.width
                spacing: page.narrowHeader ? 4 : 12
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
                        visible: !collections.effects
                        anchors.verticalCenter: parent.verticalCenter
                        x: tabs.x + (collections.current ? collections.current.x : 0)
                        width: collections.current ? collections.current.width : 0
                        height: 36; radius: 18
                        border.color: "#80bcf2ff"
                        gradient: Gradient {
                            GradientStop { position: 0; color: "#459cecff" }
                            GradientStop { position: 1; color: "#1630ceff" }
                        }
                    }
                    Row {
                        id: tabs
                        anchors.centerIn: parent
                        z: indicator.travel > 0 ? 0 : 1
                        Repeater {
                            id: buttons
                            model: collections.choices
                            ActionButton {
                                id: tab
                                required property var modelData
                                objectName: "collection_" + modelData[0]
                                text: page.compactHeader ? "" : modelData[1]
                                hint: modelData[1]; glyph: modelData[2]; iconSize: 15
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
                    ShaderEffectSource {
                        id: tabImage
                        anchors.fill: tabs
                        visible: false
                        // 仅在滑动时取一小条纹理。停下后由原来的按钮直接绘制文字。
                        sourceItem: collections.effects && indicator.travel > 0 ? tabs : null
                    }
                    GlassPane {
                        id: indicator
                        objectName: "collectionLens"
                        visible: collections.effects && !!collections.current
                        // 前沿先出发，后沿稍后跟上。滑动时拉长、放大经过的字，停下后恢复原尺寸。
                        readonly property real targetX: collections.current ? collections.current.x : 0
                        property real lead: targetX
                        property real trail: targetX
                        property real span: collections.current ? collections.current.width : 0
                        Behavior on lead { enabled: indicator.visible; NumberAnimation { duration: 250; easing.type: Easing.OutCubic } }
                        Behavior on trail { enabled: indicator.visible; NumberAnimation { duration: 350; easing.type: Easing.OutCubic } }
                        Behavior on span { enabled: indicator.visible; NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
                        readonly property real stretch: Math.min(30, Math.abs(lead - trail))
                        x: tabs.x + Math.min(lead, trail)
                        width: Math.min(tabs.width + tabs.x - x, span + stretch)
                        anchors.verticalCenter: parent.verticalCenter
                        height: 36 + 4 * travel
                        radius: height / 2
                        tint: "#23546a"
                        travel: Math.min(1, stretch / 12)
                        localTexture: tabImage
                    }
                }
                Ink {
                    Layout.fillWidth: true
                    Layout.minimumWidth: page.narrowHeader ? 36 : 60
                    objectName: "resultCount"
                    color: desk.importing || page.query || filters.chips.length ? page.cyan : page.muted
                    text: desk.importing ? desk.importStatus : desk.scanning ? "正在加载歌曲…"
                        : page.narrowHeader ? (width < 72 * prefs.fontFactor ? String(grid.count) : grid.count + " 首")
                        : (page.query || filters.chips.length ? "匹配 " : "共 ") + grid.count + " 首"
                    ToolTip.visible: truncated && countHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: countHover }
                }
                LibraryChoice {
                    id: sizeBox
                    objectName: "cardSize"
                    Accessible.name: "歌曲卡片大小"
                    Layout.preferredWidth: page.narrowHeader ? 68 + 32 * page.extra : 116 + 60 * page.extra
                    displayText: page.narrowHeader ? currentText.slice(0, 2) : currentText
                    compact: page.narrowHeader
                    model: ["紧凑卡片", "标准卡片", "宽松卡片"]
                    currentIndex: prefs.cardSize
                    active: false
                    hint: "调整歌曲卡片大小"
                    onActivated: index => {
                        prefs.cardSize = index
                        grid.positionViewAtBeginning()
                    }
                }
                Ink {
                    color: page.muted
                    visible: !page.compactHeader
                    text: page.sortKey === "level" && heading.width > 1210 + 700 * page.extra ? "按匹配谱面中的最高定数排序" : "排序"
                }
                LibraryChoice {
                    id: sortBox
                    objectName: "sortField"
                    Accessible.name: "排序依据"
                    Layout.preferredWidth: page.narrowHeader ? 94 + 50 * page.extra : 126 + 58 * page.extra
                    compact: page.narrowHeader
                    model: page.sorts.map(pair => pair[1])
                    currentIndex: page.sortIndex
                    background: GlassPane {
                        radius: height / 2
                        interactive: true
                        selected: sortBox.visualFocus || sortBox.popup.visible
                    }
                    hint: page.sortKey === "level" ? "取匹配谱面中的最高定数，点击歌曲打开高亮谱面" : ""
                    onActivated: index => page.sortBy(index, ["level", "version", "bpm", "charts"].includes(page.sorts[index][0]))
                }
                ToolbarButton {
                    objectName: "sortDirection"
                    text: page.compactHeader ? "" : page.descending ? "降序" : "升序"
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
                        objectName: "clear_" + modelData.key + (modelData.value !== undefined ? "_" + modelData.value : "")
                        text: fontMetrics.elidedText(modelData.label, Qt.ElideRight, 160)
                        hint: "移除 " + modelData.label
                        glyph: "close"; iconSize: 13
                        implicitHeight: 30; checked: true
                        FontMetrics { id: fontMetrics; font: chip.font }
                        onClicked: filters.remove(modelData)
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
            height: !grid.count ? 255 : 8
            GlassPane {
                visible: !grid.count
                width: parent.width; height: Math.max(166, emptyState.implicitHeight + 32)
                Column {
                    id: emptyState
                    anchors.centerIn: parent; spacing: 14; width: parent.width - 40
                    Ink {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        color: page.muted; font.pixelSize: 16 * prefs.fontFactor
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
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: "选择文件夹、ZIP 或 ADX 曲包。每首歌需包含 maidata.txt 和 track.mp3，导入时保留原文件。"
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
}
