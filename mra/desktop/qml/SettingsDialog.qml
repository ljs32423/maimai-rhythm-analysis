import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

GlassPopup {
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

    required property bool glassSupported
    component Caption: Text {
        font.family: "Microsoft YaHei UI"
        font.pixelSize: 13
        color: panel.muted
        textFormat: Text.PlainText
    }

    contentItem: ColumnLayout {
        spacing: 16
        RowLayout {
            Caption { text: "运行设置"; color: "#f1f4fa"; font.pixelSize: 21; font.bold: true }
            Item { Layout.fillWidth: true }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 7
            ColumnLayout {
                spacing: 4
                Layout.fillWidth: true
                Ink { text: "界面外观"; font.bold: true; font.pixelSize: 14 }
                Caption { text: panel.glassSupported ? "立即生效，自动保存到当前曲库" : "当前图形后端仅支持轻量模式" }
            }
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
        ActionButton { text: "关闭"; Layout.alignment: Qt.AlignRight; onClicked: panel.close() }
    }
}
