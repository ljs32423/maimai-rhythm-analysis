import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
    id: panel
    parent: Overlay.overlay
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape
    width: Math.round(560 + 330 * Math.max(0, prefs.fontFactor - 1))
    padding: 24
    font.family: "Microsoft YaHei UI"
    font.pixelSize: 14 * prefs.fontFactor

    required property bool glassSupported
    property bool showDisplay: true
    component Caption: Text {
        font.family: "Microsoft YaHei UI"
        font.pixelSize: 13 * prefs.fontFactor
        color: panel.muted
        textFormat: Text.PlainText
    }

    component ScaleRow: RowLayout {
        id: setting
        required property string label
        required property string description
        required property var levels
        required property int percent
        readonly property int step: levels.indexOf(percent)
        signal change(int value)
        Layout.fillWidth: true
        spacing: 10
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 4
            Ink { text: setting.label; font.bold: true; font.pixelSize: 14 * prefs.fontFactor }
            Caption { text: setting.description; Layout.fillWidth: true; wrapMode: Text.Wrap }
        }
        Rectangle {
            implicitWidth: adjust.width + 8; implicitHeight: 42
            radius: height / 2; color: panel.well; border.color: panel.line
            Row {
                id: adjust
                anchors.centerIn: parent
                ActionButton {
                    objectName: setting.objectName + "Down"
                    glyph: "minus"; flat: true
                    enabled: setting.step > 0
                    hint: "减小" + setting.label
                    onClicked: setting.change(setting.levels[setting.step - 1])
                }
                ActionButton {
                    objectName: setting.objectName + "Reset"
                    text: setting.percent + "%"
                    Accessible.name: setting.label + " " + text + "，点击恢复默认"
                    width: Math.round(80 * Math.max(1, prefs.fontFactor))
                    font.bold: true; font.pixelSize: 15 * prefs.fontFactor
                    ink: setting.percent === 100 ? "#f1f4fa" : panel.accent
                    flat: true; hint: "将" + setting.label + "恢复到 100%"
                    onClicked: setting.change(100)
                }
                ActionButton {
                    objectName: setting.objectName + "Up"
                    glyph: "plus"; flat: true
                    enabled: setting.step < setting.levels.length - 1
                    hint: "增大" + setting.label
                    onClicked: setting.change(setting.levels[setting.step + 1])
                }
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            Caption { text: "运行设置"; color: "#f1f4fa"; font.pixelSize: 21 * prefs.fontFactor; font.bold: true }
            Item { Layout.fillWidth: true }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.line }
        ScaleRow {
            objectName: "uiScale"
            visible: panel.showDisplay
            label: "界面缩放"
            description: "Ctrl + 滚轮或加减号缩放，Ctrl + 0 还原"
            levels: prefs.uiScales; percent: prefs.uiScale
            onChange: value => prefs.uiScale = value
        }
        ScaleRow {
            objectName: "fontScale"
            visible: panel.showDisplay
            label: "字体大小"
            description: "单独调整文字，点击百分比还原"
            levels: prefs.fontScales; percent: prefs.fontScale
            onChange: value => prefs.fontScale = value
        }
        RowLayout {
            visible: panel.showDisplay
            Layout.fillWidth: true
            spacing: 7
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                Ink { text: "界面外观"; font.bold: true; font.pixelSize: 14 * prefs.fontFactor }
                Caption { text: panel.glassSupported ? "当前曲库自动保存以上设置" : "当前图形后端仅支持轻量模式" }
            }
            Item { Layout.fillWidth: true }
            ActionButton {
                objectName: "glassMode"
                text: "液态玻璃"
                enabled: panel.glassSupported
                checked: prefs.glass && enabled
                onClicked: prefs.glass = true
            }
            ActionButton {
                objectName: "liteMode"
                text: "轻量模式"
                checked: !prefs.glass || !panel.glassSupported
                onClicked: prefs.glass = false
            }
        }
        RowLayout {
            visible: panel.showDisplay
            Layout.fillWidth: true
            ActionButton {
                objectName: "resetDisplay"
                text: "还原缩放和字号"; flat: true
                enabled: prefs.uiScale !== 100 || prefs.fontScale !== 100
                onClicked: { prefs.uiScale = 100; prefs.fontScale = 100 }
            }
            Item { Layout.fillWidth: true }
            ActionButton { text: "完成"; highlighted: true; onClicked: panel.close() }
        }
    }
}
