import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "exportDialog"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 520; padding: 24
    modal: true; focus: true
    required property bool sameChart
    signal chooseFolder()
    readonly property var job: desk.job
    readonly property bool running: desk.exporting
    readonly property bool completed: job.status === "completed"
    readonly property bool failed: job.status === "failed"
    readonly property int elapsed: job.elapsed || 0
    contentItem: ColumnLayout {
        spacing: 18
        RowLayout {
            Ink {
                Layout.fillWidth: true
                text: panel.running ? "导出节奏解析视频" : panel.completed ? "视频已导出"
                      : panel.failed ? "视频导出失败" : "已取消导出"
                font.pixelSize: 19; font.bold: true
                color: panel.failed ? "#ff92a2" : "#edf2fa"
            }
            ActionButton { glyph: "close"; flat: true; hint: "关闭"; onClicked: panel.close() }
        }
        RowLayout {
            spacing: 14
            Artwork {
                visible: !!panel.job.cover
                source: panel.job.cover || ""
                Layout.preferredWidth: 58; Layout.preferredHeight: 58
            }
            ColumnLayout {
                spacing: 5
                Ink {
                    Layout.fillWidth: true
                    text: panel.job.title || panel.job.song || ""
                    font.pixelSize: 16; font.bold: true
                }
                Ink {
                    Layout.fillWidth: true
                    text: (panel.job.chartType || "") + "  " + (panel.job.difficultyName || "") + "   ·   1080p   ·   60 fps   ·   MP4"
                    color: panel.muted
                }
                Ink {
                    visible: !!panel.job.stripHeight
                    Layout.fillWidth: true
                    text: "原速播放   ·   轨道 " + (panel.job.stripHeight || 0) + " px   ·   高 BPM 自动限速"
                    color: panel.muted; font.pixelSize: 12
                }
            }
            Ink {
                visible: panel.running || panel.completed
                text: "用时 " + Math.floor(panel.elapsed / 60) + ":" + String(panel.elapsed % 60).padStart(2, "0")
                color: panel.muted
            }
        }
        ColumnLayout {
            visible: panel.running
            spacing: 10
            RowLayout {
                Ink {
                    Layout.fillWidth: true
                    text: panel.job.stopping ? "正在停止导出…" : panel.job.step || "正在准备录制"
                    maximumLineCount: 2; wrapMode: Text.Wrap
                }
                Ink {
                    text: Math.floor((panel.job.progress || 0) * 100) + "%"
                    font.bold: true; color: panel.accent
                }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: panel.line
                Rectangle {
                    width: parent.width * (panel.job.progress || 0)
                    height: parent.height; color: panel.accent; radius: 3
                }
            }
            Ink {
                Layout.fillWidth: true
                text: "导出到 " + panel.job.outputDir
                color: panel.muted; elide: Text.ElideMiddle
            }
        }
        ScrollView {
            visible: panel.completed || panel.failed
            Layout.fillWidth: true; Layout.preferredHeight: panel.failed ? 160 : 84
            clip: true
            TextArea {
                objectName: "exportDetails"
                text: panel.completed ? (panel.job.moviePath || "")
                      : panel.failed ? [panel.job.error].concat(panel.job.logs || []).filter(Boolean).join("\n") : ""
                color: panel.muted; readOnly: true; selectByMouse: true
                font.pixelSize: 13; wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                padding: 12
                onTextChanged: cursorPosition = 0
                background: Rectangle { color: panel.well; radius: 10 }
            }
        }
        RowLayout {
            spacing: 10
            ActionButton {
                visible: panel.running
                enabled: !panel.job.stopping
                text: "停止导出"; onClicked: desk.cancel()
            }
            ActionButton {
                visible: !panel.running && panel.sameChart
                enabled: !desk.loading
                text: panel.failed ? "重试" : "重新导出"
                highlighted: !panel.completed
                onClicked: panel.chooseFolder()
            }
            Item { Layout.fillWidth: true }
            ActionButton {
                visible: !panel.completed
                text: panel.running ? "在后台继续" : "关闭"
                highlighted: panel.running
                onClicked: panel.close()
            }
            ActionButton {
                visible: panel.completed
                glyph: "folder"; text: "打开目录"
                onClicked: { panel.close(); desk.openFolder("output") }
            }
            ActionButton {
                visible: panel.completed
                glyph: "play"; text: "播放视频"; highlighted: true
                onClicked: { panel.close(); desk.openMovie() }
            }
        }
    }
}
