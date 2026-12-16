import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    objectName: "batchDialog"
    parent: Overlay.overlay
    anchors.centerIn: parent
    width: 700
    height: Math.min(parent.height - 56, 660)
    padding: 24
    modal: true; focus: true
    signal chooseFolder()
    signal showMovieSettings()
    property bool skipExisting: true
    readonly property bool selecting: batchExport.mode === "selecting"
    readonly property bool running: batchExport.running
    readonly property var stats: batchExport.state
    readonly property color error: "#ff92a2"
    readonly property var labels: ({waiting: "待导出", running: "导出中", completed: "已完成",
                                    skipped: "已跳过", cancelled: "已取消", failed: "失败"})
    function duration(value) {
        const s = Math.max(0, value || 0)
        const h = Math.floor(s / 3600)
        return (h ? h + " 小时 " : "") + Math.floor(s / 60) % 60 + " 分 " + s % 60 + " 秒"
    }
    function follow() {
        if (visible && running && stats.current >= 0) queue.positionViewAtIndex(stats.current, ListView.Contain)
    }
    property int failure: -1
    function locateFailure() {
        failure = batchExport.nextFailure(failure)
        if (failure >= 0) queue.positionViewAtIndex(failure, ListView.Center)
    }
    onOpened: {
        failure = -1
        queue.positionViewAtBeginning()
        if (!running && stats.failed) locateFailure()
        else follow()
    }
    onRunningChanged: {
        failure = -1
        if (visible && !running && stats.failed) locateFailure()
    }
    readonly property int current: stats.current ?? -1
    onCurrentChanged: follow()
    contentItem: ColumnLayout {
        spacing: 14
        RowLayout {
            spacing: 15
            Ink {
                text: panel.selecting ? "确认导出队列" : panel.running ? "批量导出中" : "批量导出结果"
                font.pixelSize: 20; font.bold: true
            }
            Ink {
                Layout.fillWidth: true; color: panel.muted
                text: batchExport.songCount + " 首歌曲   ·   " + batchExport.count + " 张谱面"
            }
            ActionButton { flat: true; glyph: "close"; hint: "关闭"; onClicked: panel.close() }
        }
        RowLayout {
            visible: panel.selecting
            Ink { Layout.fillWidth: true; color: panel.muted; text: "遇到已有的同名视频" }
            ActionButton {
                checked: panel.skipExisting; text: "跳过已有视频"
                onClicked: panel.skipExisting = true
            }
            ActionButton {
                objectName: "keepBothBatch"
                checked: !panel.skipExisting; text: "保留两份"
                onClicked: panel.skipExisting = false
            }
        }
        ColumnLayout {
            visible: !panel.selecting; spacing: 9
            Ink {
                visible: !!panel.stats.coverWarnings
                Layout.fillWidth: true; color: "#ffcd87"
                text: (panel.stats.coverWarnings || 0) + " 项视频已保存，但封面未完整导出。请查看下方列表。"
            }
            RowLayout {
                Ink {
                    Layout.fillWidth: true
                    text: "成功 " + (panel.stats.completed || 0) + "    跳过 " + (panel.stats.skipped || 0)
                          + "    失败 " + (panel.stats.failed || 0) + "    取消 " + (panel.stats.cancelled || 0)
                }
                ActionButton {
                    visible: !panel.running && !!panel.stats.failed
                    text: panel.stats.failed === 1 ? "定位失败项" : "下个失败项"
                    implicitHeight: 26; font.pixelSize: 12
                    onClicked: panel.locateFailure()
                }
                Ink {
                    color: panel.muted
                    text: panel.running && !panel.stats.stopping
                        ? panel.stats.eta >= 0 ? "预计剩余 " + panel.duration(panel.stats.eta) : "正在估算剩余时间"
                        : "用时 " + panel.duration(panel.stats.elapsed)
                }
            }
            Rectangle {
                visible: panel.running
                Layout.fillWidth: true; implicitHeight: 6; radius: 3; color: panel.line
                Rectangle {
                    width: parent.width * (panel.stats.progress || 0)
                    height: parent.height; color: panel.accent; radius: 3
                }
            }
            RowLayout {
                visible: panel.running
                Ink {
                    Layout.fillWidth: true; color: panel.muted
                    text: panel.stats.stopping ? "正在停止导出…" : panel.stats.step || ""
                }
                Ink {
                    text: (panel.stats.done || 0) + " / " + batchExport.count + "    "
                        + Math.floor(100 * (panel.stats.progress || 0)) + "%"
                    color: panel.accent; font.bold: true
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true; Layout.fillHeight: true
            color: panel.well; radius: 10
            ListView {
                id: queue
                objectName: "queueList"
                anchors.fill: parent; anchors.margins: 5
                clip: true; reuseItems: true
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { width: 8 }
                model: batchExport
                delegate: Rectangle {
                    id: task
                    required property int index
                    required property string trackName
                    required property string chartLabel
                    required property string taskStatus
                    required property string detail
                    required property bool coverWarning
                    width: queue.width - 8; height: 62
                    radius: 10
                    color: taskStatus === "running" ? "#163033"
                        : index === panel.failure ? "#3b212a" : index % 2 ? "#0affffff" : "transparent"
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
                        spacing: 10
                        Ink {
                            Layout.preferredWidth: 36
                            text: task.index + 1; color: panel.muted; font.pixelSize: 12
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 3
                            Ink { Layout.fillWidth: true; text: task.trackName; font.bold: true; font.pixelSize: 14 }
                            Ink {
                                Layout.fillWidth: true; font.pixelSize: 12
                                text: task.chartLabel + (task.detail ? "    ·    " + task.detail.replace(/\s+/g, " ") : "")
                                color: task.taskStatus === "failed" ? panel.error : panel.muted
                            }
                        }
                        Ink {
                            visible: !panel.selecting
                            text: task.coverWarning ? "封面异常"
                                : task.taskStatus === "running" ? "录制中  " + Math.floor(100 * (panel.stats.currentProgress || 0)) + "%"
                                : panel.labels[task.taskStatus] || ""
                            color: task.coverWarning ? "#ffcd87" : task.taskStatus === "failed" ? panel.error
                                : ["running", "completed"].includes(task.taskStatus) ? panel.accent : panel.muted
                        }
                        ActionButton {
                            visible: panel.selecting; flat: true
                            glyph: "close"; hint: "移除这张谱面"
                            onClicked: batchExport.remove(task.index)
                        }
                    }
                    HoverHandler { id: hover }
                    ToolTip.visible: hover.hovered && !!task.detail
                    ToolTip.delay: 400
                    ToolTip.text: task.detail
                }
            }
        }
        Ink {
            Layout.fillWidth: true; color: panel.muted; elide: Text.ElideMiddle
            readonly property var options: prefs.movieSettings
            text: panel.selecting ? (options.width ? options.width + " × " + options.height : "屏幕原分辨率")
                    + "   ·   " + options.fps + " fps   ·   节奏条 "
                    + (options.strip_height ? options.strip_height + " px" : "跟随播放")
                    + "   ·   键音 " + options.key_volume + "%   ·   两张封面"
                : "导出到 " + (panel.stats.outputDir || "")
        }
        RowLayout {
            spacing: 10
            ActionButton {
                objectName: "batchMovieSettings"
                visible: panel.selecting
                glyph: "settings"; text: "导出设置"
                onClicked: panel.showMovieSettings()
            }
            ActionButton {
                visible: panel.running
                text: "停止队列"; enabled: !panel.stats.stopping
                onClicked: batchExport.cancel()
            }
            ActionButton {
                visible: !panel.running && !panel.selecting
                text: "重新选曲"
                onClicked: { panel.close(); batchExport.selectMode(true) }
            }
            Item { Layout.fillWidth: true }
            ActionButton {
                visible: !panel.running && !!panel.stats.cancelled
                text: "继续未完成项"
                onClicked: batchExport.retry("cancelled")
            }
            ActionButton {
                objectName: "retryFailed"
                visible: !panel.running && !!panel.stats.failed
                text: "重试失败项"; onClicked: batchExport.retry("failed")
            }
            ActionButton {
                visible: panel.running || panel.selecting
                text: panel.running ? "后台导出" : "继续选曲"
                onClicked: panel.close()
            }
            ActionButton {
                objectName: "chooseBatchFolder"
                visible: panel.selecting
                text: "选择目录并导出"; glyph: "folder"; highlighted: true
                enabled: !!batchExport.count && !desk.exporting && !desk.savingSweep
                onClicked: panel.chooseFolder()
            }
            ActionButton {
                visible: !panel.selecting
                text: "打开目录"; glyph: "folder"; highlighted: !panel.running
                onClicked: desk.openFolder("batch")
            }
        }
    }
}
