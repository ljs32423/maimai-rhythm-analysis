import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "HelpContent.js" as Guide

GlassPopup {
    id: panel
    objectName: "helpDialog"
    required property bool fromPlayer
    property int topic: 0
    readonly property bool searching: search.text.trim().length > 0
    readonly property real typeScale: prefs.fontFactor
    parent: Overlay.overlay
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside
    width: 936
    height: Math.max(590, Math.min(710, (hostWindow ? hostWindow.height : 760) / prefs.uiFactor - 68))
    padding: 24
    font.family: "Microsoft YaHei UI"

    onAboutToShow: {
        topic = 0
        search.clear()
    }
    onOpened: search.forceActiveFocus()

    Shortcut { sequence: "F1"; enabled: panel.opened; autoRepeat: false; onActivated: panel.close() }
    Shortcut {
        sequence: "Ctrl+F"; enabled: panel.opened
        onActivated: { search.forceActiveFocus(); search.selectAll() }
    }
    Shortcut { sequence: "PgUp"; enabled: panel.opened; onActivated: results.page(-1) }
    Shortcut { sequence: "PgDown"; enabled: panel.opened; onActivated: results.page(1) }

    component TopicButton: Button {
        id: choice
        required property int number
        required property string glyph
        objectName: "helpTopic" + number
        Layout.fillWidth: true
        implicitHeight: 42 + Math.max(0, panel.typeScale - 1) * 10
        checked: panel.topic === number && !panel.searching
        focusPolicy: Qt.TabFocus
        hoverEnabled: true
        leftPadding: 13
        rightPadding: 9
        onClicked: {
            panel.topic = number
            search.clear()
            results.positionViewAtBeginning()
        }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        background: Rectangle {
            radius: 12
            color: choice.checked ? "#2286e8ff" : choice.hovered ? "#14ffffff" : "transparent"
            border.color: choice.visualFocus ? "#e5faff" : choice.checked ? "#4786e8ff" : "transparent"
        }
        contentItem: RowLayout {
            spacing: 10
            Glyph {
                symbol: choice.glyph; tint: choice.checked ? panel.accent : panel.muted
                width: 18; height: 18
            }
            Ink {
                text: choice.text
                Layout.fillWidth: true
                font.pixelSize: 14 * panel.typeScale
                font.bold: choice.checked
                color: choice.checked ? panel.accent : "#e4e9f2"
            }
        }
    }

    contentItem: ColumnLayout {
        Accessible.role: Accessible.Dialog
        Accessible.name: "使用帮助"
        spacing: 17
        RowLayout {
            spacing: 12
            Glyph { symbol: "help"; tint: panel.accent; width: 26; height: 26 }
            Ink { text: "使用帮助"; font.bold: true; font.pixelSize: 22 * panel.typeScale }
            Item { Layout.fillWidth: true }
            TextField {
                id: search
                objectName: "helpSearch"
                Layout.preferredWidth: Math.round(348 * Math.max(1, panel.typeScale))
                Layout.preferredHeight: 40 + Math.max(0, panel.typeScale - 1) * 10
                placeholderText: "搜索按键或功能，如 F5、书签"
                Accessible.name: "搜索帮助"
                font.pixelSize: 14 * panel.typeScale
                leftPadding: 40
                rightPadding: 40
                selectByMouse: true
                color: "#ffffff"
                placeholderTextColor: "#abb5c5"
                Keys.onEscapePressed: panel.close()
                background: Rectangle {
                    color: panel.well
                    radius: 13
                    border.color: search.activeFocus ? panel.accent : panel.line
                }
                Glyph {
                    anchors.left: parent.left; anchors.leftMargin: 13
                    anchors.verticalCenter: parent.verticalCenter
                    symbol: "search"; tint: search.activeFocus ? panel.accent : panel.muted
                }
                ActionButton {
                    objectName: "clearHelpSearch"
                    anchors.right: parent.right; anchors.rightMargin: 4
                    anchors.verticalCenter: parent.verticalCenter
                    flat: true; visible: search.text.length > 0
                    glyph: "close"; hint: "清空搜索"; implicitHeight: 30; iconSize: 14
                    onClicked: { search.clear(); search.forceActiveFocus() }
                }
            }
            ActionButton {
                objectName: "closeHelp"
                glyph: "close"; flat: true; hint: "关闭帮助  Esc"
                onClicked: panel.close()
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.line }
        RowLayout {
            spacing: 20
            Layout.fillWidth: true
            Layout.fillHeight: true
            ColumnLayout {
                Layout.fillWidth: false
                Layout.fillHeight: true
                Layout.preferredWidth: 164 + Math.max(0, panel.typeScale - 1) * 108
                spacing: 4
                TopicButton { text: "全部快捷键"; glyph: "keyboard"; number: 0 }
                Ink {
                    text: "使用指南"
                    Layout.topMargin: 14; Layout.leftMargin: 13; Layout.bottomMargin: 4
                    color: "#aab6c9"; font.pixelSize: 12 * panel.typeScale
                    font.bold: true; font.letterSpacing: 1
                }
                Repeater {
                    model: Guide.guides
                    TopicButton {
                        required property int index
                        required property var modelData
                        number: index + 1
                        text: modelData.title
                        glyph: modelData.glyph
                    }
                }
                Item { Layout.fillHeight: true }
                Ink {
                    Layout.leftMargin: 13; Layout.bottomMargin: 3
                    color: "#aab6c9"; font.pixelSize: 12 * panel.typeScale
                    text: "Ctrl + F  搜索帮助"
                }
            }
            Rectangle { Layout.fillHeight: true; implicitWidth: 1; color: panel.line }
            ListView {
                id: results
                objectName: "helpResults"
                Layout.fillWidth: true
                Layout.preferredWidth: 620
                Layout.fillHeight: true
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                keyNavigationEnabled: false
                model: panel.visible ? Guide.rows(panel.topic, search.text, panel.fromPlayer) : []
                onModelChanged: positionViewAtBeginning()
                ScrollBar.vertical: ScrollBar {
                    width: 10
                    policy: results.contentHeight > results.height ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
                }
                function page(direction) {
                    const end = originY + Math.max(0, contentHeight - height)
                    contentY = Math.min(end, Math.max(originY, contentY + direction * (height - 48)))
                }
                delegate: Column {
                    id: entry
                    required property int index
                    required property var modelData
                    readonly property bool shortcut: modelData.labels.length > 0
                    width: results.width - 20
                    Item {
                        width: parent.width
                        visible: !!entry.modelData.heading
                        height: heading.implicitHeight + (entry.index ? 31 : 10)
                        Ink {
                            id: heading
                            anchors.bottom: parent.bottom; anchors.bottomMargin: 8
                            text: entry.modelData.heading
                            font.pixelSize: 17 * panel.typeScale
                            color: panel.accent; font.bold: true
                        }
                    }
                    Rectangle { width: parent.width; height: 1; color: "#1cffffff" }
                    RowLayout {
                        width: parent.width
                        spacing: 14
                        Column {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.preferredWidth: 1
                            Layout.topMargin: entry.shortcut ? 10 : 14
                            Layout.bottomMargin: entry.shortcut ? 10 : 14
                            spacing: entry.shortcut ? 3 : 6
                            Ink {
                                width: parent.width
                                text: entry.modelData.title
                                wrapMode: Text.Wrap; elide: Text.ElideNone
                                font.pixelSize: (entry.shortcut ? 14 : 15) * panel.typeScale
                                font.weight: Font.DemiBold
                            }
                            Ink {
                                width: parent.width; visible: !!text
                                text: entry.modelData.detail
                                color: panel.muted
                                wrapMode: Text.Wrap; elide: Text.ElideNone
                                font.pixelSize: (entry.shortcut ? 13 : 14) * panel.typeScale
                                lineHeight: 1.22
                            }
                        }
                        Row {
                            spacing: 6; visible: entry.shortcut
                            Repeater {
                                model: entry.modelData.labels
                                Rectangle {
                                    required property string modelData
                                    width: Math.max(32, cap.implicitWidth + 18)
                                    height: Math.max(28, cap.implicitHeight + 9)
                                    radius: 7; color: "#182534"
                                    border.color: "#405569"
                                    Ink {
                                        id: cap; anchors.centerIn: parent
                                        color: "#def4ff"
                                        font.pixelSize: 13 * panel.typeScale
                                        font.weight: Font.DemiBold
                                        text: parent.modelData
                                    }
                                }
                            }
                        }
                    }
                }
                Column {
                    anchors.centerIn: parent
                    visible: !results.count
                    spacing: 12
                    Glyph { symbol: "search"; width: 30; height: 30; anchors.horizontalCenter: parent.horizontalCenter }
                    Ink {
                        text: "没有找到相关操作"
                        font.pixelSize: 16 * panel.typeScale; font.bold: true
                        anchors.horizontalCenter: parent.horizontalCenter
                    }
                    ActionButton {
                        text: "查看全部快捷键"; anchors.horizontalCenter: parent.horizontalCenter
                        onClicked: { panel.topic = 0; search.clear(); search.forceActiveFocus() }
                    }
                }
            }
        }
    }
}
