pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "movieSettingsDialog"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 560
    padding: 24
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 14
    property var displayInfo: desk.exportScreen()
    property string error: ""
    readonly property var sizes: [[0, 0], [1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]]
    readonly property var qualities: ["", "balanced", "high", "maximum"]
    readonly property bool customSize: resolution.currentIndex === sizes.length
    readonly property bool fixedStrip: stripMode.currentIndex === 1
    readonly property int outWidth: customSize ? Number(widthField.text)
                                      : resolution.currentIndex > 0 ? sizes[resolution.currentIndex][0] : 0
    readonly property int outHeight: customSize ? Number(heightField.text)
                                       : resolution.currentIndex > 0 ? sizes[resolution.currentIndex][1] : 0
    readonly property int stripPx: fixedStrip ? Number(stripField.text) : displayInfo.strip
    readonly property real ratio: outWidth && outHeight
            ? Math.min(outWidth / displayInfo.width, outHeight / displayInfo.height) : 1

    function load(data) {
        error = ""
        const i = sizes.findIndex(size => size[0] === data.width && size[1] === data.height)
        resolution.currentIndex = i < 0 ? sizes.length : i
        widthField.text = String(data.width || displayInfo.width)
        heightField.text = String(data.height || displayInfo.height)
        fpsField.text = String(data.fps)
        quality.currentIndex = qualities.indexOf(data.quality)
        stripMode.currentIndex = data.strip_height ? 1 : 0
        stripField.text = String(data.strip_height || displayInfo.strip)
        volume.value = data.key_volume
        volumeField.text = String(data.key_volume)
    }
    onAboutToShow: {
        displayInfo = desk.exportScreen()
        load(prefs.movieSettings)
    }
    function save() {
        if (customSize && (!outWidth || !outHeight)) {
            error = "请输入自定义宽度和高度"
            return
        }
        if (fixedStrip && !stripPx) {
            error = "请输入节奏条高度"
            return
        }
        if (!volumeField.text.length) {
            error = "请输入键音音量，设为 0 可关闭键音"
            return
        }
        error = desk.saveMovieSettings({
            width: outWidth, height: outHeight, fps: Number(fpsField.text),
            quality: qualities[quality.currentIndex], strip_height: fixedStrip ? stripPx : 0,
            key_volume: Number(volumeField.text)
        })
        if (!error) close()
    }

    component Caption: Ink {
        color: panel.muted
        font.pixelSize: 12
    }
    component Line: Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: panel.line
    }
    component Field: TextField {
        id: field
        property string suffix: "px"
        implicitHeight: 38
        implicitWidth: 100
        leftPadding: 12
        rightPadding: 37
        selectByMouse: true
        color: "#f1f4fa"
        font.pixelSize: 15
        inputMethodHints: Qt.ImhDigitsOnly
        validator: RegularExpressionValidator { regularExpression: /[0-9]{0,4}/ }
        onTextEdited: panel.error = ""
        onAccepted: panel.save()
        background: Rectangle {
            color: panel.well; radius: 10
            border.color: field.activeFocus ? panel.accent : panel.line
            Caption {
                anchors.right: parent.right; anchors.rightMargin: 11; anchors.verticalCenter: parent.verticalCenter
                text: field.suffix
            }
        }
    }
    component Choice: ComboBox {
        id: choice
        implicitHeight: 38
        leftPadding: 12
        font.pixelSize: 14
        onActivated: panel.error = ""
        background: Rectangle {
            color: panel.well; radius: 10
            border.color: choice.activeFocus || choice.hovered ? panel.accent : panel.line
        }
    }

    contentItem: ColumnLayout {
        spacing: 15
        RowLayout {
            spacing: 12
            Ink { text: "导出设置"; font.pixelSize: 21; font.bold: true }
            Item { Layout.fillWidth: true }
            Caption { text: "节奏解析视频    /    单首与批量"; color: panel.accent }
        }
        Line {}
        GridLayout {
            columns: 3
            rowSpacing: 8
            columnSpacing: 12
            Ink { text: "输出分辨率" }
            Ink { text: "帧率" }
            Ink { text: "画质" }
            Choice {
                id: resolution
                objectName: "movieResolution"
                Accessible.name: "输出分辨率"
                Layout.fillWidth: true
                Layout.preferredWidth: 224
                model: ["原生  " + panel.displayInfo.width + " × " + panel.displayInfo.height,
                        "720p    1280 × 720", "1080p    1920 × 1080", "1440p    2560 × 1440",
                        "4K    3840 × 2160", "自定义"]
            }
            Field {
                id: fpsField
                objectName: "movieFps"
                Accessible.name: "帧率"
                suffix: "fps"
                Layout.preferredWidth: 102
            }
            Choice {
                id: quality
                objectName: "movieQuality"
                Accessible.name: "画质"
                Layout.preferredWidth: 162
                model: ["跟随运行设置", "均衡", "高", "最高"]
            }
            Caption { text: "按原比例缩放，必要时补黑边" }
            Caption { text: "24–120 fps" }
            Caption { text: "画质越高，文件通常越大" }
        }
        RowLayout {
            visible: panel.customSize
            spacing: 10
            Field { id: widthField; objectName: "movieWidth"; Accessible.name: "输出宽度" }
            Caption { text: "×" }
            Field { id: heightField; objectName: "movieHeight"; Accessible.name: "输出高度" }
            Caption {
                Layout.fillWidth: true
                text: "宽 640–7680，高 360–4320，均为偶数"
                horizontalAlignment: Text.AlignRight
            }
        }
        Line {}
        ColumnLayout {
            spacing: 7
            RowLayout {
                spacing: 10
                Ink { text: "节奏条高度"; Layout.fillWidth: true; font.bold: true }
                Choice {
                    id: stripMode
                    objectName: "movieStripMode"
                    Accessible.name: "节奏条高度模式"
                    Layout.preferredWidth: 152
                    model: ["跟随播放比例", "固定高度"]
                }
                Field {
                    id: stripField
                    objectName: "movieStripHeight"
                    Accessible.name: "节奏条高度（逻辑像素）"
                    visible: panel.fixedStrip
                }
                Ink {
                    visible: !panel.fixedStrip
                    Layout.preferredWidth: 100
                    text: panel.displayInfo.strip + " px"
                    horizontalAlignment: Text.AlignHCenter
                    color: panel.accent; font.pixelSize: 15
                }
            }
            Caption {
                objectName: "movieStripEstimate"
                text: "全屏界面可用 " + panel.displayInfo.minimum + "–" + panel.displayInfo.maximum
                      + " px    ·    当前设置在成片中约为 "
                      + Math.round(panel.stripPx * panel.displayInfo.scale * panel.ratio) + " 像素"
            }
        }
        Line {}
        ColumnLayout {
            spacing: 6
            RowLayout {
                spacing: 18
                Ink { text: "键音音量"; font.bold: true }
                Rail {
                    id: volume
                    objectName: "movieKeySlider"
                    Accessible.name: "键音音量"
                    Layout.fillWidth: true
                    from: 0; to: 200; stepSize: 1; snapMode: Slider.SnapAlways
                    onMoved: { volumeField.text = String(Math.round(value)); panel.error = "" }
                }
                Field {
                    id: volumeField
                    objectName: "movieKeyVolume"
                    suffix: "%"
                    Accessible.name: "键音音量百分比"
                    onTextEdited: { volume.value = Number(text); panel.error = "" }
                }
            }
            Caption { text: "0% 仅保留原曲，100% 使用原始键音音量，最高 200%。" }
        }
        Line {}
        Ink {
            Layout.fillWidth: true
            color: panel.error ? "#ff979d" : panel.muted
            text: panel.error || (panel.ratio > 1
                  ? "输出尺寸超过显示器分辨率，放大画面不会增加细节。"
                  : Number(fpsField.text) > 60 ? "高帧率会增加录制负载，谱面画面的流畅度取决于预览帧率。"
                  : "仅录制 F11 播放窗口。保存后对本曲库下次导出生效。")
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }
        RowLayout {
            spacing: 10
            ActionButton {
                objectName: "movieReset"
                text: "恢复默认"; flat: true; glyph: "refresh"
                onClicked: panel.load({width: 0, height: 0, fps: 60, quality: "", strip_height: 0, key_volume: 100})
            }
            Item { Layout.fillWidth: true }
            ActionButton { text: "取消"; onClicked: panel.close() }
            ActionButton {
                objectName: "movieSave"
                text: "保存设置"; highlighted: true; glyph: "check"
                onClicked: panel.save()
            }
        }
    }
}
