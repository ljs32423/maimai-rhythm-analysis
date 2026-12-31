pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPane {
    id: controls
    required property var player
    required property var strip
    required property var media
    readonly property alias seeking: seek.pressed
    readonly property alias seekValue: seek.value
    readonly property bool editing: rateBox.editing || delayBox.editing
    readonly property bool navigating: navigation.visible
    function openNavigation() {
        if (enabled && strip.ready && media.seekable) navigation.open()
    }
    // 轨道拉高后，上方可用空间也可能比小窗口更少。
    readonly property bool compact: player.height < 748 || player.height - strip.height < 560
    readonly property bool narrow: width < 455
    readonly property int gap: compact ? 8 : 12
    readonly property int padX: compact ? 14 : 18
    readonly property int padY: compact ? 12 : 18
    readonly property real inner: width - 2 * padX
    readonly property bool wrapSeek: inner < status.contentWidth + 3 * gap + 280
    implicitHeight: timing.y + timing.height + padY
    density: refined ? .72 : .59
    readonly property color theme: refined ? player.chartAccent : "#84e7ff"
    enabled: player.active && player.hasMedia

    component ControlButton: ActionButton {
        width: controls.compact ? 34 : 38
        height: width
        iconSize: 18
        onPressed: controls.forceActiveFocus()
    }

    component Status: Rectangle {
        id: badge
        property bool meter: false
        height: controls.compact ? 30 : 32
        width: Math.max(content.width + (controls.compact ? 18 : 22),
                        meter ? (controls.compact ? 62 : 68) : (controls.compact ? 72 : 82))
        radius: height / 2
        color: meter ? "#115cffdc" : "#1a86e8ff"
        border.color: "#375cffdc"
        RowLayout {
            id: content
            anchors.centerIn: parent
            spacing: badge.meter ? 5 : 4
            Text {
                Layout.alignment: Qt.AlignBaseline
                text: badge.meter ? "拍号" : "小节"
                font.pixelSize: controls.compact ? 11 : 12
                font.bold: true
                color: badge.meter ? "#a3ebdc" : "#b3ebff"
            }
            Text {
                id: number
                Layout.alignment: Qt.AlignBaseline
                text: badge.meter ? controls.strip.signature || "—" : controls.strip.measure || 1
                color: "white"
                font.family: "Consolas"
                font.pixelSize: controls.compact ? 13 : 14
                font.bold: true
            }
            Text {
                Layout.alignment: Qt.AlignBaseline
                visible: !badge.meter
                text: "/ " + (controls.player.song.measureCount || "—")
                color: "#d1d6de"
                font: number.font
            }
        }
    }

    component Capsule: Rectangle {
        property bool dragging: false
        readonly property bool hot: hover.hovered || dragging
        HoverHandler { id: hover }
        radius: controls.refined ? 9 : height / 2
        color: controls.refined ? (hot ? "#42101925" : "transparent") : hot ? "#90000000" : "#58000000"
        border.color: controls.refined ? "transparent" : hot ? "#809bdeef" : "#30ffffff"
    }

    component Track: Slider {
        id: track
        required property color accent
        required property bool expanded
        property real origin: 0
        hoverEnabled: true
        focusPolicy: Qt.NoFocus
        onPressedChanged: if (pressed) controls.forceActiveFocus()
        padding: 0
        implicitHeight: 24
        background: Rectangle {
            y: (track.height - height) / 2
            width: track.width
            height: track.expanded ? 6 : 4
            radius: 3
            color: "#48ffffff"
            Behavior on height { NumberAnimation { duration: 150 } }
            Rectangle {
                x: Math.min(track.visualPosition, track.origin) * parent.width
                width: Math.abs(track.visualPosition - track.origin) * parent.width
                height: parent.height
                radius: 3
                color: track.accent
            }
        }
        handle: Rectangle {
            x: track.visualPosition * (track.width - width)
            y: (track.height - height) / 2
            width: 12; height: 12; radius: 6
            color: "#ffffff"
            border.color: Qt.lighter(track.accent, 1.2)
            scale: track.expanded ? 1.22 : 1
            Behavior on scale { NumberAnimation { duration: 120 } }
        }
    }

    Row {
        id: status
        readonly property real contentWidth: playback.width + indicators.width + bookmark.width
        x: controls.padX
        y: controls.padY
        spacing: controls.wrapSeek ? Math.max(controls.gap, (controls.inner - contentWidth) / 2) : controls.gap
        Row {
            id: playback
            spacing: 6
            ControlButton {
                objectName: "play"
                glyph: controls.player.playing ? "pause" : "play"
                highlighted: true
                accent: controls.refined ? controls.theme : "#85e6ff"
                hint: controls.player.playing ? "暂停" : "播放"
                onClicked: controls.player.toggle()
            }
            ControlButton {
                objectName: "rewind"
                flat: controls.refined
                glyph: "recent"
                hint: "回到开头"
                enabled: controls.media.seekable
                onClicked: {
                    if (controls.player.playing) controls.player.toggle()
                    controls.player.jump(0)
                }
            }
        }
        Row {
            id: indicators
            anchors.verticalCenter: parent.verticalCenter
            spacing: controls.gap
            Status {
                objectName: "measureBadge"
                border.color: measureHover.hovered ? "#86e8ff" : "#4486e8ff"
                scale: measureTap.pressed ? .97 : 1
                Behavior on scale { NumberAnimation { duration: 100 } }
                HoverHandler { id: measureHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { id: measureTap; onTapped: controls.openNavigation() }
                ToolTip.visible: measureHover.hovered
                ToolTip.text: "跳转小节、变速、扫键与书签  Ctrl + G"
                ToolTip.delay: 300
            }
            Status { meter: true }
        }
        ActionButton {
            id: bookmark
            objectName: "bookmark"
            flat: controls.refined
            anchors.verticalCenter: parent.verticalCenter
            width: height; height: playback.height
            glyph: "bookmark"; iconSize: 18
            checked: controls.player.marked; accent: "#ffcc62"
            enabled: controls.strip.ready
            hint: (checked ? "移除书签" : "标记当前小节") + "  Ctrl + B"
            onClicked: controls.player.toggleBookmark()
        }
    }
    NavigationPopup {
        id: navigation
        x: 0; y: -height - 5
        width: Math.min(controls.width, 422)
        player: controls.player
        strip: controls.strip
    }

    Capsule {
        id: seekBox
        x: controls.wrapSeek ? controls.padX : status.x + status.width + controls.gap
        y: controls.wrapSeek ? status.y + status.height + controls.gap
                             : status.y + (status.height - height) / 2
        width: controls.width - x - controls.padX
        height: controls.compact ? 30 : 34
        dragging: seek.pressed
        Track {
            id: seek
            objectName: "seek"
            anchors.left: parent.left
            anchors.leftMargin: controls.compact ? 9 : 11
            anchors.right: timeReadout.left
            anchors.rightMargin: 10
            anchors.verticalCenter: parent.verticalCenter
            height: parent.height
            accent: controls.theme
            expanded: seekBox.hot
            enabled: controls.media.seekable
            Accessible.name: "播放进度"
            from: 0; to: Math.max(1, controls.media.duration)
            Binding on value {
                when: !seek.pressed
                value: Math.min(seek.to, controls.player.clockMs)
                restoreMode: Binding.RestoreNone
            }
            onPressedChanged: if (!pressed && enabled) controls.player.jump(value)
            HoverHandler { id: seekHover }
            Rectangle {
                id: preview
                objectName: "seekPreview"
                readonly property real progress: seek.pressed ? seek.position : Math.min(1, Math.max(0,
                    (seekHover.point.position.x - seek.handle.width / 2) / Math.max(1, seek.width - seek.handle.width)))
                readonly property real targetMs: progress * seek.to
                readonly property int measure: visible && controls.strip.ready ? controls.player.measureAt(targetMs) : 0
                visible: controls.refined && seek.enabled && (seekHover.hovered || seek.pressed)
                x: seek.handle.width / 2 + progress * (seek.width - seek.handle.width) - width / 2
                anchors.verticalCenter: parent.verticalCenter
                width: 2; height: 16; radius: 1
                color: controls.theme
                opacity: seek.pressed ? 0 : .95
            }
        }
        // 借用原有时间区显示目标位置，不遮住当前小节和拍号。
        Column {
            visible: preview.visible
            anchors.centerIn: timeReadout
            width: timeReadout.width
            Ink {
                width: parent.width; horizontalAlignment: Text.AlignHCenter
                color: controls.theme; font.bold: true; font.pixelSize: 12
                text: "定位  " + controls.player.stamp(preview.targetMs)
            }
            Ink {
                visible: preview.measure > 0
                width: parent.width; horizontalAlignment: Text.AlignHCenter
                font.pixelSize: 11
                text: "第 " + preview.measure + " 小节"
            }
        }
        Text {
            id: timeReadout
            visible: !preview.visible
            anchors.right: parent.right
            anchors.rightMargin: controls.compact ? 7 : 9
            anchors.verticalCenter: parent.verticalCenter
            width: controls.compact ? 90 : 100
            text: controls.player.stamp(controls.player.position) + " / " + controls.player.stamp(controls.media.duration)
            horizontalAlignment: Text.AlignHCenter
            color: "#e3e6eb"
            font.family: "Consolas"
            font.pixelSize: controls.compact ? 11 : 12
            font.bold: true
        }
    }

    component Timing: Capsule {
        id: box
        property bool delay: false
        readonly property bool editing: spin.activeFocus
        readonly property int factor: delay ? 1 : 100
        readonly property string label: delay ? "节奏条延迟（毫秒）" : "播放倍速"
        ToolTip.visible: delay && hot && !dragging
        ToolTip.delay: 450
        ToolTip.text: "只调整下方节奏条，正值推迟，负值提前。圆盘、原曲和键音保持不变。"
        height: controls.compact ? 34 : 38
        width: (controls.inner - timing.spacing) / 2
        dragging: slider.pressed
        function apply(number) {
            if (delay) controls.player.shift = number
            else controls.player.rate = number / 100
        }
        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: controls.narrow ? 7 : 9
            anchors.rightMargin: anchors.leftMargin
            spacing: controls.compact ? 5 : 6
            Text {
                text: box.delay ? "延迟" : "倍速"
                font.pixelSize: controls.compact ? 11 : 12
                color: "#e3e6eb"
                font.bold: true
            }
            Track {
                id: slider
                objectName: box.delay ? "delaySlider" : "speedSlider"
                Layout.fillWidth: true
                Layout.minimumWidth: 20
                Layout.leftMargin: 2
                Layout.rightMargin: 2
                accent: box.delay ? "#4dd0e1" : "#ff8a65"
                origin: box.delay ? .5 : 0
                expanded: box.hot
                Accessible.name: box.label
                from: box.delay ? -1000 : .25
                to: box.delay ? 1000 : 2
                stepSize: 1 / box.factor
                snapMode: Slider.SnapAlways
                value: box.delay ? controls.player.shift : controls.player.rate
                // 变速会让 MajdataViewX 重新定位，拖动时只预览数值，松手后提交一次。
                onMoved: if (box.delay || !controls.player.nativeView) box.apply(Math.round(value * box.factor))
                onPressedChanged: if (!pressed && !box.delay && controls.player.nativeView)
                                      box.apply(Math.round(value * box.factor))
            }
            SpinBox {
                id: spin
                objectName: box.delay ? "delayInput" : "speedInput"
                Layout.preferredWidth: controls.narrow ? 53 : 58
                Layout.preferredHeight: 24
                padding: 1
                rightPadding: 14
                editable: true
                from: box.delay ? -1000 : 25
                to: box.delay ? 1000 : 200
                value: Math.round(slider.value * box.factor)
                Accessible.name: box.label
                validator: DoubleValidator {
                    locale: "C"
                    notation: DoubleValidator.StandardNotation
                    bottom: slider.from; top: slider.to
                    decimals: box.delay ? 0 : 2
                }
                textFromValue: (number, locale) => (number / box.factor).toFixed(box.delay ? 0 : 2)
                valueFromText: (input, locale) => {
                    const number = parseFloat(input)
                    return Number.isFinite(number) ? Math.round(number * box.factor) : (box.delay ? 0 : 100)
                }
                onValueModified: box.apply(value)
                contentItem: TextInput {
                    text: spin.displayText
                    font.family: "Consolas"
                    font.pixelSize: 11
                    font.bold: true
                    color: "#ffffff"
                    selectByMouse: true
                    validator: spin.validator
                    // 确认输入后把焦点交回播放器，恢复空格和方向键快捷操作。
                    onAccepted: Qt.callLater(() => {
                        if (spin.activeFocus) controls.forceActiveFocus()
                    })
                    horizontalAlignment: TextInput.AlignHCenter
                    verticalAlignment: TextInput.AlignVCenter
                }
                background: Rectangle {
                    radius: 6
                    color: "#80000000"
                    border.color: spin.activeFocus ? slider.accent : controls.refined ? "#16ffffff" : "#3cffffff"
                }
                up.indicator: Text {
                    x: spin.width - width - 2; y: 1
                    width: 12; height: 11
                    horizontalAlignment: Text.AlignHCenter
                    text: "▲"; font.pixelSize: 8
                    color: spin.up.hovered ? slider.accent : "#bfc3d3"
                }
                down.indicator: Text {
                    x: spin.width - width - 2; y: 12
                    width: 12; height: 11
                    horizontalAlignment: Text.AlignHCenter
                    text: "▼"; font.pixelSize: 8
                    color: spin.down.hovered ? slider.accent : "#bfc3d3"
                }
            }
            Text {
                visible: box.delay
                text: "ms"
                font.pixelSize: 11
                font.bold: true
                color: "#b3d6d9e3"
            }
        }
    }
    Row {
        id: timing
        x: controls.padX
        y: Math.max(status.y + status.height, seekBox.y + seekBox.height) + controls.gap
        spacing: controls.narrow ? 6 : 10
        Timing { id: rateBox }
        Timing { id: delayBox; delay: true }
    }
}
