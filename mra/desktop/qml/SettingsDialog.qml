import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Popup {
    id: panel
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    width: 540
    padding: 24
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 14
    background: Rectangle { color: "#151a24"; border.color: "#303743"; radius: 16 }
    Overlay.modal: Rectangle { color: "#ab05080e" }
    palette.base: "#10151e"
    palette.button: "#202836"
    palette.window: "#202836"
    palette.buttonText: "#f1f4fa"
    palette.text: "#f1f4fa"
    palette.windowText: "#f1f4fa"
    palette.highlight: "#286054"
    palette.highlightedText: "#f1f4fa"

    property string revision
    property string error
    property string notice
    property bool probing: false
    property string probeResult
    readonly property var encoders: ["auto", "h264_nvenc", "h264_qsv", "h264_amf", "libx264"]
    readonly property var qualities: ["balanced", "high", "maximum"]

    onAboutToShow: {
        const data = editor.loadSettings()
        error = data.error || ""
        notice = ""
        revision = data.revision || ""
        encoder.currentIndex = encoders.indexOf(data.encoder)
        quality.currentIndex = qualities.indexOf(data.quality)
        widthField.text = String(data.width || "")
        heightField.text = String(data.height || "")
        fpsField.text = String(data.fps || "")
    }

    function save() {
        const data = editor.saveSettings(revision, {
            encoder: encoders[encoder.currentIndex], quality: qualities[quality.currentIndex],
            width: widthField.text, height: heightField.text, fps: fpsField.text
        })
        error = data.error || ""
        if (error) return
        revision = data.revision
        notice = "已保存，下次录制时生效。"
    }

    Connections {
        target: editor
        function onProbeFinished(result) {
            panel.probing = false
            panel.probeResult = result
        }
    }

    component Caption: Text {
        font.family: "Microsoft YaHei UI"
        font.pixelSize: 13
        color: "#949fb3"
        textFormat: Text.PlainText
    }

    component Field: TextField {
        Layout.fillWidth: true
        Layout.preferredWidth: 140
        implicitHeight: 38
        leftPadding: 12
        selectByMouse: true
        color: "#f1f4fa"
        font.pixelSize: 15
        validator: RegularExpressionValidator { regularExpression: /[0-9]{1,4}/ }
        onTextEdited: panel.notice = ""
        background: Rectangle {
            color: "#10151e"
            radius: 7
            border.color: parent.activeFocus ? "#65e6cc" : "#303743"
        }
    }

    component Choice: ComboBox {
        Layout.fillWidth: true
        implicitHeight: 38
        leftPadding: 12
        font.pixelSize: 14
        onActivated: panel.notice = ""
        background: Rectangle {
            color: "#10151e"
            radius: 7
            border.color: parent.activeFocus ? "#65e6cc" : "#303743"
        }
    }

    contentItem: ColumnLayout {
        spacing: 18
        Caption { text: "运行设置"; color: "#f1f4fa"; font.pixelSize: 21; font.bold: true }
        GridLayout {
            columns: 2
            rowSpacing: 8
            columnSpacing: 14
            Caption { text: "视频编码器" }
            Caption { text: "画质" }
            Choice {
                id: encoder
                Layout.preferredWidth: 310
                model: ["自动选择", "NVIDIA NVENC", "Intel Quick Sync", "AMD AMF", "CPU  libx264"]
            }
            Choice {
                id: quality
                Layout.preferredWidth: 158
                model: ["均衡", "高", "最高"]
            }
        }
        GridLayout {
            columns: 3
            rowSpacing: 8
            columnSpacing: 14
            Caption { text: "录制宽度  /  px" }
            Caption { text: "录制高度  /  px" }
            Caption { text: "录制帧率  /  fps" }
            Field { id: widthField; Accessible.name: "宽度" }
            Field { id: heightField; Accessible.name: "高度" }
            Field { id: fpsField; Accessible.name: "帧率" }
            Caption { text: "640 – 7680" }
            Caption { text: "360 – 4320" }
            Caption { text: "24 – 120" }
        }
        RowLayout {
            spacing: 12
            ActionButton {
                text: panel.probing ? "正在检测…" : "检测编码器"
                enabled: !panel.probing
                onClicked: { panel.probing = true; editor.probeEncoders() }
            }
            Caption {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                text: panel.probing ? "正在试编码，请稍候…" : panel.probeResult || "低于 1080p 或 60 fps 的录制设置会自动提升。成片固定为 1080p、60 fps。"
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: "#303743" }
        RowLayout {
            spacing: 10
            Caption {
                Layout.fillWidth: true
                color: panel.error ? "#ff979d" : "#65e6cc"
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                text: panel.error || panel.notice
            }
            ActionButton { text: "关闭"; onClicked: panel.close() }
            ActionButton {
                text: "保存设置"
                highlighted: true
                enabled: !!panel.revision
                onClicked: panel.save()
            }
        }
    }
}
