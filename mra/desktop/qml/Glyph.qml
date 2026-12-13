import QtQuick
import QtQuick.Shapes

Item {
    id: icon
    property string symbol
    property color tint: "#a8b3c5"
    implicitWidth: 18
    implicitHeight: 18
    readonly property var paths: ({
        grid: "M3 3H10V10H3Z M14 3H21V10H14Z M3 14H10V21H3Z M14 14H21V21H14Z",
        wave: "M2 11 V14 M7 7 V18 M12 3 V21 M17 6 V17 M22 10 V13",
        search: "M17 10 A7 7 0 1 1 3 10 A7 7 0 1 1 17 10 M15 15 L21 21",
        folder: "M3 6 Q3 4 5 4 H10 L12 7 H19 Q21 7 21 9 V17 Q21 20 19 20 H5 Q3 20 3 18 Z M3 10 H21",
        refresh: "M4 9 A8.5 8.5 0 0 1 19 7 L21 10 M21 4 V10 H15 M20 15 A8.5 8.5 0 0 1 5 17 L3 14 M3 20 V14 H9",
        settings: "M3 6 H8 M12 6 H21 M3 12 H15 M19 12 H21 M3 18 H5 M9 18 H21 M12 6 A2 2 0 1 1 8 6 A2 2 0 1 1 12 6 M19 12 A2 2 0 1 1 15 12 A2 2 0 1 1 19 12 M9 18 A2 2 0 1 1 5 18 A2 2 0 1 1 9 18",
        download: "M12 3 V15 M7 10 L12 15 L17 10 M4 15 V19 Q4 21 6 21 H18 Q20 21 20 19 V15",
        edit: "M4 16 L16 4 Q17 3 18 4 L20 6 Q21 7 20 8 L8 20 L3 21 Z M14 6 L18 10 M13 20 H21",
        expand: "M3 9 V4 H9 M15 4 H21 V9 M21 15 V20 H15 M9 20 H3 V15",
        shrink: "M3 9 H9 V4 M15 4 V9 H21 M21 15 H15 V20 M9 20 V15 H3",
        minus: "M5 12 H19", plus: "M5 12 H19 M12 5 V19", close: "M6 6 L18 18 M18 6 L6 18",
        play: "M7 4 L20 12 L7 20 Z", pause: "M6 5 H10 V19 H6 Z M15 5 H19 V19 H15 Z",
        back: "M5 5 V19 M19 5 L8 12 L19 19 Z", next: "M19 5 V19 M5 5 L16 12 L5 19 Z",
        volume: "M3 9 H7 L12 5 V19 L7 15 H3 Z M15 9 Q18 12 15 15 M18 6 Q24 12 18 18",
        mute: "M3 9 H7 L12 5 V19 L7 15 H3 Z M16 9 L22 15 M16 15 L22 9",
        loop: "M4 12 V9 Q4 6 7 6 H20 L17 3 M20 12 V15 Q20 18 17 18 H4 L7 21",
        right: "M9 5 L16 12 L9 19",
        music: "M10 17 V5 L20 3 V15 M10 9 L20 7 M10 17 A3.5 3 0 1 1 3 17 A3.5 3 0 1 1 10 17 M20 15 A3.5 3 0 1 1 13 15 A3.5 3 0 1 1 20 15"
    })
    Shape {
        width: 24; height: 24
        transform: Scale { xScale: icon.width / 24; yScale: icon.height / 24 }
        ShapePath {
            strokeWidth: icon.symbol === "wave" ? 3 : 1.85
            strokeColor: icon.tint
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            fillColor: ["play","pause","back","next"].includes(icon.symbol) ? icon.tint : "transparent"
            PathSvg { path: icon.paths[icon.symbol] || "" }
        }
    }
}
