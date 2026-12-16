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
    font.pixelSize: 13
    property bool showingLibrary: true
    property bool forceExit: false
    property bool wasMax: false
    readonly property var song: desk.song
    readonly property alias glassAvailable: backdrop.available
    readonly property alias glassEnabled: backdrop.effects
    readonly property alias dialogTexture: backdrop.dialogTexture
    function disableGlass() { backdrop.failed = true }
    readonly property bool blocked: catalog.menuOpen || editorDialog.visible || settingsDialog.visible || exports.visible || covers.visible
                                    || movieSettings.visible || coverPicker.visible || queue.visible || importFolder.active || exportFolder.active
                                    || confirmOverwrite.visible || confirmQuit.visible
    readonly property bool hotkeys: !showingLibrary && !blocked && !stage.menuOpen && !stage.editing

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
    SweepShortcuts { enabled: win.hotkeys && stage.canEditSweep && !desk.savingSweep }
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
    Shortcut { sequence: "F11"; enabled: win.hotkeys; onActivated: win.fullscreen() }
    Shortcut { sequence: "Escape"; enabled: win.hotkeys; onActivated: stage.immersive ? win.fullscreen() : win.home(false) }
    Connections {
        target: desk
        function onNotice(text) { if (!desk.recording) win.tell(text) }
        function onImported() { catalog.showImported() }
        function onOverwriteRequested(folder, path) {
            confirmOverwrite.folder = folder
            confirmOverwrite.path = path
            confirmOverwrite.open()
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
        anchors.fill: parent
        visible: win.showingLibrary
        canReturn: !!win.song.key
        onChoose: (key, difficulty) => win.openChart(key, difficulty)
        onBrowse: { win.showingLibrary = false; stage.forceActiveFocus() }
        onSettings: settingsDialog.open()
        onImportRequested: importFolder.active = true
        onShowQueue: queue.open()
        onShowExport: exports.open()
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
        onEditMeter: editorDialog.show(win.song.key, win.song.difficulty, win.song.title)
        onChooseCover: index => coverPicker.show(index)
        onShowMovieSettings: movieSettings.open()
        onExportCovers: exportFolder.choose(false, true)
        onShowExport: chooseFolder => {
            if (batchExport.running) queue.open()
            else if (chooseFolder) exportFolder.choose(false)
            else exports.open()
        }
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
    SettingsDialog {
        id: settingsDialog; objectName: "settingsDialog"; glassSupported: win.glassAvailable
        onShowMovieSettings: movieSettings.open()
    }
    MovieSettingsDialog { id: movieSettings }
    CoverPicker {
        id: coverPicker
        player: stage
    }
    ExportDialog {
        id: exports
        sameChart: stage.sameChart
        canChooseCover: !win.showingLibrary && stage.canChooseCover
        onChooseCover: coverPicker.show(-1)
        onChooseFolder: exportFolder.choose(false)
    }
    ExportDialog {
        id: covers
        coversOnly: true
        sameChart: job.song === stage.song.key && job.difficulty === stage.song.difficulty
        canChooseCover: !win.showingLibrary && stage.canChooseCover
        onChooseCover: coverPicker.show(-1)
    }
    BatchDialog {
        id: queue
        onShowMovieSettings: movieSettings.open()
        onChooseFolder: exportFolder.choose(true)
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
    // 每次新建选择框，让 Qt 用上次的导出目录初始化，而非上次浏览后取消的目录。
    Loader {
        id: exportFolder
        active: false
        property bool batchMode: false
        property bool coversOnly: false
        function choose(batch, images = false) { batchMode = batch; coversOnly = images; active = true }
        onLoaded: item.open()
        sourceComponent: Dialogs.FolderDialog {
            objectName: "exportFolderDialog"
            title: exportFolder.batchMode ? "选择批量导出目录"
                 : exportFolder.coversOnly ? "选择封面保存目录（同名自动编号）" : "选择视频和封面的导出目录"
            currentFolder: desk.exportFolder()
            acceptLabel: "导出到此目录"
            rejectLabel: "取消"
            onRejected: exportFolder.active = false
            onAccepted: {
                if (exportFolder.batchMode) batchExport.start(selectedFolder, queue.skipExisting)
                else if (exportFolder.coversOnly) {
                    if (desk.exportCovers(selectedFolder)) covers.open()
                }
                else if (desk.export(selectedFolder, false)) exports.open()
                exportFolder.active = false
            }
        }
    }
    GlassPopup {
        id: confirmOverwrite
        objectName: "confirmOverwrite"
        property url folder
        property string path
        anchors.centerIn: parent; padding: 22; width: 480; modal: true; focus: true
        contentItem: ColumnLayout {
            spacing: 16
            Ink { text: "已有同名视频或封面，要覆盖吗？"; font.pixelSize: 16; font.bold: true }
            Ink {
                Layout.fillWidth: true
                text: confirmOverwrite.path; color: confirmOverwrite.muted
                wrapMode: Text.WrapAnywhere; elide: Text.ElideNone
            }
            Ink {
                Layout.fillWidth: true; color: confirmOverwrite.muted
                text: "覆盖会更新视频和两张投稿封面，保留两份会为它们统一编号。"
                wrapMode: Text.Wrap
            }
            RowLayout {
                Item { Layout.fillWidth: true }
                ActionButton { text: "取消"; onClicked: confirmOverwrite.close() }
                ActionButton {
                    text: "覆盖并导出"
                    onClicked: {
                        confirmOverwrite.close()
                        if (desk.export(confirmOverwrite.folder, true)) exports.open()
                    }
                }
                ActionButton {
                    text: "保留两份"; highlighted: true
                    onClicked: {
                        confirmOverwrite.close()
                        if (desk.export(confirmOverwrite.folder, false, true)) exports.open()
                    }
                }
            }
        }
    }
    GlassPopup {
        id: confirmQuit
        anchors.centerIn: parent; padding: 22; modal: true; focus: true
        contentItem: ColumnLayout {
            spacing: 20
            Ink { text: "导出还在进行中。要停止任务并退出吗？"; font.pixelSize: 15 }
            RowLayout {
                ActionButton { text: "停止并退出"; onClicked: { win.forceExit = true; win.close() } }
                ActionButton { text: "继续导出"; highlighted: true; onClicked: confirmQuit.close() }
            }
        }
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
