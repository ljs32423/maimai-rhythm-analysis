import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtMultimedia
import Mra 1.0

Item {
    id: player
    property bool immersive: false
    property bool obscured: false
    property var song: desk.song
    // 直录时由录制时钟驱动同一个 VideoOutput，不再启动第二个 DWM 预览。
    readonly property bool recorded: !!song.video || desk.recording
    readonly property bool nativeView: !!song.track && !desk.recording
    readonly property bool exporting: desk.exporting
    readonly property bool sameChart: desk.job.song === song.key && desk.job.difficulty === song.difficulty
    readonly property bool hasMedia: !!song.track || recorded
    property real shift: 0
    property real clockMs: 0
    property real speed: prefs.initialPlayback.speed
    property real zoom: prefs.initialPlayback.zoom
    property real rate: desk.recording ? 1 : prefs.initialPlayback.rate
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
    readonly property bool playing: desk.recording ? active
                                   : nativeView ? liveView.playing : media.playbackState === MediaPlayer.PlayingState
    readonly property bool active: !!song.key && !desk.loading
    readonly property bool canEditSweep: active && strip.ready && !playing && !exporting && desk.sweepInfo.editable
    readonly property bool canChooseCover: active && strip.ready && !exporting && !desk.savingSweep && !desk.recording
    signal expand()
    signal skip(int step)
    signal editMeter()
    signal message(string text)

    function prepareViewer() {
        if (!nativeView || exporting || !song.key || desk.loading) return
        liveView.select(song.key, song.difficulty, clockMs, rate, speed, level, viewerKeys)
    }
    onExportingChanged: {
        if (!exporting) prepareViewer()
        else if (!nativeView) media.pause()
    }
    function remember() {
        if (initialized && !desk.recording) prefs.updatePlayback({rate, speed, zoom, volume: options.volume,
                                               muted: sound.muted, keys: viewerKeys})
    }
    onRateChanged: { remember(); if (nativeView) liveView.timing(rate, speed) }
    onSpeedChanged: { remember(); if (nativeView) liveView.timing(rate, speed) }
    onZoomChanged: remember()
    onLevelChanged: if (nativeView) liveView.audio(level, viewerKeys)
    onViewerKeysChanged: { remember(); if (nativeView) liveView.audio(level, viewerKeys) }
    onPlayingChanged: if (playing && song.key && !desk.recording) prefs.recordPlay(song.key)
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
            if (exporting) return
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
        if (!active || !media.seekable || (nativeView && exporting)) return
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
            }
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
        videoOutput: desk.recording ? null : video
        playbackRate: player.rate
        onErrorOccurred: (error, reason) => player.message("无法播放媒体：" + reason)
        onPositionChanged: (position) => {
            if (player.nativeView || desk.recording) return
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
            if (player.nativeView || desk.recording) return
            player.clockMs = position
            player.awaitingAudio = player.playing
            player.correction = 0
        }
    }
    FrameAnimation {
        running: player.playing && !desk.recording
        onTriggered: {
            if (player.nativeView) {
                if (liveView.busy) return
                const now = liveView.position()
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
    signal showExport(bool chooseFolder)
    signal showMovieSettings()
    signal exportCovers()
    signal chooseCover(int index)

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
            anchors.rightMargin: info.width + analysis.panelMargin
            height: parent.height
            Item {
                anchors.centerIn: parent
                anchors.horizontalCenterOffset: -analysis.leftShift
                width: Math.min(parent.width, parent.height)
                height: width
                Rectangle { anchors.fill: parent; color: "black" }
                Item {
                    objectName: "viewerViewport"
                    anchors.fill: parent
                    visible: player.nativeView && player.active && !player.obscured && !player.exporting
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
                    visible: !player.hasMedia || (player.nativeView && (!liveView.ready || player.exporting))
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
                              : player.exporting ? "正在导出视频，完成后恢复实时预览"
                              : liveView.error || player.preparing || "正在加载 MajdataViewX…"
                        font.pixelSize: 15; font.bold: true
                        color: liveView.error ? "#ffbf88" : "#dfe6f4"
                    }
                    ActionButton {
                        visible: player.nativeView && !!liveView.error && !player.exporting
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: "重试"; highlighted: true
                        onClicked: player.prepareViewer()
                    }
                }
            }
        }

        Item {
            id: info
            anchors.right: parent.right
            anchors.rightMargin: analysis.panelMargin + analysis.leftShift
            width: analysis.metrics.column
            height: parent.height
            readonly property real padding: analysis.metrics.padding
            readonly property bool compact: height < 640

            GlassPane {
                id: toolbar
                anchors.left: details.left; anchors.right: details.right
                anchors.top: parent.top; anchors.topMargin: info.compact ? 10 : 20
                visible: !player.immersive
                height: 48; radius: 24
                // 窄窗口收紧文字按钮两侧的留白。
                readonly property int trim: width < 448 ? 11 : 0
                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 6; anchors.rightMargin: 6
                    spacing: 1
                    ActionButton {
                        objectName: "toLibrary"
                        Layout.preferredWidth: implicitWidth - toolbar.trim
                        text: "歌曲库"; flat: true; glyph: "grid"; font.pixelSize: 13
                        hint: "返回歌曲库  Esc"; onClicked: player.home()
                    }
                    Item { Layout.fillWidth: true }
                    ActionButton {
                        objectName: "export"
                        Layout.preferredWidth: implicitWidth - toolbar.trim
                        enabled: !desk.savingSweep
                        readonly property bool ready: player.sameChart && desk.job.status === "completed"
                        readonly property bool failed: player.sameChart && desk.job.status === "failed"
                        text: player.exporting ? "导出中" : ready ? "查看成片" : failed ? "导出失败" : "导出视频"
                        flat: true; glyph: "download"; font.pixelSize: 13
                        hint: player.exporting || ready || failed ? "" : "导出 MP4 和两张投稿封面\n"
                              + "在「播放选项」中调整导出设置和封面选段"
                        onClicked: player.showExport(!player.exporting && !ready && !failed)
                    }
                    ActionButton {
                        objectName: "sourceButton"
                        Layout.preferredWidth: implicitWidth - toolbar.trim
                        enabled: !desk.savingSweep
                        text: "播放选项"; flat: true; glyph: "settings"; font.pixelSize: 13
                        onClicked: options.open()
                    }
                    ActionButton {
                        hint: "全屏  F11"; flat: true; glyph: "expand"
                        onClicked: player.expand()
                    }
                }
            }

            Column {
                id: details
                width: parent.width - info.padding * 2
                anchors.centerIn: parent
                // 曲名换行时也给轨道高度框预留空隙，不在鼠标悬停时移动控件。
                anchors.verticalCenterOffset: toolbar.visible
                    ? Math.min(26, (info.height - height) / 2 - heightPanel.height - 4) : 0
                spacing: info.compact ? 12 : 18
                GlassPane {
                    width: parent.width
                    height: metadata.y + metadata.height + (info.compact ? 12 : 20)
                    readonly property int inset: info.compact ? 16 : 22
                    Artwork {
                        id: jacket
                        objectName: "playerJacket"
                        x: parent.inset; y: parent.inset
                        width: info.compact ? 73 : 88; height: width
                        source: player.song.cover || ""
                    }
                    Column {
                        id: label
                        anchors.left: jacket.right; anchors.leftMargin: 16
                        anchors.right: parent.right; anchors.rightMargin: parent.inset
                        y: jacket.y + Math.max(0, (jacket.height - height) / 2)
                        spacing: info.compact ? 7 : 10
                        Ink {
                            width: parent.width
                            text: player.song.title || ""
                            font.pixelSize: info.compact ? 20 : Math.max(22, Math.min(32, player.width * .018))
                            font.weight: Font.ExtraBold; color: "#ffffff"
                            wrapMode: Text.Wrap; maximumLineCount: info.height >= 740 ? 3 : 2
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
                                implicitWidth: player.versions.length ? 66 : 45
                                text: (player.song.chartType || "") + (player.versions.length ? "  ⇄" : "")
                                font.pixelSize: 12; checked: true
                                accent: player.song.chartType === "DX" ? "#ffb563" : "#78d6ff"
                                hint: player.versions.length ? "切换同名歌曲的标准谱和 DX 谱" : "谱面类型"
                                onClicked: {
                                    if (player.versions.length === 1) desk.select(player.versions[0].key, player.song.difficulty)
                                    else if (player.versions.length) versionsList.open()
                                }
                                GlassPopup {
                                    id: versionsList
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
                                readonly property bool selectable: (player.song.charts || []).length > 1
                                text: (player.song.difficultyName || "") + " · Lv." + (player.song.level || "—")
                                hint: selectable ? "切换难度" : ""
                                Accessible.name: selectable ? "切换难度，当前 " + text : text
                                height: version.height
                                width: Math.min(implicitWidth, Math.max(0, label.width - version.width - parent.spacing))
                                implicitWidth: difficultyText.implicitWidth + (selectable ? 54 : 0)
                                enabled: selectable
                                opacity: 1
                                checked: selectable
                                flat: !selectable
                                accent: colors[player.song.difficulty] || colors[0]
                                contentItem: Item {
                                    Ink {
                                        id: difficultyText
                                        anchors.left: parent.left
                                        anchors.leftMargin: difficulty.selectable ? 12 : 0
                                        anchors.right: parent.right
                                        anchors.rightMargin: difficulty.selectable ? 42 : 0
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
                                                width: Math.max(188, difficulty.width); implicitHeight: 32; flat: true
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
                        x: parent.inset; width: parent.width - 2 * x
                        y: Math.max(jacket.y + jacket.height, label.y + label.height) + (info.compact ? 12 : 20)
                        height: 1; color: "#33ffffff"
                    }
                    Grid {
                        id: metadata
                        x: parent.inset; y: rule.y + (info.compact ? 4 : 8)
                        width: parent.width - 2 * x
                        columns: 2; columnSpacing: 22
                        Repeater {
                            model: [
                                ["艺术家", player.song.artist], ["谱师", player.song.designer],
                                ["BPM 范围", player.song.bpmRange], ["谱面时长", player.song.chartDuration],
                                ["分类", player.song.genre], ["版本", player.song.version]
                            ]
                            Item {
                                required property var modelData
                                width: (metadata.width - metadata.columnSpacing) / 2
                                height: info.compact ? 44 : 56
                                Column {
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: parent.width; spacing: 3
                                    Ink {
                                        text: modelData[0]; color: "#b6bdc7"; font.bold: true
                                        font.pixelSize: 11; font.letterSpacing: .5
                                    }
                                    Ink {
                                        text: modelData[1] || "—"; color: "#f6faff"; font.bold: true; font.pixelSize: 14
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
                AnalysisControls {
                    id: controls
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
                x: info.padding
                y: toolbar.y + toolbar.height + 8
                width: details.width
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
            enabled: !player.playing && (player.canChooseCover || player.canEditSweep)
            acceptedButtons: Qt.LeftButton | Qt.RightButton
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
                if (mouse.button === Qt.LeftButton && player.canChooseCover) player.chooseCover(hit.index)
                else if (mouse.button === Qt.RightButton && player.canEditSweep) desk.toggleSweep(hit.index)
            }
            ToolTip.visible: point.index !== undefined
            ToolTip.delay: 380
            ToolTip.text: "左键从这里选取封面节奏段" + (!player.canEditSweep ? ""
                          : point.marked ? "\n右键取消扫键标记" : "\n右键标为扫键起点")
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
                track: strip
                height: 24
            }
        }
        ToolTip.visible: heightHover.hovered && !quickHeight.hovered && !quickHeight.activeFocus
        ToolTip.delay: 500
        ToolTip.text: "拖动上沿或输入高度，双击上沿恢复默认"
    }
}
