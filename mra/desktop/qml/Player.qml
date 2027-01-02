import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtMultimedia
import Mra 1.0

Item {
    id: player
    property bool immersive: false
    readonly property bool focusMode: controls.refined && prefs.focusMode
    readonly property color chartAccent: desk.difficultyColors[song.difficulty] || "#95ecff"
    function measureAt(ms) {
        return strip.measureAt(ms - (song.offsetMs || 0) - shift)
    }
    property bool obscured: false
    property var song: desk.song
    readonly property bool recorded: !!song.video
    readonly property bool nativeView: !!song.track
    readonly property bool hasMedia: !!song.track || recorded
    property real shift: 0
    property real clockMs: 0
    property real speed: prefs.initialPlayback.speed
    property real zoom: prefs.initialPlayback.zoom
    property real rate: prefs.initialPlayback.rate
    property bool viewerKeys: prefs.initialPlayback.keys
    property bool initialized: false
    property var versions: []
    property var bookmarks: []
    readonly property bool marked: bookmarks.includes(strip.measure)
    property string preparing: ""
    readonly property real level: sound.muted ? 0 : options.volume
    property bool awaitingAudio: false
    property real correction: 0
    readonly property real position: controls.seeking ? controls.seekValue : clockMs
    readonly property real chartMs: position - (song.offsetMs || 0) - shift
    readonly property bool playing: nativeView ? liveView.playing : media.playbackState === MediaPlayer.PlayingState
    readonly property bool active: !!song.key && !desk.loading
    readonly property bool canEditSweep: active && strip.ready && !playing && desk.sweepInfo.editable
    signal expand()
    signal skip(int step)
    signal editMeter()
    signal message(string text)

    function prepareViewer() {
        if (!nativeView || !song.key || desk.loading) return
        liveView.select(song.key, song.difficulty, clockMs, rate, speed, level, viewerKeys)
    }
    function remember() {
        if (initialized) prefs.updatePlayback({rate, speed, zoom, volume: options.volume,
                                               muted: sound.muted, keys: viewerKeys})
    }
    onRateChanged: { remember(); if (nativeView) liveView.timing(rate, speed) }
    onSpeedChanged: { remember(); if (nativeView) liveView.timing(rate, speed) }
    onZoomChanged: remember()
    onLevelChanged: if (nativeView) liveView.audio(level, viewerKeys)
    onViewerKeysChanged: { remember(); if (nativeView) liveView.audio(level, viewerKeys) }
    onPlayingChanged: if (playing && song.key) prefs.recordPlay(song.key)
    function refreshVersions() {
        versions = song.key ? library.alternatives(song.key) : []
    }
    function refreshMarks() {
        bookmarks = song.key ? prefs.bookmarks(song.key, song.difficulty).filter(n => n <= song.measureCount) : []
    }
    function toggleBookmark() {
        if (!active || !strip.ready || !strip.measure) return
        prefs.toggleBookmark(song.key, song.difficulty, strip.measure)
        if (!controls.navigating) message((marked ? "已标记第 " : "已移除书签 · 第 ") + strip.measure + " 小节")
    }
    function navigate() { controls.openNavigation() }
    function jumpMeasure(number) {
        if (!active || !strip.ready) return
        const ms = strip.measureTime(number)
        if (ms < 0) { message(number < 1 ? "已经是第一小节" : "已经是最后一小节"); return }
        jump(ms + (song.offsetMs || 0) + shift)
    }
    function stepMeasure(delta) { jumpMeasure(strip.measure + delta) }
    function jumpEvent(kind, direction) {
        if (!active || !strip.ready) return
        const ms = strip.nearbyTime(kind, direction)
        if (ms < 0) {
            message((direction > 0 ? "后面" : "前面") + "没有" + (kind === "sweep" ? "扫键起点" : "变速点"))
            return
        }
        jump(ms + (song.offsetMs || 0) + shift)
    }
    Connections {
        target: prefs
        function onBookmarksChanged() { player.refreshMarks() }
    }
    Connections {
        target: library
        function onCatalogChanged() { player.refreshVersions() }
    }

    function stamp(ms) {
        const s = Math.floor(Math.max(0,ms) / 1000)
        return String(Math.floor(s/60)) + ":" + String(s%60).padStart(2,"0")
    }
    function toggle() {
        if (!active || !hasMedia) return
        if (nativeView) {
            if (liveView.error) prepareViewer()
            liveView.toggle()
            return
        }
        if (playing) media.pause()
        else {
            if (media.mediaStatus === MediaPlayer.EndOfMedia) jump(0)
            media.play()
        }
    }
    function jump(ms) {
        if (!active || !media.seekable) return
        correction = 0
        clockMs = Math.max(0, Math.min(media.duration, ms))
        if (nativeView) {
            liveView.seek(clockMs)
            return
        }
        media.position = Math.round(clockMs)
    }
    function reset() {
        media.stop()
        clockMs = shift = 0
    }
    Connections {
        target: liveView
        function onPreparing(text) { player.preparing = text }
        function onChanged() {
            if (!liveView.busy) player.preparing = ""
            if (player.nativeView) player.clockMs = liveView.position()
        }
    }
    Connections {
        target: desk
        function onStateChanged() {
            if (!desk.loading) return
            if (player.nativeView && player.playing) liveView.toggle()
            else media.pause()
        }
        function onSongChanged() {
            let incoming = desk.song
            let previous = player.song
            if (incoming.key !== previous.key || incoming.difficulty !== previous.difficulty) {
                player.reset()
                if (incoming.key && controls.refined && controls.effects) reveal.restart()
            }
            songScroll.contentY = 0
            player.song = incoming
            player.refreshVersions()
            player.refreshMarks()
            if (player.nativeView) player.prepareViewer()
            else liveView.release()
        }
    }
    Component.onCompleted: {
        song = desk.song
        initialized = true
        refreshVersions()
        refreshMarks()
        prepareViewer()
    }

    MediaPlayer {
        id: media
        objectName: "media"
        source: player.song.track || player.song.video || ""
        audioOutput: AudioOutput {
            id: sound
            volume: options.volume
            muted: prefs.initialPlayback.muted
            onMutedChanged: player.remember()
        }
        videoOutput: video
        playbackRate: player.rate
        onErrorOccurred: (error, reason) => player.message("无法播放媒体：" + reason)
        onPositionChanged: (position) => {
            if (player.nativeView) return
            // Qt 后端间歇发布音频位置。两次通知之间由帧时钟插值，两张图使用同一时间。
            if (player.awaitingAudio || !player.playing || Math.abs(position - player.clockMs) > 90) {
                player.clockMs = position
                player.correction = 0
            } else {
                player.correction = position - player.clockMs
            }
            player.awaitingAudio = false
        }
        onPlaybackStateChanged: {
            if (player.nativeView) return
            player.clockMs = position
            player.awaitingAudio = player.playing
            player.correction = 0
        }
    }
    FrameAnimation {
        running: player.playing
        onTriggered: {
            if (player.nativeView) {
                if (liveView.busy) return
                const now = liveView.framePosition()
                if (media.duration > 0 && now >= media.duration) {
                    player.clockMs = 0
                    player.prepareViewer()
                } else player.clockMs = now
                return
            }
            if (player.awaitingAudio || media.mediaStatus === MediaPlayer.StalledMedia) return
            const advance = frameTime * 1000 * player.rate
            const adjust = Math.max(-advance * .12, Math.min(advance * .12, player.correction * .18))
            player.correction -= adjust
            const next = player.clockMs + advance + adjust
            player.clockMs = Math.min(media.duration, media.position + 90 * player.rate, next)
        }
    }

    readonly property bool menuOpen: options.visible || difficultyList.visible || versionsList.visible || controls.navigating
    readonly property bool editing: controls.editing || quickHeight.activeFocus
    readonly property alias controlSurface: info
    readonly property var transport: player
    readonly property var stripModel: strip
    readonly property var clockSource: media
    signal home()
    signal helpRequested()

    // 两条播放路径共用内接圆的边界。实时预览的四角由 DWM 在 Qt 场景上方裁切。
    Item {
        id: analysis
        width: parent.width
        height: parent.height - strip.height
        readonly property var metrics: desk.analysisLayout(width, player.height, strip.height)
        readonly property real panelMargin: metrics.margin
        readonly property int leftShift: metrics.shift
        Item {
            id: preview
            anchors.left: parent.left
            anchors.leftMargin: analysis.metrics.inset
            anchors.right: parent.right
            anchors.rightMargin: analysis.metrics.column + analysis.panelMargin
            height: parent.height
            Item {
                id: playfield
                anchors.centerIn: parent
                anchors.horizontalCenterOffset: -analysis.leftShift
                width: Math.min(parent.width, parent.height)
                height: width
                Rectangle { anchors.fill: parent; color: "black" }
                Item {
                    objectName: "viewerViewport"
                    anchors.fill: parent
                    visible: player.nativeView && player.active && !player.obscured
                }
                VideoOutput {
                    id: video
                    objectName: "playfieldVideo"
                    anchors.fill: parent
                    visible: player.recorded
                    fillMode: VideoOutput.PreserveAspectCrop
                }
                PlayfieldMask {
                    anchors.fill: video
                    visible: video.visible
                }
                MouseArea {
                    anchors.fill: parent
                    onDoubleClicked: player.expand()
                }
                Column {
                    visible: !player.hasMedia || (player.nativeView && !liveView.ready)
                    anchors.centerIn: parent
                    width: Math.min(420, parent.width - 60)
                    spacing: 12
                    BusyIndicator {
                        running: parent.visible && liveView.busy
                        visible: running
                        anchors.horizontalCenter: parent.horizontalCenter
                        palette.dark: "#9bceee"
                    }
                    Ink {
                        width: parent.width
                        wrapMode: Text.Wrap; elide: Text.ElideNone
                        maximumLineCount: 6; horizontalAlignment: Text.AlignHCenter
                        text: !player.hasMedia ? "未找到 track.mp3"
                              : liveView.error || player.preparing || "正在加载 MajdataViewX…"
                        font.pixelSize: 15; font.bold: true
                        color: liveView.error ? "#ffbf88" : "#dfe6f4"
                    }
                    ActionButton {
                        visible: player.nativeView && !!liveView.error
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "重试"; highlighted: true; font.pixelSize: 13
                        onClicked: player.prepareViewer()
                    }
                }
            }
        }

        Item {
            id: info
            objectName: "controlSurface"
            anchors.right: parent.right
            anchors.rightMargin: analysis.panelMargin + analysis.leftShift
            width: analysis.metrics.column
            height: parent.height
            readonly property real padding: analysis.metrics.padding
            readonly property bool compact: height / prefs.uiFactor < 640
            readonly property bool tight: height / prefs.uiFactor < 385
            readonly property real topSpace: toolbar.visible ? toolbar.y + toolbar.height + 10 : controls.refined ? 10 : 0
            readonly property real bottomSpace: controls.refined ? heightPanel.height + 4 : 0

            GlassPane {
                id: toolbar
                interactive: true
                artwork: jacket.texture
                anchors.left: parent.left; anchors.leftMargin: info.padding
                anchors.right: parent.right; anchors.rightMargin: info.padding
                anchors.top: parent.top; anchors.topMargin: info.height < 640 ? 10 : 20
                visible: !player.immersive
                height: 48; radius: height / 2
                // 始终显示操作名称，空间不足时先收紧留白，再省略辅助图标。
                readonly property bool compact: false
                component ToolbarAction: ActionButton {
                    Layout.fillWidth: true
                    Layout.minimumWidth: contentItem.implicitWidth + 10
                    Layout.maximumWidth: implicitWidth
                    flat: true
                }
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6
                    spacing: 1
                    ToolbarAction {
                        objectName: "toLibrary"
                        text: "歌曲库"; glyph: "grid"
                        hint: "返回歌曲库  Esc"; onClicked: player.home()
                    }
                    Item { Layout.fillWidth: true }
                    ActionButton {
                        objectName: "playerHelp"
                        glyph: "help"; flat: true; iconSize: 19; hint: "使用帮助  F1"
                        onClicked: player.helpRequested()
                    }
                    ToolbarAction {
                        objectName: "sourceButton"
                        enabled: !desk.savingSweep
                        hint: "播放选项"
                        text: "播放选项"; glyph: toolbar.compact ? "" : "settings"
                        onClicked: options.open()
                    }
                }
            }

            Column {
                id: details
                NumberAnimation {
                    id: reveal
                    target: details; property: "opacity"; from: .76; to: 1
                    duration: 165; easing.type: Easing.OutCubic
                }
                // 仅放大歌曲资料和播放控件。保留圆盘和节奏条的原始几何及命中坐标。
                objectName: "analysisCards"
                transformOrigin: Item.TopLeft
                scale: prefs.uiFactor
                readonly property real leftEdge: preview.x + playfield.x + playfield.width + 10 - info.x
                readonly property real rightEdge: analysis.width - info.x - 10
                readonly property real availableHeight: (info.height - info.topSpace - info.bottomSpace) / scale
                readonly property bool slim: width < 310 + 130 * (prefs.fontFactor - 1)
                width: Math.min(info.width - info.padding * 2, (rightEdge - leftEdge) / scale)
                x: Math.max(leftEdge, Math.min((info.width - width * scale) / 2, rightEdge - width * scale))
                y: Math.max(info.topSpace, Math.min((info.height - height * scale) / 2 + (toolbar.visible ? 26 : 0),
                                                   info.height - height * scale - info.bottomSpace))
                spacing: info.tight ? 6 : info.compact ? 12 : 18
                GlassPane {
                    id: songCard
                    objectName: "songDetails"
                    interactive: true
                    artwork: jacket.texture
                    width: parent.width
                    height: controls.visible
                          ? Math.min(songScroll.contentHeight, Math.max(1, details.availableHeight - controls.height - details.spacing))
                          : songScroll.contentHeight
                    tint: refined ? Qt.tint("#101722", Qt.alpha(player.chartAccent, .045)) : "#121418"
                    readonly property int inset: info.tight ? 6 : info.compact ? 16 : 22
                    Flickable {
                        id: songScroll
                        objectName: "songInfoScroll"
                        anchors.fill: parent
                        contentWidth: width
                        contentHeight: player.focusMode ? rule.y + 4 : metadata.y + metadata.height + (info.compact ? 12 : 20)
                        interactive: contentHeight > height
                        clip: interactive
                        boundsBehavior: Flickable.StopAtBounds
                        ScrollBar.vertical: ScrollBar {
                            policy: songScroll.interactive ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                            width: 6; padding: 1
                            contentItem: Rectangle { color: parent.pressed ? "#acfcff" : "#739fbbce"; radius: 3 }
                        }
                        Artwork {
                            id: jacket
                            objectName: "playerJacket"
                            x: songCard.inset; y: songCard.inset
                            width: details.slim ? 24 : info.tight ? 52 : info.compact ? 73 : 88; height: width
                            source: player.song.cover || ""
                        }
                        ActionButton {
                            id: focusButton
                            objectName: "focusMode"
                            visible: songCard.refined
                            width: 30; height: 30
                            anchors.right: parent.right; anchors.rightMargin: songCard.inset - 4
                            y: songCard.inset - 3
                            flat: true; checked: player.focusMode; accent: player.chartAccent
                            glyph: checked ? "expand" : "focus"
                            hint: (checked ? "展开歌曲资料" : "专注模式 · 隐藏歌曲资料") + "  Ctrl + I"
                            onClicked: prefs.focusMode = !prefs.focusMode
                        }
                        Column {
                            id: label
                            anchors.left: details.slim ? parent.left : jacket.right
                            anchors.leftMargin: details.slim ? songCard.inset : 16
                            anchors.right: parent.right; anchors.rightMargin: songCard.inset
                            y: jacket.y + Math.max(0, (jacket.height - height) / 2)
                            spacing: info.tight ? 3 : info.compact ? 7 : 10
                            Ink {
                                x: details.slim ? jacket.width + 6 : 0
                                width: parent.width - x - (focusButton.visible ? 34 : 0)
                                height: Math.max(implicitHeight, details.slim ? jacket.height : 0)
                                text: player.song.title || ""
                                font.pixelSize: (info.height < 640 ? 20 : Math.max(22, Math.min(32, player.width * .018)))
                                                * prefs.fontFactor
                                font.weight: Font.ExtraBold; color: "#ffffff"
                                wrapMode: Text.Wrap; maximumLineCount: info.tight ? 1 : info.height >= 740 ? 3 : 2
                                ToolTip.visible: truncated && songHover.hovered
                                ToolTip.text: text
                                HoverHandler { id: songHover }
                            }
                            Row {
                                spacing: 8
                                ActionButton {
                                    id: version
                                    objectName: "switchVersion"
                                    height: 28
                                    implicitWidth: (player.versions.length ? 66 : 45) * Math.max(1, prefs.fontFactor)
                                    text: (player.song.chartType || "") + (player.versions.length ? "  ⇄" : "")
                                    font.pixelSize: 12 * prefs.fontFactor; checked: true
                                    accent: player.song.chartType === "DX" ? "#ffb563" : "#78d6ff"
                                    hint: player.versions.length ? "切换同名歌曲的标准谱和 DX 谱" : "谱面类型"
                                    onClicked: {
                                        if (player.versions.length === 1) desk.select(player.versions[0].key, player.song.difficulty)
                                        else if (player.versions.length) versionsList.open()
                                    }
                                    GlassPopup {
                                        id: versionsList
                                        leftMargin: info.x + details.x
                                        x: Math.max(-label.x, Math.min(0, details.width - label.x - width))
                                        scale: Math.min(fitScale, details.scale, details.scale * details.width / Math.max(1, width))
                                        y: parent.height + 5; padding: 6
                                        contentItem: Column {
                                            Repeater {
                                                model: player.versions
                                                ActionButton {
                                                    required property var modelData
                                                    text: modelData.type + "  " + modelData.key
                                                    onClicked: { versionsList.close(); desk.select(modelData.key, player.song.difficulty) }
                                                }
                                            }
                                        }
                                    }
                                }
                                ActionButton {
                                    id: difficulty
                                    objectName: "difficulty"
                                    readonly property var colors: desk.difficultyColors
                                    readonly property bool multiple: (player.song.charts || []).length > 1
                                    readonly property bool selectable: multiple
                                    text: (player.song.difficultyName || "") + " · Lv." + (player.song.level || "—")
                                    hint: selectable ? "切换难度" : ""
                                    Accessible.name: selectable ? "切换难度，当前 " + text : text
                                    height: version.height
                                    width: Math.min(implicitWidth, Math.max(0, label.width - version.width - parent.spacing))
                                    implicitWidth: difficultyText.implicitWidth + difficultyText.anchors.leftMargin
                                                   + difficultyText.anchors.rightMargin
                                    enabled: selectable
                                    opacity: 1
                                    checked: multiple
                                    flat: !multiple
                                    accent: colors[player.song.difficulty] || colors[0]
                                    contentItem: Item {
                                        Ink {
                                            id: difficultyText
                                            anchors.left: parent.left
                                            anchors.leftMargin: difficulty.multiple ? 12 : 0
                                            anchors.right: parent.right
                                            anchors.rightMargin: difficulty.selectable ? 42 : anchors.leftMargin
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: difficulty.text
                                            color: difficulty.hovered ? "#ffffff" : Qt.lighter(difficulty.accent, 1.14)
                                            font.bold: true
                                            fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10
                                        }
                                        Rectangle {
                                            visible: difficulty.selectable
                                            anchors.right: parent.right; anchors.rightMargin: 31
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: 1; height: 14; color: Qt.alpha(difficulty.accent, .4)
                                        }
                                        Glyph {
                                            objectName: "difficultyArrow"
                                            visible: difficulty.selectable
                                            anchors.right: parent.right; anchors.rightMargin: 7
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: 17; height: 17
                                            symbol: "chevronDown"; tint: difficulty.accent
                                            rotation: difficultyList.visible ? 180 : 0
                                            Behavior on rotation { NumberAnimation { duration: 120 } }
                                        }
                                    }
                                    onClicked: difficultyList.visible ? difficultyList.close() : difficultyList.open()
                                    GlassPopup {
                                        id: difficultyList
                                        objectName: "difficultyList"
                                        width: Math.max(188 * prefs.fontFactor, difficulty.width) + padding * 2
                                        x: Math.max(-label.x - difficulty.x, Math.min(0, difficulty.width - width))
                                        leftMargin: info.x + details.x
                                        scale: Math.min(fitScale, details.scale, details.scale * details.width / Math.max(1, width))
                                        focus: true
                                        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
                                        y: parent.height + 5
                                        padding: 5
                                        contentItem: Column {
                                            spacing: 3
                                            Repeater {
                                                model: player.song.charts || []
                                                ActionButton {
                                                    required property var modelData
                                                    objectName: "difficultyChoice" + modelData.number
                                                    width: difficultyList.availableWidth; implicitHeight: 32; flat: true
                                                    text: modelData.name + " · Lv." + (modelData.level || "—")
                                                    checked: player.song.difficulty === modelData.number
                                                    glyph: checked ? "check" : ""
                                                    accent: difficulty.colors[modelData.number] || difficulty.colors[0]
                                                    onClicked: {
                                                        difficultyList.close()
                                                        if (!checked) desk.select(player.song.key, modelData.number)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        Rectangle {
                            id: rule
                            visible: !player.focusMode
                            x: songCard.inset; width: parent.width - 2 * x
                            y: Math.max(jacket.y + jacket.height, label.y + label.height) + (info.compact ? 12 : 20)
                            height: 1; color: songCard.refined ? Qt.alpha(player.chartAccent, .19) : "#33ffffff"
                        }
                        Grid {
                            id: metadata
                            objectName: "songMetadata"
                            visible: !player.focusMode
                            x: songCard.inset; y: rule.y + (info.compact ? 4 : 8)
                            width: parent.width - 2 * x
                            columns: details.slim ? 1 : 2; columnSpacing: 22
                            Repeater {
                                model: [
                                    ["艺术家", player.song.artist], ["谱师", player.song.designer],
                                    ["BPM 范围", player.song.bpmRange], ["谱面时长", player.song.chartDuration],
                                    ["分类", player.song.genre], ["版本", player.song.version]
                                ]
                                Item {
                                    required property var modelData
                                    required property int index
                                    width: metadata.columns === 1 ? metadata.width : (metadata.width - metadata.columnSpacing) / 2
                                    height: Math.max(info.compact ? 44 : 56, 40 * prefs.fontFactor + 4)
                                    Column {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: parent.width; spacing: 3
                                        Ink {
                                            text: modelData[0]; color: "#b6bdc7"; font.bold: !songCard.refined
                                            font.pixelSize: 11 * prefs.fontFactor; font.letterSpacing: .5
                                        }
                                        Ink {
                                            text: modelData[1] || "—"; color: "#f6faff"; font.bold: !songCard.refined || index === 2 || index === 3; font.pixelSize: 14 * prefs.fontFactor
                                            width: parent.width
                                            ToolTip.visible: truncated && detailHover.hovered
                                            ToolTip.text: text
                                            HoverHandler { id: detailHover }
                                        }
                                    }

                                }
                            }
                        }
                    }
                }
                AnalysisControls {
                    id: controls
                    interactive: true
                    artwork: jacket.texture
                    objectName: "analysisControls"
                    width: parent.width
                    player: transport
                    media: clockSource
                    strip: stripModel
                }
            }
            PreviewMenu {
                id: options
                onVolumeChanged: player.remember()
                x: (info.width - width * scale) / 2
                y: toolbar.y + toolbar.height + 8
                width: Math.max(toolbar.width, 380 + 230 * (prefs.fontFactor - 1))
                scale: Math.min(1, toolbar.width / width, (player.height - y - 10) / Math.max(1, height))
                player: transport
                audio: sound
            }
        }
    }

    RhythmStrip {
        id: strip
        objectName: "strip"
        anchors.bottom: parent.bottom
        width: parent.width
        height: Math.min(maxHeightPx, Math.round(baseHeight * player.zoom))
        prefetch: player.playing && !controls.seeking
        positionMs: player.chartMs
        readonly property int baseHeight: defaultHeight(player.height)
        // 小窗口给右侧工具栏和播放控件留出空间。窗口恢复后继续使用保存的缩放。
        readonly property int minHeightPx: Math.ceil(baseHeight / 2)
        readonly property int maxHeightPx: Math.max(minHeightPx, Math.min(baseHeight * 2, player.height - 520))
        function setHeightPx(value) {
            const target = Math.max(minHeightPx, Math.min(maxHeightPx, Math.round(value)))
            if (target !== height) player.zoom = target / baseHeight
        }
        MouseArea {
            id: markers
            objectName: "stripMarkers"
            anchors.fill: parent
            enabled: player.canEditSweep
            acceptedButtons: Qt.RightButton
            hoverEnabled: enabled
            // 即使鼠标没有移动，定位、缩放和窗口尺寸变化也要重新做命中测试。
            readonly property var point: containsMouse && enabled && !desk.savingSweep
                                         && strip.width > 0 && strip.height > 0
                                         && Number.isFinite(strip.positionMs) ? strip.eventAt(mouseX, mouseY) : ({})
            cursorShape: desk.savingSweep ? Qt.BusyCursor : point.index !== undefined ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: mouse => {
                if (desk.savingSweep) return
                const hit = strip.eventAt(mouse.x, mouse.y)
                if (hit.index === undefined) return
                if (player.canEditSweep) desk.toggleSweep(hit.index)
            }
            ToolTip.visible: point.index !== undefined
            ToolTip.delay: 380
            ToolTip.text: point.marked ? "右键取消扫键标记" : "右键标为扫键起点"
        }
        MouseArea {
            id: resizeHandle
            objectName: "stripResize"
            width: parent.width; height: 8
            hoverEnabled: true
            cursorShape: Qt.SizeVerCursor
            preventStealing: true
            property real grabOffset: 0
            onPressed: mouse => {
                player.forceActiveFocus()
                grabOffset = mouse.y
            }
            onPositionChanged: mouse => {
                if (pressed) strip.setHeightPx(strip.height - mouse.y + grabOffset)
            }
            onDoubleClicked: player.zoom = 1
            Rectangle {
                width: parent.width; height: 2
                visible: heightPanel.visible
                color: "#86e8ff"
            }
        }
        Ink {
            anchors.centerIn: parent
            width: parent.width - 40
            horizontalAlignment: Text.AlignHCenter
            visible: !strip.ready
            font.pixelSize: 13
            text: strip.error || player.song.stripError || ""
            color: "#ffad92"
        }
    }

    // 在输入框下层接收外部点击，确认高度后让原来的控件继续处理这次点击。
    MouseArea {
        anchors.fill: parent
        enabled: quickHeight.activeFocus
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onPressed: mouse => {
            player.forceActiveFocus()
            mouse.accepted = false
        }
    }
    // 固定在控制栏下方，避开 DWM 圆盘四角的黑色遮罩。移出细线时短暂保留输入框。
    Rectangle {
        id: heightPanel
        objectName: "stripHeightPanel"
        x: Math.round(info.x + (info.width - width) / 2)
        anchors.bottom: strip.top; anchors.bottomMargin: 2
        width: heightRow.width + 16; height: 30; radius: 10
        color: "#f5181b20"; border.color: "#6886e8ff"
        readonly property bool active: resizeHandle.containsMouse || resizeHandle.pressed
                                       || heightHover.hovered || quickHeight.activeFocus
        visible: player.active && !player.menuOpen && !player.obscured && (active || linger.running)
        onActiveChanged: if (!active) linger.restart()
        Timer { id: linger; interval: 800 }
        HoverHandler { id: heightHover; margin: 5 }
        Row {
            id: heightRow
            anchors.centerIn: parent
            spacing: 6
            Ink {
                anchors.verticalCenter: parent.verticalCenter
                text: "轨道高度"; font.pixelSize: 12
            }
            StripHeightField {
                id: quickHeight
                objectName: "stripHeightQuickInput"
                textScale: 1
                track: strip
                height: 24
            }
        }
        ToolTip.visible: heightHover.hovered && !quickHeight.hovered && !quickHeight.activeFocus
        ToolTip.delay: 500
        ToolTip.text: "拖动上沿或输入高度，双击上沿恢复默认"
    }
}
