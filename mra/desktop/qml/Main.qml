import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Controls

ApplicationWindow {
    id: win
    width: Math.max(minimumWidth, Math.min(1420, Screen.desktopAvailableWidth * .91))
    height: Math.max(minimumHeight, Math.min(930, Screen.desktopAvailableHeight * .90))
    minimumWidth: 1040
    minimumHeight: 660
    title: !showingLibrary && song.title ? song.title + " — 节奏解析" : "Maimai Rhythm Analysis"
    color: "#000000"
    font.family: "Microsoft YaHei"
    font.pixelSize: 13
    property bool showingLibrary: true
    property bool forceExit: false
    property bool wasMax: false
    readonly property var song: desk.song
    readonly property bool blocked: editorDialog.visible || settingsDialog.visible || exports.visible || confirmQuit.visible
    readonly property bool hotkeys: !showingLibrary && !blocked && !stage.menuOpen && !stage.editing

    function openSong(key) {
        if (key !== desk.selected || !song.key) desk.select(key, 0)
        showingLibrary = false
        stage.forceActiveFocus()
    }
    function home(search) {
        if (stage.playing) stage.toggle()
        if (stage.immersive) fullscreen()
        showingLibrary = true
        if (search) catalog.focusSearch()
        else catalog.forceActiveFocus()
    }
    function skip(step) {
        const count = library.rowCount()
        if (!count || desk.loading) return
        const row = (library.indexOf(desk.selected) + step + count) % count
        openSong(library.keyAt(row))
    }
    function fullscreen() {
        if (!stage.immersive) {
            wasMax = win.visibility === Window.Maximized
            showFullScreen()
        } else if (wasMax) showMaximized()
        else showNormal()
    }
    function tell(text) {
        toastLabel.text = text
        toastTimer.restart()
    }
    onClosing: (close) => {
        if (editorDialog.visible && editorDialog.dirty) {
            close.accepted = false
            editorDialog.leave(-1)
        } else if (exports.running && !forceExit) {
            close.accepted = false
            confirmQuit.open()
        }
    }
    Shortcut { sequence: "Space"; enabled: win.hotkeys; onActivated: stage.toggle() }
    Shortcut { sequence: "Left"; enabled: win.hotkeys; onActivated: stage.jump(stage.clockMs - 1000) }
    Shortcut { sequence: "Right"; enabled: win.hotkeys; onActivated: stage.jump(stage.clockMs + 1000) }
    Shortcut { sequence: ","; enabled: win.hotkeys && !stage.playing; onActivated: stage.jump(stage.clockMs - 1000/60) }
    Shortcut { sequence: "."; enabled: win.hotkeys && !stage.playing; onActivated: stage.jump(stage.clockMs + 1000/60) }
    Shortcut { sequence: "Ctrl+F"; enabled: !win.blocked && !stage.menuOpen; onActivated: win.home(true) }
    Shortcut { sequence: "F11"; enabled: win.hotkeys; onActivated: win.fullscreen() }
    Shortcut { sequence: "Escape"; enabled: win.hotkeys; onActivated: stage.immersive ? win.fullscreen() : win.home(false) }
    Connections {
        target: desk
        function onNotice(text) { win.tell(text) }
    }

    LibraryPage {
        id: catalog
        objectName: "catalog"
        anchors.fill: parent
        visible: win.showingLibrary
        canReturn: !!win.song.key
        onChoose: key => win.openSong(key)
        onBrowse: win.openSong(win.song.key)
        onSettings: settingsDialog.open()
    }
    Player {
        id: stage
        objectName: "player"
        anchors.fill: parent
        visible: !win.showingLibrary
        immersive: win.visibility === Window.FullScreen
        obscured: win.blocked
        onExpand: win.fullscreen()
        onHome: win.home(false)
        onSkip: step => win.skip(step)
        onEdit: tab => editorDialog.show(win.song.key,win.song.difficulty,win.song.title,tab)
        onShowExport: exports.open()
        onMessage: text => win.tell(text)
    }
    Rectangle {
        visible: !win.showingLibrary && (!win.song.key || desk.loading)
        anchors.fill: parent
        color: "#000000"
        MouseArea { anchors.fill: parent }
        Column {
            anchors.centerIn: parent
            width: Math.min(parent.width - 80, 560)
            spacing: 18
            Ink {
                width: parent.width
                text: desk.loading ? "正在解析谱面…" : desk.errorText || "无法加载歌曲"
                font.pixelSize: 15
                wrapMode: Text.Wrap; elide: Text.ElideNone
                horizontalAlignment: Text.AlignHCenter
            }
            ActionButton {
                text: "返回歌曲库"
                anchors.horizontalCenter: parent.horizontalCenter
                onClicked: win.home(false)
            }
        }
    }
    EditorDialog { id: editorDialog; objectName: "editorDialog"; onSaved: desk.reload() }
    SettingsDialog { id: settingsDialog; objectName: "settingsDialog" }
    ExportDialog { id: exports; sameChart: stage.sameChart }
    Popup {
        id: confirmQuit
        anchors.centerIn: parent; padding: 22; modal: true; focus: true
        background: Rectangle { color: "#19202c"; radius: 12; border.color: "#364052" }
        contentItem: ColumnLayout {
            spacing: 20
            Ink { text: "导出还在进行中。要停止任务并退出吗？"; font.pixelSize: 15 }
            RowLayout {
                ActionButton { text: "停止并退出"; onClicked: { win.forceExit = true; win.close() } }
                ActionButton { text: "继续导出"; highlighted: true; onClicked: confirmQuit.close() }
            }
        }
    }
    Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter; y: parent.height - 82
        visible: toastTimer.running
        color: "#253e41"; border.color: "#3e716c"; radius: 9
        width: Math.min(parent.width - 60, toastLabel.implicitWidth + 36); height: 44
        Ink { id: toastLabel; anchors.centerIn: parent; width: parent.width - 36; color: "#bcf9ea" }
        Timer { id: toastTimer; interval: 3600 }
    }
}
