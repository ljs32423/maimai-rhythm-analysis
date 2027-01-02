import QtQuick
import QtQuick.Shapes

Item {
    id: icon
    property string symbol
    property color tint: "#a8b3c5"
    implicitWidth: 18
    implicitHeight: 18
    readonly property var paths: ({
        focus: "M3 9V4H8 M16 4H21V9 M21 15V20H16 M8 20H3V15 M9 12H15",
        expand: "M3 9H9V3 M15 3V9H21 M21 15H15V21 M9 21V15H3",
        grid: "M3 3H10V10H3Z M14 3H21V10H14Z M3 14H10V21H3Z M14 14H21V21H14Z",
        search: "M17 10.5 A6.8 6.8 0 1 1 3.4 10.5 A6.8 6.8 0 1 1 17 10.5 M15.3 15.4 L21 21",
        help: "M22 12 A10 10 0 1 1 2 12 A10 10 0 1 1 22 12 M9 9 A3 3 0 1 1 13.6 11.5 Q12 12.4 12 14 M12 17 V17.3",
        keyboard: "M4 5 H20 Q22 5 22 7 V17 Q22 19 20 19 H4 Q2 19 2 17 V7 Q2 5 4 5 Z M6 9 H6.3 M10 9 H10.3 M14 9 H14.3 M18 9 H18.3 M6 12 H6.3 M10 12 H10.3 M14 12 H14.3 M18 12 H18.3 M8 15.2 H16",
        recent: "M3 11 A9 9 0 1 1 5 18.2 M3 5 V11 H8 M12 7 V12 L15.5 14",
        undo: "M9 4 L3 10 L9 16 M3 10 H14 Q21 10 21 18 V20",
        redo: "M15 4 L21 10 L15 16 M21 10 H10 Q3 10 3 18 V20",
        refresh: "M20 10 A8 8 0 0 0 5.2 7.5 M20 4 V10 H14 M4 14 A8 8 0 0 0 18.8 16.5 M4 20 V14 H10",
        chevronDown: "M5 8.5 L12 15.5 L19 8.5",
        check: "M4 12 L9.5 17.5 L20 6.5",
        wave: "M2 10 V14 M7 6 V18 M12 3 V21 M17 8 V16 M22 10 V14",
        return: "M20 12 H4 M11 5 L4 12 L11 19",
        star: "M12 2 L15 8.6 L22 9.4 L16.8 14.4 L18 21.4 L12 18 L6 21.4 L7.2 14.4 L2 9.4 L9 8.6 Z",
        favorite: "M12 2 L15 8.6 L22 9.4 L16.8 14.4 L18 21.4 L12 18 L6 21.4 L7.2 14.4 L2 9.4 L9 8.6 Z",
        filter: "M3 5 H21 L14 13 V19 L10 21 V13 Z",
        ascending: "M3 7 H9 M3 12 H12 M3 17 H15 M18 20 V4 M14 8 L18 4 L22 8",
        descending: "M3 7 H15 M3 12 H12 M3 17 H9 M18 4 V20 M14 16 L18 20 L22 16",
        top: "M5 4 H19 M5 14 L12 7 L19 14 M12 7 V21",
        bookmark: "M6 3 H18 V21 L12 17 L6 21 Z",
        folder: "M3 6 Q3 4 5 4 H10 L12 7 H19 Q21 7 21 9 V17 Q21 20 19 20 H5 Q3 20 3 18 Z M3 10 H21",
        settings: "M3 6 H8 M12 6 H21 M3 12 H15 M19 12 H21 M3 18 H5 M9 18 H21 M12 6 A2 2 0 1 1 8 6 A2 2 0 1 1 12 6 M19 12 A2 2 0 1 1 15 12 A2 2 0 1 1 19 12 M9 18 A2 2 0 1 1 5 18 A2 2 0 1 1 9 18",
        download: "M12 3 V15 M7 10 L12 15 L17 10 M4 15 V19 Q4 21 6 21 H18 Q20 21 20 19 V15",
        picture: "M5 4 H19 Q21 4 21 6 V18 Q21 20 19 20 H5 Q3 20 3 18 V6 Q3 4 5 4 Z M3 17 L8 12 L12 16 L16 11 L21 16 M12 9 A1.5 1.5 0 1 1 15 9 A1.5 1.5 0 1 1 12 9 Z",
        edit: "M4 16 L16 4 Q17 3 18 4 L20 6 Q21 7 20 8 L8 20 L3 21 Z M14 6 L18 10 M13 20 H21",
        minus: "M5 12 H19", plus: "M5 12 H19 M12 5 V19", close: "M6 6 L18 18 M18 6 L6 18",
        pause: "M7 5H10V19H7Z M14 5H17V19H14Z",
        play: "M7 4 L20 12 L7 20 Z",
        back: "M5 5 V19 M19 5 L8 12 L19 19 Z", next: "M19 5 V19 M5 5 L16 12 L5 19 Z",
        volume: "M3 9 H7 L12 5 V19 L7 15 H3 Z M15 9 Q18 12 15 15 M18 6 Q24 12 18 18",
        mute: "M3 9 H7 L12 5 V19 L7 15 H3 Z M16 9 L22 15 M16 15 L22 9",
        music: "M10 17 V5 L20 3 V15 M10 9 L20 7 M10 17 A3.5 3 0 1 1 3 17 A3.5 3 0 1 1 10 17 M20 15 A3.5 3 0 1 1 13 15 A3.5 3 0 1 1 20 15"
    })
    Shape {
        width: 24; height: 24
        transform: Scale { xScale: icon.width / 24; yScale: icon.height / 24 }
        ShapePath {
            strokeWidth: 1.85
            strokeColor: icon.tint
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            fillColor: ["play","pause","back","next","favorite"].includes(icon.symbol) ? icon.tint : "transparent"
            PathSvg { path: icon.paths[icon.symbol] || "" }
        }
    }
}
