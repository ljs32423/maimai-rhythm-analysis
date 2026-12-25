import QtQuick

// 快捷键挂在所属的焦点范围内，菜单关闭时交还给分析页。
Item {
    id: keys
    Shortcut {
        sequence: "Ctrl+Z"
        enabled: keys.enabled && desk.sweepInfo.canUndo
        autoRepeat: false
        onActivated: desk.changeSweeps("undo")
    }
    Shortcut {
        sequences: ["Ctrl+Y", "Ctrl+Shift+Z"]
        enabled: keys.enabled && desk.sweepInfo.canRedo
        autoRepeat: false
        onActivated: desk.changeSweeps("redo")
    }
}
