pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: coversOnly ? "coverExportDialog" : "exportDialog"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 520; padding: 24
    modal: true; focus: true
    required property bool sameChart
    required property bool canChooseCover
    property bool coversOnly: false
    signal chooseFolder()
    signal chooseCover()
    readonly property var job: coversOnly ? desk.coverJob : desk.job
    readonly property bool running: coversOnly ? job.status === "running" : desk.exporting
    readonly property bool completed: job.status === "completed"
    readonly property bool failed: job.status === "failed"
    readonly property var covers: job.coverUrls || ({})
    readonly property bool hasCovers: completed && !!(covers["16x9"] || covers["4x3"])
    readonly property int elapsed: job.elapsed || 0
    contentItem: ColumnLayout {
        spacing: 18
        RowLayout {
            Ink {
                Layout.fillWidth: true
                text: panel.coversOnly ? (panel.running ? "正在制作投稿封面…" : panel.failed ? "封面导出失败" : "投稿封面已导出")
                      : panel.running ? "导出视频和投稿封面"
                      : panel.hasCovers && !panel.job.coverWarning ? "视频和投稿封面已导出"
                      : panel.completed ? "视频已导出"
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
                    text: (panel.job.chartType || "") + "  " + (panel.job.difficultyName || "")
                          + (panel.coversOnly ? "   ·   JPG" : "   ·   " + (panel.job.videoSize || "F11 全屏")
                             + "   ·   " + (panel.job.fps || 60) + " fps")
                    color: panel.muted
                }
                Ink {
                    visible: !!panel.job.stripHeight
                    Layout.fillWidth: true
                    text: "F11 逐帧合成   ·   节奏条 " + (panel.job.stripHeight || 0)
                          + " px   ·   键音 " + (panel.job.keyVolume ?? 100) + "%"
                    color: panel.muted; font.pixelSize: 12
                }
            }
            Ink {
                visible: !panel.coversOnly && (panel.running || panel.completed)
                text: "用时 " + Math.floor(panel.elapsed / 60) + ":" + String(panel.elapsed % 60).padStart(2, "0")
                color: panel.muted
            }
        }
        BusyIndicator {
            Layout.alignment: Qt.AlignHCenter
            running: panel.coversOnly && panel.running
            visible: running
        }
        ColumnLayout {
            visible: !panel.coversOnly && panel.running
            spacing: 10
            RowLayout {
                Ink {
                    Layout.fillWidth: true
                    text: panel.job.stopping ? "正在停止导出…" : panel.job.step || "正在准备导出"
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
            Ink {
                Layout.fillWidth: true; color: panel.muted
                text: "自动生成 16:9 和 4:3 两张 JPG 封面，与视频保存在同一目录。"
            }
        }
        RowLayout {
            visible: panel.hasCovers
            Layout.alignment: Qt.AlignHCenter
            spacing: 12
            Repeater {
                model: ["16x9", "4x3"]
                delegate: Button {
                    id: preview
                    required property string modelData
                    objectName: "coverPreview" + modelData
                    visible: !!panel.covers[modelData]
                    implicitWidth: (modelData === "16x9" ? 248 : 186) + 8
                    implicitHeight: 178
                    padding: 4
                    hoverEnabled: true
                    text: modelData === "16x9" ? "16:9  ·  1920 × 1080" : "4:3  ·  1440 × 1080"
                    Accessible.name: "打开封面 " + text
                    ToolTip.text: "打开原图"
                    ToolTip.visible: hovered
                    ToolTip.delay: 400
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                    onClicked: desk.openCover(modelData, panel.coversOnly)
                    contentItem: Column {
                        spacing: 5
                        Image {
                            width: parent.width; height: 140
                            source: panel.covers[preview.modelData] || ""
                            fillMode: Image.PreserveAspectFit
                            sourceSize.width: 620
                            asynchronous: true; cache: false; mipmap: true
                        }
                        Ink {
                            width: parent.width; height: 22
                            horizontalAlignment: Text.AlignHCenter
                            text: preview.text
                            font.pixelSize: 12; color: preview.hovered ? panel.accent : panel.muted
                        }
                    }
                    background: Rectangle {
                        color: panel.well; radius: 8
                        border.color: preview.hovered || preview.visualFocus ? panel.accent : panel.line
                    }
                }
            }
        }
        Ink {
            visible: panel.completed && !!panel.job.coverWarning
            Layout.fillWidth: true; color: "#ffcd87"
            text: panel.job.coverWarning || ""
            wrapMode: Text.WrapAnywhere; maximumLineCount: 3
        }
        ScrollView {
            visible: panel.completed || panel.failed
            Layout.fillWidth: true; Layout.preferredHeight: panel.failed ? 160 : panel.coversOnly ? 112 : 84
            clip: true
            TextArea {
                objectName: "exportDetails"
                text: panel.completed ? (panel.coversOnly ? Object.values(panel.job.coverPaths).join("\n")
                                                          : panel.job.moviePath || "")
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
                visible: panel.running && !panel.coversOnly
                enabled: !panel.job.stopping
                text: "停止导出"; onClicked: desk.cancel()
            }
            ActionButton {
                visible: !panel.running && panel.sameChart && !panel.coversOnly
                enabled: !desk.loading
                text: panel.failed ? "重试" : "重新导出"
                highlighted: !panel.completed
                onClicked: panel.chooseFolder()
            }
            ActionButton {
                visible: panel.completed && panel.sameChart && panel.canChooseCover
                text: "封面选段"; glyph: "picture"
                hint: "调整节奏段，单独导出两张封面"
                onClicked: { panel.close(); panel.chooseCover() }
            }
            Item { Layout.fillWidth: true }
            ActionButton {
                visible: !panel.completed || panel.coversOnly
                text: panel.running ? "在后台继续" : "关闭"
                highlighted: panel.running
                onClicked: panel.close()
            }
            ActionButton {
                visible: panel.completed
                glyph: "folder"; text: "打开目录"
                highlighted: panel.coversOnly
                onClicked: { panel.close(); desk.openFolder(panel.coversOnly ? "covers" : "output") }
            }
            ActionButton {
                visible: panel.completed && !panel.coversOnly
                glyph: "play"; text: "播放视频"; highlighted: true
                onClicked: { panel.close(); desk.openMovie() }
            }
        }
    }
}
