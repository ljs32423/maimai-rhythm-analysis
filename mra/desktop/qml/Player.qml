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
    property bool recorded: false
    property bool useViewer: liveView.supported
    readonly property bool nativeView: useViewer && !recorded && !!song.track
    readonly property bool exporting: desk.exporting
    readonly property bool sameChart: desk.job.song === song.key && desk.job.difficulty === song.difficulty
    readonly property bool hasMedia: !!(recorded ? song.video : song.track)
    property real shift: 0
    property real clockMs: 0
    property real speed: 7.5
    property real zoom: 1
    property real loopA: -1
    property real loopB: -1
    property real rate: 1
    property bool keys: false
    property bool viewerKeys: true
    readonly property real level: sound.muted ? 0 : options.volume
    property bool awaitingAudio: false
    property real correction: 0
    property real resumeAt: -1
    readonly property real position: controls.seeking ? controls.seekValue : clockMs
    readonly property real chartMs: position - (recorded ? (song.videoMs || 0) : (song.firstMs || 0)) - shift
    readonly property bool playing: nativeView ? liveView.playing : media.playbackState === MediaPlayer.PlayingState
    readonly property bool active: !!song.key && !desk.loading
    signal expand()
    signal skip(int step)
    signal edit(int tab)
    signal message(string text)

    function prepareViewer() {
        if (!nativeView || exporting || !song.key || desk.loading) return
        liveView.select(song.key, song.difficulty, clockMs, rate, speed, level, viewerKeys)
    }
    onExportingChanged: {
        if (!exporting) prepareViewer()
        else if (!nativeView) media.pause()
    }
    onRateChanged: if (nativeView) liveView.timing(rate, speed)
    onSpeedChanged: if (nativeView) liveView.timing(rate, speed)
    onLevelChanged: if (nativeView) liveView.audio(level, viewerKeys)
    onViewerKeysChanged: if (nativeView) liveView.audio(level, viewerKeys)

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
            if (media.mediaStatus === MediaPlayer.EndOfMedia) jump(loopA >= 0 ? loopA : 0)
            media.play()
        }
    }
    function jump(ms) {
        if (!media.seekable) return
        keySounds.reset()
        correction = 0
        clockMs = Math.max(0, Math.min(media.duration, ms))
        if (nativeView) {
            liveView.seek(clockMs)
            return
        }
        media.position = Math.round(clockMs)
    }
    function mark() {
        if (loopA < 0) loopA = position
        else if (loopB < 0) {
            if (position - loopA < 200) {
                message("请在 A 点之后至少 0.2 秒设置 B 点")
                return
            }
            loopB = position
            jump(loopA)
        } else loopA = loopB = -1
    }
    function reset() {
        media.stop()
        clockMs = shift = 0
        loopA = loopB = -1
    }
    function switchSource(mode) {
        const toVideo = mode === "video"
        const target = Math.max(0, chartMs + shift + ((toVideo ? song.videoMs : song.firstMs) || 0))
        const sameTrack = !recorded && !toVideo
        if (nativeView) liveView.release()
        media.stop()
        keySounds.reset()
        resumeAt = toVideo || (!sameTrack && mode === "simple") ? target : -1
        loopA = loopB = -1
        if (!toVideo) useViewer = mode === "viewer"
        recorded = toVideo
        clockMs = target
        if (nativeView) prepareViewer()
        else if (sameTrack) jump(target)
    }
    Connections {
        target: liveView
        function onChanged() {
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
                player.recorded = !incoming.track && !!incoming.video
                player.resumeAt = -1
            }
            player.song = incoming
            if (player.nativeView) player.prepareViewer()
            else liveView.release()
        }
    }
    Component.onCompleted: {
        song = desk.song
        prepareViewer()
    }

    MediaPlayer {
        id: media
        objectName: "media"
        source: (player.recorded ? player.song.video : player.song.track) || ""
        audioOutput: AudioOutput { id: sound; volume: options.volume }
        videoOutput: video
        playbackRate: player.rate
        onErrorOccurred: (error, reason) => player.message("无法播放媒体：" + reason)
        onMediaStatusChanged: {
            if ((mediaStatus === MediaPlayer.LoadedMedia || mediaStatus === MediaPlayer.BufferedMedia)
                    && player.resumeAt >= 0 && seekable) {
                player.jump(player.resumeAt)
                player.resumeAt = -1
            }
        }
        onPositionChanged: {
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
            keySounds.reset()
        }
    }
    FrameAnimation {
        running: player.playing
        onTriggered: {
            if (player.nativeView) {
                if (liveView.busy) return
                const now = liveView.position()
                if (player.loopB >= 0 && now >= player.loopB && !controls.seeking) player.jump(player.loopA)
                else if (media.duration > 0 && now >= media.duration) {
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
            if (player.loopB >= 0 && next >= player.loopB && !controls.seeking) player.jump(player.loopA)
            else player.clockMs = Math.min(media.duration, media.position + 90 * player.rate, next)
            if (player.keys && !player.recorded && !controls.seeking)
                keySounds.advance(player.clockMs - (player.song.firstMs || 0), sound.muted ? 0 : sound.volume)
        }
    }

    readonly property bool menuOpen: options.visible || difficultyList.visible
    readonly property bool editing: controls.editing
    readonly property var transport: player
    readonly property var stripModel: strip
    readonly property var clockSource: media
    signal home()
    signal showExport()

    // 分析页只显示正方形谱面。窗口大小变化时只调整 DWM 目标区域。
    Item {
        id: upper
        width: parent.width
        height: parent.height - strip.height
        Item {
            id: pane
            anchors.left: parent.left
            anchors.leftMargin: Math.max(4, Math.min(8, player.width * .005))
            anchors.right: info.left
            height: parent.height
            Item {
                id: square
                anchors.centerIn: parent
                width: Math.min(parent.width, parent.height)
                height: width
                Playfield {
                    id: circle
                    objectName: "circle"
                    anchors.fill: parent
                    visible: !player.recorded && !player.nativeView
                    // QQuickPaintedItem 收到 update() 后，即使不可见也可能重新绘制纹理。
                    positionMs: visible ? player.chartMs : 0
                    speed: player.speed
                }
                Item {
                    objectName: "viewerViewport"
                    anchors.fill: parent
                    visible: player.nativeView && player.active && !player.obscured && !player.exporting
                }
                VideoOutput {
                    id: video
                    anchors.fill: parent
                    visible: player.recorded
                    fillMode: VideoOutput.PreserveAspectFit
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
                              : liveView.error || "正在加载 MajdataViewX…"
                        font.pixelSize: 15; font.bold: true
                        color: liveView.error ? "#ffbf88" : "#dfe6f4"
                    }
                    Row {
                        visible: player.nativeView && !!liveView.error && !player.exporting
                        anchors.horizontalCenter: parent.horizontalCenter
                        spacing: 10
                        ActionButton { text: "重试"; highlighted: true; onClicked: player.prepareViewer() }
                        ActionButton { text: "使用简图"; onClicked: player.switchSource("simple") }
                    }
                }
            }
        }

        Item {
            id: info
            anchors.right: parent.right
            anchors.rightMargin: Math.min(56, Math.max(24, player.width * .04))
            width: Math.max(430, Math.min(820, player.width * .34))
            height: parent.height
            readonly property real padding: Math.min(44, Math.max(24, player.width * .022))
            readonly property bool compact: height < 580

            // 桌面入口留在右栏上沿。全屏时只保留网页版原有的信息与控制。
            RowLayout {
                anchors.left: details.left; anchors.right: details.right
                anchors.top: parent.top; anchors.topMargin: info.compact ? 5 : 13
                visible: !player.immersive
                spacing: 1
                ActionButton {
                    objectName: "toLibrary"
                    text: "歌曲库"; flat: true; glyph: "grid"; font.pixelSize: 12
                    hint: "返回歌曲库  Esc"; onClicked: player.home()
                }
                Item { Layout.fillWidth: true }
                ActionButton {
                    objectName: "export"
                    readonly property bool ready: player.sameChart && desk.job.status === "completed"
                    readonly property bool failed: player.sameChart && desk.job.status === "failed"
                    text: player.exporting ? "导出中" : ready ? "查看成片" : failed ? "导出失败" : "导出视频"
                    flat: true; glyph: "download"; font.pixelSize: 12
                    onClicked: {
                        if (!player.exporting && !ready && !failed) desk.export()
                        player.showExport()
                    }
                }
                ActionButton {
                    objectName: "sourceButton"
                    text: "播放选项"; flat: true; glyph: "settings"; font.pixelSize: 12
                    onClicked: options.open()
                }
                ActionButton {
                    hint: "全屏  F11"; flat: true; glyph: "expand"
                    onClicked: player.expand()
                }
            }

            Column {
                id: details
                width: parent.width - info.padding * 2
                anchors.centerIn: parent
                Ink {
                    id: title
                    width: parent.width
                    text: player.song.title || ""
                    font.pixelSize: Math.max(23, Math.min(36, player.width * .02))
                    font.weight: Font.ExtraBold; color: "#f5f5f7"
                    wrapMode: Text.Wrap
                    maximumLineCount: info.compact ? 2 : Math.max(2, Math.floor((info.height - 450) / 48))
                    ToolTip.visible: truncated && songHover.hovered
                    ToolTip.text: text
                    HoverHandler { id: songHover }
                }
                Item { width: 1; height: 7 }
                Row {
                    id: difficulty
                    objectName: "difficulty"
                    spacing: 6
                    Ink {
                        text: (player.song.difficultyName || "") + " · Lv." + (player.song.level || "—")
                        color: diffHover.hovered ? "#f1f4ff" : "#a9adb8"
                        font.bold: true; font.letterSpacing: .52
                    }
                    Ink {
                        visible: (player.song.charts || []).length > 1 && (!player.immersive || diffHover.hovered)
                        color: "#949aaa"; text: "▾"
                    }
                    HoverHandler { id: diffHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: difficultyList.open() }
                    Popup {
                        id: difficultyList
                        objectName: "difficultyList"
                        y: parent.height + 5
                        padding: 5
                        background: Rectangle { color: "#11121a"; border.color: "#343745"; radius: 11 }
                        contentItem: Column {
                            spacing: 3
                            Repeater {
                                model: player.song.charts || []
                                ActionButton {
                                    required property var modelData
                                    width: 182; implicitHeight: 32; flat: true
                                    text: modelData.name + "  " + modelData.level
                                    checked: player.song.difficulty === modelData.number
                                    accent: ["","#45c8ff","#9ade51","#ffd54f","#ff7d7d","#cf8bff","#f2ecff","#49d7ff"][modelData.number]
                                    onClicked: {
                                        difficultyList.close()
                                        if (!checked) desk.select(player.song.key, modelData.number)
                                    }
                                }
                            }
                        }
                    }
                }
                Item { width: 1; height: info.compact ? 12 : 18 }
                Rectangle { width: parent.width; height: 1; color: "#1c1c1c" }
                Item { width: 1; height: info.compact ? 8 : 12 }
                Grid {
                    id: metadata
                    width: parent.width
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
                            height: info.compact ? 46 : 54
                            Column {
                                anchors.verticalCenter: parent.verticalCenter
                                width: parent.width; spacing: 3
                                Ink {
                                    text: modelData[0]; color: "#737786"; font.bold: true
                                    font.pixelSize: 10; font.letterSpacing: .8
                                }
                                Ink {
                                    text: modelData[1] || "—"; color: "#e3e4ea"; font.bold: true
                                    width: parent.width
                                    ToolTip.visible: truncated && detailHover.hovered
                                    ToolTip.text: text
                                    HoverHandler { id: detailHover }
                                }
                            }
                            Rectangle { width: parent.width; height: 1; anchors.bottom: parent.bottom; color: "#131313" }
                        }
                    }
                }
                Item { width: 1; height: Math.max(14, Math.min(24, player.width * .014)) }
                AnalysisControls {
                    id: controls
                    objectName: "analysisControls"
                    width: Math.min(720, parent.width)
                    player: transport
                    media: clockSource
                    strip: stripModel
                }
            }
            PreviewMenu {
                id: options
                x: info.padding
                y: 50
                width: details.width
                player: transport
                media: clockSource
                audio: sound
            }
        }
    }

    RhythmStrip {
        id: strip
        objectName: "strip"
        anchors.bottom: parent.bottom
        width: parent.width
        height: implicitHeight
        positionMs: player.chartMs
        zoom: player.zoom
        Ink {
            anchors.centerIn: parent
            width: parent.width - 40
            horizontalAlignment: Text.AlignHCenter
            visible: !strip.ready
            text: strip.error || player.song.stripError || ""
            color: "#ffad92"
        }
    }
}
