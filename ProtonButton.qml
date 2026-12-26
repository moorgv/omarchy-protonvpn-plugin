import QtQuick
import qs.Commons
import qs.Commons as Commons

Rectangle {
    id: control

    property string label: ""
    property string symbol: ""
    property string fontFamily: Style.font.family
    property bool primary: false
    property bool selected: false
    property bool subtle: false
    property int controlHeight: 36
    signal clicked()

    implicitWidth: contents.implicitWidth + 24
    implicitHeight: controlHeight
    radius: 9
    color: !enabled ? "#171923" : pressed.pressed ? "#5B45C9" :
           primary ? (pressed.containsMouse ? "#9277FF" : "#8067E9") :
           selected ? "#322C52" : pressed.containsMouse ? "#252838" :
           subtle ? "transparent" : "#1B1D29"
    Behavior on color { ColorAnimation { duration: Style.duration(110) } }
    border.width: selected || activeFocus ? 1 : 0
    border.color: activeFocus ? "#B5A5FF" : "#8170D8"
    opacity: enabled ? 1 : 0.48
    activeFocusOnTab: enabled
    Accessible.role: Accessible.Button
    Accessible.name: label

    Keys.onReturnPressed: if (enabled) clicked()
    Keys.onEnterPressed: if (enabled) clicked()
    Keys.onSpacePressed: if (enabled) clicked()

    Row {
        id: contents
        anchors.centerIn: parent
        spacing: 7
        Text {
            visible: control.symbol !== ""
            text: control.symbol
            color: control.primary ? "#FFFFFF" : "#B3A8FF"
            font.pixelSize: 15
            font.family: control.fontFamily
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            text: control.label
            color: control.primary ? "#FFFFFF" : "#E7E6F3"
            font.pixelSize: 12
            font.family: control.fontFamily
            font.weight: control.primary || control.selected ? Font.DemiBold : Font.Medium
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    MouseArea {
        id: pressed
        anchors.fill: parent
        enabled: control.enabled
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: {
            control.forceActiveFocus()
            control.clicked()
        }
    }
}
