import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs

ApplicationWindow {
    id: win
    width: Math.max(minimumWidth, Math.min(1420, Screen.desktopAvailableWidth * .91))
    height: Math.max(minimumHeight, Math.min(930, Screen.desktopAvailableHeight * .90))
    minimumWidth: 1040
    minimumHeight: 660
    title: !showingLibrary && song.title ? song.title + " — 节奏解析" : "Maimai Rhythm Analysis"
    color: "#000000"
    font.family: "Microsoft YaHei"
    font.pixelSize: 13 * prefs.fontFactor
    property bool showingLibrary: true
    property bool wasMax: false
    readonly property bool fullScreen: visibility === Window.FullScreen
    readonly property var song: desk.song
    readonly property alias glassAvailable: backdrop.available
    readonly property alias glassEnabled: backdrop.effects
    readonly property alias dialogTexture: backdrop.dialogTexture
    function disableGlass() { backdrop.failed = true }
    readonly property bool helpVisible: !!helpLoader.item && helpLoader.item.visible
    readonly property bool blocked: catalog.menuOpen || helpVisible || editorDialog.visible || settingsDialog.visible
                                    || importChoice.visible || importFiles.active || importFolder.active
    readonly property bool hotkeys: !showingLibrary && !blocked && !stage.menuOpen && !stage.editing
    readonly property bool canToggleFullScreen: showingLibrary ? !blocked : hotkeys

    function openSong(key) {
        openChart(key, 0)
    }
    function openChart(key, difficulty) {
        const preferred = difficulty || library.matchedDifficulty(key)
        if (key !== desk.selected || !song.key || (preferred && song.difficulty !== preferred))
            desk.select(key, preferred)
        showingLibrary = false
        stage.forceActiveFocus()
    }
    function home(search) {
        if (stage.playing) stage.toggle()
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
    function toggleFullScreen() {
        if (!fullScreen) {
            wasMax = win.visibility === Window.Maximized
            showFullScreen()
        } else if (wasMax) showMaximized()
        else showNormal()
    }
    function tell(text) {
        toastLabel.text = text
        toastTimer.restart()
    }
    function showHelp() {
        if (helpLoader.item) {
            helpLoader.item.fromPlayer = !showingLibrary
            helpLoader.item.open()
        } else {
            helpLoader.setSource("HelpDialog.qml", {fromPlayer: !showingLibrary})
        }
    }
    onClosing: (close) => {
        if (editorDialog.visible && editorDialog.dirty) {
            close.accepted = false
            editorDialog.leave(-1)
        }
    }
    Shortcut {
        sequence: "F1"; autoRepeat: false
        enabled: !win.blocked && !stage.menuOpen
        onActivated: win.showHelp()
    }
    Shortcut {
        sequence: "Ctrl+,"; enabled: !win.blocked && !stage.menuOpen
        onActivated: settingsDialog.open()
    }
    Shortcut { sequence: "Space"; enabled: win.hotkeys; onActivated: stage.toggle() }
    Shortcut { sequence: "Left"; enabled: win.hotkeys; onActivated: stage.jump(stage.clockMs - 1000) }
    Shortcut { sequence: "Right"; enabled: win.hotkeys; onActivated: stage.jump(stage.clockMs + 1000) }
    SweepShortcuts { enabled: win.hotkeys && stage.canEditSweep && !desk.savingSweep }
    Shortcut { sequence: "Ctrl+I"; enabled: win.hotkeys; autoRepeat: false; onActivated: prefs.focusMode = !prefs.focusMode }
    Shortcut { sequence: "Ctrl+G"; enabled: win.hotkeys; onActivated: stage.navigate() }
    Shortcut { sequence: "Ctrl+B"; enabled: win.hotkeys; autoRepeat: false; onActivated: stage.toggleBookmark() }
    Shortcut { sequence: "Shift+Left"; enabled: win.hotkeys; onActivated: stage.stepMeasure(-1) }
    Shortcut { sequence: "Shift+Right"; enabled: win.hotkeys; onActivated: stage.stepMeasure(1) }
    Shortcut { sequence: "Ctrl+Left"; enabled: win.hotkeys; onActivated: stage.jumpEvent("bpm", -1) }
    Shortcut { sequence: "Ctrl+Right"; enabled: win.hotkeys; onActivated: stage.jumpEvent("bpm", 1) }
    Shortcut { sequence: "Alt+Left"; enabled: win.hotkeys; onActivated: stage.jumpEvent("sweep", -1) }
    Shortcut { sequence: "Alt+Right"; enabled: win.hotkeys; onActivated: stage.jumpEvent("sweep", 1) }
    Shortcut { sequence: ","; enabled: win.hotkeys && !stage.playing; onActivated: stage.jump(stage.clockMs - 1000/60) }
    Shortcut { sequence: "."; enabled: win.hotkeys && !stage.playing; onActivated: stage.jump(stage.clockMs + 1000/60) }
    Shortcut { sequence: "Ctrl+F"; enabled: !win.blocked && !stage.menuOpen; onActivated: win.home(true) }
    Shortcut { sequence: "F5"; enabled: win.hotkeys && !desk.savingSweep && !desk.loading; onActivated: desk.reload() }
    Shortcut {
        sequence: "F11"; autoRepeat: false
        enabled: win.canToggleFullScreen
        onActivated: win.toggleFullScreen()
    }
    Shortcut {
        sequence: "Escape"; autoRepeat: false
        enabled: win.canToggleFullScreen && (win.fullScreen || !win.showingLibrary)
        onActivated: win.fullScreen ? win.toggleFullScreen() : win.home(false)
    }
    Connections {
        target: desk
        function onNotice(text) { win.tell(text) }
        function onImported() { catalog.showImported() }
    }

    Connections {
        target: prefs
        function onUiScaleChanged() {
            if (!win.blocked && !stage.menuOpen) zoomTimer.restart()
        }
    }

    GlassBackdrop {
        id: backdrop
        anchors.fill: parent
        panel: win.blocked || stage.menuOpen ? (win.showingLibrary ? catalog : stage.controlSurface) : null
    }
    LibraryPage {
        id: catalog
        objectName: "catalog"
        // 和网页缩放一样，把当前窗口换算成逻辑视口，再让卡片重新排版。
        transformOrigin: Item.TopLeft
        scale: prefs.uiFactor
        width: parent.width / scale
        height: parent.height / scale
        visible: win.showingLibrary
        canReturn: !!win.song.key
        onChoose: (key, difficulty) => win.openChart(key, difficulty)
        onBrowse: { win.showingLibrary = false; stage.forceActiveFocus() }
        onHelpRequested: win.showHelp()
        onSettings: settingsDialog.open()
        onImportRequested: importChoice.open()
    }
    Player {
        id: stage
        objectName: "player"
        anchors.fill: parent
        visible: !win.showingLibrary
        immersive: win.fullScreen
        obscured: win.blocked
        onExpand: win.toggleFullScreen()
        onHome: win.home(false)
        onHelpRequested: win.showHelp()
        onSkip: step => win.skip(step)
        onEditMeter: editorDialog.show(win.song.key, win.song.difficulty, win.song.title)
        onMessage: text => win.tell(text)
    }
    Rectangle {
        visible: !win.showingLibrary && (!win.song.key || desk.loading)
        anchors.fill: parent
        color: win.color
        MouseArea { anchors.fill: parent }
        Column {
            anchors.centerIn: parent
            width: Math.min(parent.width - 80, 560)
            spacing: 18
            Ink {
                width: parent.width
                text: desk.loading ? "正在解析谱面…" : desk.errorText || "无法加载歌曲"
                font.pixelSize: 15 * prefs.fontFactor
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
    Loader {
        id: helpLoader
        onLoaded: item.open()
        onStatusChanged: if (status === Loader.Error) {
            source = ""
            win.tell("无法打开帮助，请检查程序文件是否完整。")
        }
    }
    EditorDialog { id: editorDialog; objectName: "editorDialog"; onSaved: desk.reload() }
    SettingsDialog {
        id: settingsDialog; objectName: "settingsDialog"; glassSupported: win.glassAvailable
    }
    GlassPopup {
        id: importChoice
        modal: true; focus: true; padding: 22
        contentItem: ColumnLayout {
            spacing: 14
            Ink { text: "导入歌曲"; font.pixelSize: 18 * prefs.fontFactor; font.bold: true }
            Ink { text: "选择文件夹会同时导入各级子目录中的歌曲和曲包。"; color: importChoice.muted }
            RowLayout {
                spacing: 10
                ActionButton {
                    objectName: "chooseImportFolder"
                    text: "选择文件夹"; glyph: "folder"; highlighted: true
                    Layout.fillWidth: true
                    onClicked: { importChoice.close(); importFolder.active = true }
                }
                ActionButton {
                    objectName: "chooseImportFiles"
                    text: "选择 ZIP / ADX"; glyph: "plus"
                    Layout.fillWidth: true
                    onClicked: { importChoice.close(); importFiles.active = true }
                }
            }
        }
    }
    Loader {
        id: importFiles
        active: false
        onLoaded: item.open()
        sourceComponent: Dialogs.FileDialog {
            objectName: "importFilesDialog"
            title: "选择一个或多个曲包"
            fileMode: Dialogs.FileDialog.OpenFiles
            nameFilters: ["谱面曲包 (*.zip *.adx)"]
            acceptLabel: "导入歌曲"
            rejectLabel: "取消"
            onRejected: importFiles.active = false
            onAccepted: {
                desk.importSources(Array.from(selectedFiles))
                importFiles.active = false
            }
        }
    }
    Loader {
        id: importFolder
        active: false
        onLoaded: item.open()
        sourceComponent: Dialogs.FolderDialog {
            objectName: "importFolderDialog"
            title: "选择单曲或曲包文件夹"
            acceptLabel: "导入歌曲"
            rejectLabel: "取消"
            onRejected: importFolder.active = false
            onAccepted: {
                desk.importSongs(selectedFolder)
                importFolder.active = false
            }
        }
    }
    GlassPane {
        objectName: "zoomHint"
        visible: zoomTimer.running && !win.blocked && !stage.menuOpen
        anchors.horizontalCenter: win.showingLibrary ? parent.horizontalCenter : undefined
        anchors.right: win.showingLibrary ? undefined : parent.right
        anchors.rightMargin: 32
        anchors.bottom: parent.bottom
        anchors.bottomMargin: win.showingLibrary ? 16 : stage.stripModel.height + 3
        width: zoomLabel.implicitWidth + 32; height: win.showingLibrary ? 42 : 28
        radius: height / 2; density: .94
        Ink {
            id: zoomLabel
            anchors.centerIn: parent
            text: "界面缩放  " + prefs.uiScale + "%     Ctrl + 0  还原"
            color: "#bcf4ff"; font.weight: Font.DemiBold
        }
        Timer { id: zoomTimer; interval: 1300 }
    }
    GlassPane {
        objectName: "fullscreenHint"
        // 实时圆盘由 DWM 在 Qt 上方合成，分析页的提示放在右栏。
        x: Math.round(win.showingLibrary ? (win.width - width) / 2
                                        : stage.controlSurface.x + (stage.controlSurface.width - width) / 2)
        y: win.showingLibrary ? win.height - height - 24 : 12
        width: hintLabel.implicitWidth + 28; height: 42
        tint: "#142528"; density: .9
        visible: win.fullScreen && win.canToggleFullScreen && opacity > 0
        opacity: hintTimer.running ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 150 } }
        Ink {
            id: hintLabel
            anchors.centerIn: parent
            text: "按 Esc 退出全屏"; color: "#d3fcff"
            font.pixelSize: 14 * prefs.fontFactor; font.weight: Font.DemiBold
        }
        Timer { id: hintTimer; interval: 2850; running: win.fullScreen }
    }
    GlassPane {
        // 分析页避开圆盘的原生窗口和正在编辑的节奏条。
        x: win.showingLibrary ? (parent.width - width) / 2 : parent.width - width - 40
        y: parent.height - (win.showingLibrary ? 82 : stage.stripModel.height + 58)
        visible: toastTimer.running
        tint: "#142528"; density: .85
        width: Math.min(win.showingLibrary ? parent.width - 60 : 380, toastLabel.implicitWidth + 36); height: 44
        Ink { id: toastLabel; anchors.centerIn: parent; width: parent.width - 36; color: "#d3fcff" }
        Timer { id: toastTimer; interval: 3600 }
    }
}
