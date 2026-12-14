pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// 与 make_html.py 的分析页共用布局断点、单位和数值范围。
Rectangle {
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
    readonly property bool compact: player.width <= 700 || player.height <= 620
    readonly property bool narrow: player.width <= 1400 || width < 420
    readonly property int gap: compact ? 5 : 10
    readonly property int padX: compact ? 9 : 13
    readonly property int padY: compact ? 8 : 12
    readonly property real inner: width - 2 * padX
    readonly property bool wrapSeek: inner < status.width + gap + (compact ? 190 : 250)
    implicitHeight: timing.y + timing.height + padY
    radius: 14
    color: "#9e070911"
    border.color: "#247e88aa"
    enabled: player.active && player.hasMedia && !(player.nativeView && player.exporting)

    component ControlButton: Button {
        id: button
        required property string hint
        width: controls.compact ? 24 : 26
        height: width
        padding: 0
        hoverEnabled: true
        focusPolicy: Qt.TabFocus
        onPressed: controls.forceActiveFocus()
        opacity: enabled ? 1 : 0.35
        Accessible.name: hint
        ToolTip.visible: hovered
        ToolTip.delay: 450
        ToolTip.text: hint
        background: Rectangle {
            radius: width / 2
            color: button.hovered ? "#e62a2c3e" : "#b8141622"
            border.color: button.visualFocus ? "#4fc3f7" : button.hovered ? "#b8787c90" : "#526e748c"
        }
        contentItem: Text {
            text: button.text
            color: "#f5ebedf4"
            font.family: "Segoe UI Symbol"
            font.pixelSize: 11
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
    }

    component Status: Rectangle {
        id: badge
        property bool meter: false
        height: controls.compact ? 26 : 28
        width: Math.max(content.width + (controls.compact ? 18 : 22),
                        meter ? (controls.compact ? 62 : 68) : (controls.compact ? 72 : 82))
        radius: height / 2
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: badge.meter ? "#3300b894" : "#386c5ce7" }
            GradientStop { position: 1; color: badge.meter ? "#1a4fc3f7" : "#1f4fc3f7" }
        }
        border.color: meter ? "#4755d7b8" : "#529184ff"
        RowLayout {
            id: content
            anchors.centerIn: parent
            spacing: badge.meter ? 5 : 4
            Text {
                Layout.alignment: Qt.AlignBaseline
                text: badge.meter ? "拍号" : "小节"
                font.pixelSize: 9
                font.bold: true
                color: "#e6e2e5f0"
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
                color: "#adbfc3d3"
                font: number.font
            }
        }
    }

    component Capsule: Rectangle {
        property bool dragging: false
        readonly property bool hot: hover.hovered || dragging
        HoverHandler { id: hover }
        radius: height / 2
        color: hot ? "#a30e0e18" : "#6b141622"
        border.color: hot ? "#805c6074" : "#38666a7e"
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
            height: track.expanded ? 6 : 2
            radius: 3
            color: "#526c7084"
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
            color: "#f5f5f7"
            border.color: "#11131a"
            scale: track.expanded ? 1.08 : 1
        }
    }

    Row {
        id: status
        x: controls.padX
        y: controls.padY
        spacing: controls.gap
        Row {
            anchors.verticalCenter: parent.verticalCenter
            spacing: 4
            ControlButton {
                objectName: "play"
                text: controls.player.playing ? "Ⅱ" : "▶"
                hint: controls.player.playing ? "暂停" : "播放"
                onClicked: controls.player.toggle()
            }
            ControlButton {
                objectName: "rewind"
                text: "↺"
                hint: "回到开头"
                enabled: controls.media.seekable
                onClicked: {
                    if (controls.player.playing) controls.player.toggle()
                    controls.player.jump(0)
                }
            }
        }
        Status {
            objectName: "measureBadge"
            HoverHandler { id: measureHover; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: controls.openNavigation() }
            ToolTip.visible: measureHover.hovered
            ToolTip.text: "跳转小节、变速、扫键与书签  Ctrl + G"
            ToolTip.delay: 300
        }
        Status { meter: true }
        ActionButton {
            objectName: "bookmark"
            anchors.verticalCenter: parent.verticalCenter
            width: height; height: controls.compact ? 26 : 28; flat: true
            glyph: "bookmark"; iconSize: 15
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
        height: controls.compact ? 20 : 24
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
            accent: "#4fc3f7"
            expanded: seekBox.hot
            enabled: controls.media.seekable
            Accessible.name: "播放进度"
            from: 0; to: Math.max(1, controls.media.duration)
            Binding on value {
                when: !seek.pressed
                value: controls.player.clockMs
                restoreMode: Binding.RestoreNone
            }
            onPressedChanged: if (!pressed && enabled) controls.player.jump(value)
            HoverHandler { id: seekHover }
            Rectangle {
                readonly property real progress: seek.pressed ? seek.position
                        : Math.min(1, Math.max(0, seekHover.point.position.x / Math.max(1, seek.width)))
                x: progress * seek.width - width / 2
                y: -height - 8
                visible: seekHover.hovered || seek.pressed
                width: tip.width + 16
                height: 21
                color: "#f510101c"
                radius: 6
                border.color: "#333333"
                Text {
                    id: tip
                    anchors.centerIn: parent
                    text: controls.player.stamp(parent.progress * seek.to)
                    color: "#f5f5f7"
                    font.family: "Consolas"
                    font.pixelSize: 11
                }
            }
        }
        Text {
            id: timeReadout
            anchors.right: parent.right
            anchors.rightMargin: controls.compact ? 7 : 9
            anchors.verticalCenter: parent.verticalCenter
            width: controls.compact ? 86 : 92
            text: controls.player.stamp(controls.player.position) + " / " + controls.player.stamp(controls.media.duration)
            horizontalAlignment: Text.AlignHCenter
            color: "#e6d6d9e3"
            font.family: "Consolas"
            font.pixelSize: controls.compact ? 9 : 10
            font.bold: true
        }
    }

    component Timing: Capsule {
        id: box
        property bool delay: false
        readonly property bool editing: spin.activeFocus
        readonly property int factor: delay ? 1 : 100
        readonly property string label: delay ? "微调延迟（毫秒）" : "播放倍速"
        height: controls.compact ? 30 : 34
        width: controls.narrow ? (controls.inner - timing.spacing) / 2 : delay ? 195 : 186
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
                font.pixelSize: 10
                color: "#ebd6d9e3"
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
                Layout.preferredWidth: (controls.narrow ? 50 : 58) - (box.delay ? 2 : 0)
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
                    font.pixelSize: 10
                    font.bold: true
                    color: "#f2d6d9e3"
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
                    color: "#ad080a12"
                    border.color: spin.activeFocus ? slider.accent : "#6b6e748c"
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
                font.pixelSize: 10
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
