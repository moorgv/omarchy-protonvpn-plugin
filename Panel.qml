pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls as Controls
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui as Ui

Ui.Panel {
    id: root

    readonly property string bridge: decodeURIComponent(Qt.resolvedUrl("bridge.py").toString().replace(/^file:\/\//, ""))
    readonly property string fontFamily: root.bar && root.bar.fontFamily ? root.bar.fontFamily : Style.font.family
    readonly property color ink: "#EEEFFA"
    readonly property color muted: "#9A9BAF"
    readonly property color purple: "#A995FF"
    readonly property color mint: "#69E6CA"
    readonly property int refreshIntervalSec: {
        const raw = root.setting("refreshIntervalSec", 45);
        const parsed = Number(raw);
        if (!isFinite(parsed)) return 45;
        return Math.max(0, Math.min(3600, Math.round(parsed)));
    }
    property var connection: ({})
    property var servers: []
    property bool catalogLoaded: false
    property bool freePlan: false
    property bool secureOnly: false
    property string query: ""
    property string expandedCountry: ""
    property string page: "home"
    property string notice: ""
    property bool noticeError: false
    property var actionCommand: []
    property bool statusAnswered: false
    property bool catalogAnswered: false
    property bool actionAnswered: false
    property bool statusFull: true
    property bool refreshFullPending: false
    property double lastFullAt: 0
    property var pendingAction: null
    property var statusCommand: ["/usr/bin/python3", bridge, "status"]
    readonly property bool busy: actionProcess.running || pendingAction !== null
    readonly property bool connected: connection.connected === true
    readonly property bool knownState: connection.connected !== undefined
    readonly property var rows: buildRows()

    implicitHeight: barButton.implicitHeight
    implicitWidth: barButton.implicitWidth
    moduleName: "io.github.moorgv.protonvpn"
    ipcTarget: "io.github.moorgv.protonvpn"

    function plainText(value) {
        return String(value || "").replace(/[<>&\x00-\x1f\x7f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 120);
    }
    function switchPage(next) {
        page = next;
        if (next === "countries" && !catalogLoaded) loadCatalog();
    }
    function connectedCountry() {
        const name = connection.serverName || "";
        for (let i = 0; i < servers.length; i++) {
            if (servers[i].name === name) return servers[i].countryName;
        }
        return name || "Connected";
    }
    function refresh(full) {
        if (statusProcess.running) {
            if (full === true && !statusFull) refreshFullPending = true;
            return;
        }
        if (busy) {
            if (full === true) refreshFullPending = true;
            return;
        }
        statusFull = full === true;
        if (statusFull) refreshFullPending = false;
        statusCommand = ["/usr/bin/python3", bridge, statusFull ? "status" : "state"];
        statusAnswered = false;
        statusProcess.running = true;
    }
    function loadCatalog() {
        if (!catalogProcess.running && !busy) {
            catalogAnswered = false;
            catalogProcess.running = true;
        }
    }
    function act(args) {
        if (busy) return;
        notice = "Working…";
        noticeError = false;
        noticeTimer.stop();
        if (statusProcess.running) {
            pendingAction = args;
            return;
        }
        launchAction(args);
    }
    function launchAction(args) {
        refreshFullPending = false;
        actionAnswered = false;
        actionCommand = ["/usr/bin/python3", bridge, "action"].concat(args);
        actionProcess.running = true;
    }
    function showError(message) {
        noticeError = true;
        notice = message;
        noticeTimer.restart();
    }
    function readReply(value, kind) {
        try {
            const reply = JSON.parse(value);
            if (!reply.ok) {
                showError(reply.error || "Proton VPN returned an error.");
                if (kind === "status" || kind === "state") connection = {};
                return;
            }
            if (kind === "status") {
                connection = reply.result;
                lastFullAt = Date.now();
            } else if (kind === "state") {
                connection = Object.assign({}, connection, reply.result);
            } else if (kind === "catalog") {
                servers = reply.result.servers || [];
                freePlan = reply.result.freePlan === true;
                catalogLoaded = true;
                if (noticeError) {
                    notice = "";
                    noticeError = false;
                }
            } else {
                if (reply.result.state)
                    connection = Object.assign({}, connection, reply.result.state);
                notice = "";
                noticeError = false;
            }
        } catch (e) {
            showError("Invalid response from the Proton VPN bridge.");
            if (kind === "status" || kind === "state") connection = {};
        }
    }
    function buildRows() {
        const term = query.trim().toLocaleLowerCase();
        const groups = {};
        const names = {};
        for (let i = 0; i < servers.length; i++) {
            const server = servers[i];
            if (secureOnly && !server.secureCore) continue;
            const code = server.country;
            if (!groups[code]) groups[code] = [];
            groups[code].push(server);
            names[code] = server.countryName;
        }
        const codes = Object.keys(groups).sort((a, b) => names[a].localeCompare(names[b]));
        const result = [];
        for (let i = 0; i < codes.length; i++) {
            const code = codes[i];
            const group = groups[code];
            const countryMatch = (names[code] + " " + code).toLocaleLowerCase().includes(term);
            const matches = term === "" || countryMatch ? group : group.filter(s =>
                (s.name + " " + s.city + " " + s.entryCountry +
                 (s.secureCore ? " Secure Core" : "") + (s.p2p ? " P2P" : "") +
                 (s.tor ? " Tor" : "")).toLocaleLowerCase().includes(term));
            if (matches.length === 0) continue;
            result.push({kind: "country", code: code, name: names[code], count: group.length});
            if (term !== "" || expandedCountry === code) {
                for (let j = 0; j < matches.length; j++)
                    result.push({kind: "server", server: matches[j]});
            }
        }
        return result;
    }

    Component.onCompleted: refresh(true)
    onOpenedChanged: if (opened) {
        refresh(Date.now() - lastFullAt > 120000);
        if (page === "countries" && !catalogLoaded) loadCatalog();
    }

    Process {
        id: statusProcess
        command: root.statusCommand
        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                root.statusAnswered = true;
                root.readReply(text, root.statusFull ? "status" : "state");
            }
        }
        onRunningChanged: if (!running) Qt.callLater(() => {
            if (!root.statusAnswered) {
                root.connection = {};
                root.showError("Connection status is unavailable.");
            }
            if (root.pendingAction !== null) {
                const queued = root.pendingAction;
                root.pendingAction = null;
                root.notice = "Working…";
                root.noticeError = false;
                noticeTimer.stop();
                root.launchAction(queued);
            } else if (root.refreshFullPending) {
                root.refreshFullPending = false;
                root.refresh(true);
            }
        })
    }
    Process {
        id: catalogProcess
        command: ["/usr/bin/timeout", "--kill-after=2s", "50s", "/usr/bin/python3", root.bridge, "catalog"]
        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                root.catalogAnswered = true;
                root.readReply(text, "catalog");
            }
        }
        onRunningChanged: if (!running) Qt.callLater(() => {
            if (!root.catalogAnswered) {
                root.showError("Could not load the server list.");
            }
        })
    }
    Process {
        id: actionProcess
        command: root.actionCommand
        stdout: StdioCollector {
            waitForEnd: true
            onStreamFinished: {
                root.actionAnswered = true;
                root.readReply(text, "action");
            }
        }
        onRunningChanged: if (!running) Qt.callLater(() => {
            if (!root.actionAnswered) {
                root.showError("The action ended without a valid response. Check status before retrying.");
            }
            root.refresh(true);
        })
    }
    Timer {
        interval: Math.max(5, root.refreshIntervalSec) * 1000
        repeat: true
        running: root.refreshIntervalSec > 0 && !(root.bar && root.bar.sessionLocked)
        onTriggered: root.refresh(false)
    }
    Timer {
        id: noticeTimer
        interval: 12000
        repeat: false
        onTriggered: if (!root.busy) root.notice = ""
    }

    Ui.BarIconButton {
        id: barButton
        anchors.fill: parent
        bar: root.bar
        text: ""
        tooltipText: !root.knownState ? "Proton VPN · status unknown" :
                     root.connected ? "Proton VPN · " + (root.plainText(root.connection.server) || "connected") : "Proton VPN · disconnected"
        iconComponent: Component {
            Item {
                Image {
                    anchors.fill: parent
                    anchors.margins: 1
                    source: Qt.resolvedUrl("icon.svg")
                    fillMode: Image.PreserveAspectFit
                    opacity: root.connected ? 1 : 0.78
                    asynchronous: true
                    cache: true
                }
                Rectangle {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    width: 5
                    height: 5
                    radius: 3
                    color: !root.knownState ? "#E7BE6A" : root.connected ? root.mint : "#858499"
                }
            }
        }
        onPressed: function(mouseButton) {
            if (mouseButton === Qt.MiddleButton) root.refresh(true);
            else if (mouseButton === Qt.LeftButton) root.toggle();
        }
    }

    Ui.KeyboardPanel {
        id: popup
        anchorItem: barButton
        owner: root
        bar: root.bar
        open: root.opened
        focusTarget: frame
        contentWidth: fittedContentWidth(Style.space(390))
        contentHeight: fittedContentHeight(Style.space(560), Style.space(650))
        padding: 0

        Rectangle {
            id: frame
            anchors.fill: parent
            color: "#0F1018"
            radius: Style.cornerRadius
            focus: true
            Keys.onEscapePressed: root.close()

            Column {
                id: chrome
                anchors.fill: parent
                anchors.margins: 6

                Item {
                    id: header
                    width: parent.width
                    height: 54
                    Image {
                        x: 8
                        anchors.verticalCenter: parent.verticalCenter
                        width: 27
                        height: 27
                        source: Qt.resolvedUrl("icon.svg")
                        fillMode: Image.PreserveAspectFit
                    }
                    Column {
                        x: 45
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Text {
                            text: "Proton VPN"
                            color: root.ink
                            font.family: root.fontFamily
                            font.pixelSize: 16
                            font.weight: Font.DemiBold
                            textFormat: Text.PlainText
                        }
                        Text {
                            text: root.busy ? "WORKING" : !root.knownState ? "STATUS UNKNOWN" :
                                  root.connected ? "CONNECTED" : "DISCONNECTED"
                            color: root.busy || !root.knownState ? "#E7BE6A" : root.connected ? root.mint : root.muted
                            font.family: root.fontFamily
                            font.pixelSize: 9
                            font.weight: Font.DemiBold
                            font.letterSpacing: 1.5
                            textFormat: Text.PlainText
                        }
                    }
                    ProtonButton {
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        width: 30
                        controlHeight: 30
                        fontFamily: root.fontFamily
                        label: "↻"
                        subtle: true
                        enabled: !root.busy
                        onClicked: {
                            root.refresh(true);
                            if (root.page === "countries") root.loadCatalog();
                        }
                    }
                }

                Rectangle { width: parent.width; height: 1; color: "#2A2C39" }

                Item {
                    width: parent.width
                    height: root.notice.length ? 7 : 0
                }

                Rectangle {
                    width: parent.width
                    height: root.notice.length ? 43 : 0
                    visible: root.notice.length > 0
                    color: root.noticeError ? "#362128" : "#18332F"
                    radius: 7
                    Text {
                        anchors.fill: parent
                        anchors.margins: 8
                        text: root.notice
                        color: root.noticeError ? "#FFB5BE" : "#B0F1DA"
                        font.family: root.fontFamily
                        font.pixelSize: 10
                        wrapMode: Text.Wrap
                        elide: Text.ElideRight
                        maximumLineCount: 2
                        textFormat: Text.PlainText
                    }
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.notice = ""
                    }
                }

                Loader {
                    id: pageLoader
                    width: parent.width
                    height: Math.max(100, chrome.height - header.height - footer.height - 2 -
                                     (root.notice.length ? 50 : 0))
                    sourceComponent: root.page === "home" ? homePage :
                                     root.page === "countries" ? countriesPage : settingsPage
                }

                Rectangle { width: parent.width; height: 1; color: "#2A2C39" }

                Row {
                    id: footer
                    width: parent.width
                    height: 54
                    Repeater {
                        model: [
                            {page: "home", label: "Home", glyph: "⌂"},
                            {page: "countries", label: "Countries", glyph: "◎"},
                            {page: "settings", label: "Settings", glyph: "⚙"}
                        ]
                        Item {
                            id: navItem
                            required property var modelData
                            width: footer.width / 3
                            height: footer.height
                            Rectangle {
                                anchors.fill: parent
                                anchors.margins: 4
                                radius: 8
                                color: root.page === navItem.modelData.page ? "#242237" :
                                       navHover.containsMouse ? "#1B1A2B" : "transparent"
                                Behavior on color { ColorAnimation { duration: Style.duration(110) } }
                            }
                            Column {
                                anchors.centerIn: parent
                                spacing: 0
                                Text {
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    text: navItem.modelData.glyph
                                    color: root.page === navItem.modelData.page ? root.ink : root.muted
                                    font.family: root.fontFamily
                                    font.pixelSize: 20
                                    textFormat: Text.PlainText
                                }
                                Text {
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    text: navItem.modelData.label
                                    color: root.page === navItem.modelData.page ? root.ink : root.muted
                                    font.family: root.fontFamily
                                    font.pixelSize: 10
                                    textFormat: Text.PlainText
                                }
                            }
                            MouseArea {
                                id: navHover
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.switchPage(navItem.modelData.page)
                            }
                        }
                    }
                }
            }
        }
    }

    Component {
        id: homePage
        Flickable {
            id: homeScroll
            clip: true
            contentWidth: width
            contentHeight: homeColumn.implicitHeight + 24
            boundsBehavior: Flickable.StopAtBounds
            Column {
                id: homeColumn
                y: 12
                width: homeScroll.width
                spacing: 11

                Item {
                    width: parent.width
                    height: root.connected ? 165 : 37

                    Rectangle {
                        anchors.fill: parent
                        visible: root.connected
                        radius: 14
                        gradient: Gradient {
                            GradientStop { position: 0; color: "#26223F" }
                            GradientStop { position: 1; color: "#171D2B" }
                        }
                        border.width: 1
                        border.color: "#3F395D"
                        Rectangle {
                            x: 15; y: 16; width: 7; height: 7; radius: 4
                            color: root.mint
                        }
                        Text {
                            x: 29; y: 13
                            text: "SECURE CONNECTION"
                            color: root.mint
                            font.family: root.fontFamily
                            font.pixelSize: 10
                            font.weight: Font.DemiBold
                            font.letterSpacing: 1.1
                            textFormat: Text.PlainText
                        }
                        Text {
                            x: 15; y: 43
                            width: parent.width - 30
                            text: root.connectedCountry()
                            color: root.ink
                            font.family: root.fontFamily
                            font.pixelSize: 23
                            font.weight: Font.DemiBold
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                        Text {
                            x: 15; y: 78
                            width: parent.width - 30
                            text: root.connection.server || ""
                            color: root.muted
                            font.family: root.fontFamily
                            font.pixelSize: 11
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                    }
                    ProtonButton {
                        x: root.connected ? 15 : 0
                        y: root.connected ? 113 : 0
                        width: parent.width - (root.connected ? 30 : 0)
                        controlHeight: 37
                        fontFamily: root.fontFamily
                        label: root.connected ? "Disconnect" : "Quick connect"
                        symbol: root.connected ? "⏻" : "➜"
                        primary: !root.connected
                        enabled: root.knownState && !root.busy
                        onClicked: root.act([root.connected ? "disconnect" : "fastest"])
                    }
                }

                Row {
                    width: parent.width
                    spacing: 7
                    ProtonButton {
                        width: (parent.width - 7) / 2
                        fontFamily: root.fontFamily
                        label: "Secure Core"
                        symbol: "◇"
                        enabled: root.knownState && !root.busy && (root.catalogLoaded ? !root.freePlan : root.connection.netshield !== "Upgrade to enable")
                        onClicked: root.act(["secure-core"])
                    }
                    ProtonButton {
                        width: (parent.width - 7) / 2
                        fontFamily: root.fontFamily
                        label: "Browse countries"
                        symbol: "◎"
                        onClicked: root.switchPage("countries")
                    }
                }

                Text {
                    text: "CONNECTION DETAILS"
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    font.weight: Font.DemiBold
                    font.letterSpacing: 1.3
                    textFormat: Text.PlainText
                }
                Rectangle {
                    width: parent.width
                    height: 69
                    radius: 10
                    color: "#191B27"
                    Row {
                        anchors.fill: parent
                        anchors.margins: 13
                        spacing: 8
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 6
                            Text {
                                text: "SERVER"
                                color: root.muted
                                font.family: root.fontFamily
                                font.pixelSize: 9
                                textFormat: Text.PlainText
                            }
                            Text {
                                width: parent.width
                                text: root.connected ? (root.connection.serverName || "—") : "—"
                                color: root.ink
                                font.family: root.fontFamily
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                                textFormat: Text.PlainText
                            }
                        }
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 6
                            Text {
                                text: "PROTOCOL"
                                color: root.muted
                                font.family: root.fontFamily
                                font.pixelSize: 9
                                textFormat: Text.PlainText
                            }
                            Text {
                                width: parent.width
                                text: root.connected ? (root.connection.protocol || "—") : "—"
                                color: root.ink
                                font.family: root.fontFamily
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                                textFormat: Text.PlainText
                            }
                        }
                        Column {
                            width: (parent.width - 16) / 3
                            spacing: 5
                            Text {
                                text: "LOAD"
                                color: root.muted
                                font.family: root.fontFamily
                                font.pixelSize: 9
                                textFormat: Text.PlainText
                            }
                            Text {
                                text: root.connected && typeof root.connection.load === "number" ? root.connection.load + "%" : "—"
                                color: root.ink
                                font.family: root.fontFamily
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                textFormat: Text.PlainText
                            }
                            Rectangle {
                                width: parent.width - 5; height: 3; radius: 2; color: "#38394D"
                                Rectangle {
                                    width: root.connected && typeof root.connection.load === "number" ?
                                           parent.width * Math.max(0, Math.min(100, root.connection.load)) / 100 : 0
                                    height: parent.height; radius: 2
                                    color: typeof root.connection.load === "number" && root.connection.load > 80 ? "#EEAD78" : root.mint
                                }
                            }
                        }
                    }
                }

                Text {
                    text: "PROTECTION"
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    font.weight: Font.DemiBold
                    font.letterSpacing: 1.3
                    textFormat: Text.PlainText
                }
                Rectangle {
                    width: parent.width; height: 87; radius: 10
                    color: protectionHover.containsMouse ? "#202332" : "#191B27"
                    Behavior on color { ColorAnimation { duration: Style.duration(110) } }
                    Column {
                        anchors.fill: parent
                        Item {
                            width: parent.width; height: 43
                            Text {
                                x: 13
                                anchors.verticalCenter: parent.verticalCenter
                                text: "Kill Switch"
                                color: root.ink
                                font.family: root.fontFamily
                                font.pixelSize: 12
                                textFormat: Text.PlainText
                            }
                            Text {
                                anchors.right: parent.right; anchors.rightMargin: 13
                                anchors.verticalCenter: parent.verticalCenter
                                text: root.connection.killSwitch === "standard" ? "Standard" :
                                      root.connection.killSwitch === "off" ? "Off" : "Unknown"
                                color: root.connection.killSwitch === "standard" ? root.mint : root.muted
                                font.family: root.fontFamily
                                font.pixelSize: 11
                                textFormat: Text.PlainText
                            }
                        }
                        Rectangle { width: parent.width; height: 1; color: "#292B38" }
                        Item {
                            width: parent.width; height: 43
                            Text {
                                x: 13
                                anchors.verticalCenter: parent.verticalCenter
                                text: "NetShield"
                                color: root.ink
                                font.family: root.fontFamily
                                font.pixelSize: 12
                                textFormat: Text.PlainText
                            }
                            Text {
                                anchors.right: parent.right; anchors.rightMargin: 13
                                anchors.verticalCenter: parent.verticalCenter
                                text: root.connection.netshield === "malware-ads-trackers" ? "Ads + trackers" :
                                      root.connection.netshield === "malware-only" ? "Malware only" :
                                      root.connection.netshield === "off" ? "Off" : "Unavailable"
                                color: root.connection.netshield === "malware-ads-trackers" ? root.mint : root.muted
                                font.family: root.fontFamily
                                font.pixelSize: 11
                                textFormat: Text.PlainText
                            }
                        }
                    }
                    MouseArea {
                        id: protectionHover
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.switchPage("settings")
                    }
                }
                Text {
                    width: parent.width
                    text: "Connection and protection are managed by the official Proton VPN CLI."
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
            }
        }
    }

    Component {
        id: countriesPage
        Item {
            id: countryPage
            Column {
                anchors.fill: parent
                spacing: 9
                Item {
                    id: countryHeader
                    width: parent.width; height: 44
                    Text {
                        x: 5; y: 8
                        text: "Countries"
                        color: root.ink
                        font.family: root.fontFamily
                        font.pixelSize: 20
                        font.weight: Font.DemiBold
                        textFormat: Text.PlainText
                    }
                    Text {
                        anchors.right: parent.right; anchors.rightMargin: 5; y: 13
                        text: root.catalogLoaded ? root.servers.length + " servers" : "Loading…"
                        color: root.muted
                        font.family: root.fontFamily
                        font.pixelSize: 10
                        textFormat: Text.PlainText
                    }
                }
                Controls.TextField {
                    id: searchField
                    width: parent.width
                    height: 37
                    leftPadding: 12
                    rightPadding: root.query.length > 0 ? 32 : 12
                    text: root.query
                    placeholderText: "Search country, city or server…"
                    color: root.ink
                    placeholderTextColor: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 12
                    selectByMouse: true
                    background: Rectangle {
                        radius: 9
                        color: "#1A1C28"
                        border.width: searchField.activeFocus ? 1 : 0
                        border.color: root.purple
                    }
                    onTextEdited: root.query = text
                    Keys.onEscapePressed: function(event) {
                        if (root.query.length > 0) root.query = "";
                        else root.close();
                        event.accepted = true;
                    }
                    Item {
                        anchors.right: parent.right
                        anchors.rightMargin: 6
                        anchors.verticalCenter: parent.verticalCenter
                        width: 22
                        height: 22
                        visible: root.query.length > 0
                        Rectangle {
                            anchors.fill: parent
                            radius: 6
                            color: clearMouse.containsMouse ? "#2B2E40" : "transparent"
                        }
                        Text {
                            anchors.centerIn: parent
                            text: "×"
                            color: clearMouse.containsMouse ? root.ink : root.muted
                            font.family: root.fontFamily
                            font.pixelSize: 14
                            textFormat: Text.PlainText
                        }
                        MouseArea {
                            id: clearMouse
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: {
                                root.query = "";
                                searchField.forceActiveFocus();
                            }
                        }
                    }
                }
                Row {
                    id: filterRow
                    width: parent.width
                    spacing: 7
                    ProtonButton {
                        fontFamily: root.fontFamily
                        label: "All servers"
                        selected: !root.secureOnly
                        controlHeight: 30
                        onClicked: root.secureOnly = false
                    }
                    ProtonButton {
                        fontFamily: root.fontFamily
                        label: "Secure Core"
                        selected: root.secureOnly
                        controlHeight: 30
                        onClicked: root.secureOnly = true
                    }
                }
                Text {
                    id: catalogHint
                    width: parent.width
                    height: 26
                    text: catalogProcess.running ? "Loading Proton servers…" :
                          !root.catalogLoaded ? "Sign in with protonvpn signin <username>, then refresh." :
                          root.rows.length === 0 ? "No servers match your search." :
                          root.freePlan ? "Free plan · individual server selection requires Plus" :
                          "Select a country or expand it to choose a server"
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
                ListView {
                    id: serverList
                    width: parent.width
                    height: Math.max(80, countryPage.height - countryHeader.height - searchField.height - filterRow.height - catalogHint.height - 36)
                    clip: true
                    model: root.rows
                    spacing: 3
                    delegate: Item {
                        id: row
                        required property var modelData
                        readonly property bool isCountry: modelData.kind === "country"
                        readonly property var server: isCountry ? ({}) : modelData.server
                        width: serverList.width
                        height: isCountry ? 47 : 51
                        Rectangle {
                            anchors.fill: parent
                            radius: 9
                            color: rowMouse.containsMouse ? (row.isCountry ? "#232636" : "#1C1F2E") :
                                   (row.isCountry ? "#1C1E2A" : "#151722")
                            border.width: !row.isCountry && root.connection.serverName === row.server.name ? 1 : 0
                            border.color: root.purple
                            Behavior on color { ColorAnimation { duration: Style.duration(100) } }
                        }
                        Text {
                            x: row.isCountry ? 12 : 25
                            y: row.isCountry ? 8 : 7
                            width: parent.width - (row.isCountry ? 99 : 41)
                            text: row.isCountry ? row.modelData.name : row.server.name
                            color: row.isCountry || row.server.available ? root.ink : root.muted
                            font.family: root.fontFamily
                            font.pixelSize: 12
                            font.weight: row.isCountry ? Font.DemiBold : Font.Medium
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                        Text {
                            x: row.isCountry ? 12 : 25
                            y: row.isCountry ? 27 : 28
                            width: parent.width - (row.isCountry ? 99 : 41)
                            text: row.isCountry ? row.modelData.code + " · " + row.modelData.count + " servers" :
                                  (row.server.city || "Location unknown") +
                                  (row.server.secureCore ? " · Secure Core via " + row.server.entryCountry : "") +
                                  (row.server.p2p ? " · P2P" : "") +
                                  (row.server.tor ? " · Tor" : "") +
                                  (row.server.load === null ? "" : " · " + row.server.load + "%") +
                                  (!row.server.available ? " · Unavailable" : "")
                            color: root.muted
                            font.family: root.fontFamily
                            font.pixelSize: 10
                            elide: Text.ElideRight
                            textFormat: Text.PlainText
                        }
                        MouseArea {
                            id: rowMouse
                            anchors.left: parent.left
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            width: parent.width - (row.isCountry ? 73 : 0)
                            hoverEnabled: true
                            enabled: row.isCountry || (row.server.available && !root.busy)
                            cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: {
                                if (row.isCountry)
                                    root.expandedCountry = root.expandedCountry === row.modelData.code ? "" : row.modelData.code;
                                else root.act(["server", row.server.name]);
                            }
                        }
                        ProtonButton {
                            anchors.right: parent.right
                            anchors.rightMargin: 7
                            anchors.verticalCenter: parent.verticalCenter
                            width: 61
                            controlHeight: 29
                            fontFamily: root.fontFamily
                            label: "Connect"
                            visible: row.isCountry
                            enabled: row.isCountry && !root.freePlan && !root.busy
                            onClicked: root.act(["country", row.modelData.code])
                        }
                    }
                }
            }
        }
    }

    Component {
        id: settingsPage
        Flickable {
            id: settingsScroll
            clip: true
            contentWidth: width
            contentHeight: settingsColumn.implicitHeight + 24
            boundsBehavior: Flickable.StopAtBounds
            Column {
                id: settingsColumn
                y: 12
                width: settingsScroll.width
                spacing: 11
                Text {
                    text: "Protection"
                    color: root.ink
                    font.family: root.fontFamily
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                    textFormat: Text.PlainText
                }
                Text {
                    width: parent.width
                    text: "Control your VPN protections with Proton's official CLI."
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
                Rectangle {
                    width: parent.width; height: 124; radius: 11; color: "#191B27"
                    Text {
                        x: 13; y: 13
                        text: "Kill Switch"
                        color: root.ink
                        font.family: root.fontFamily
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        textFormat: Text.PlainText
                    }
                    Text {
                        x: 13; y: 36; width: parent.width - 26
                        text: "Block internet traffic if the VPN connection drops."
                        color: root.muted
                        font.family: root.fontFamily
                        font.pixelSize: 10
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                    }
                    Row {
                        x: 13; y: 73; spacing: 7
                        ProtonButton {
                            fontFamily: root.fontFamily
                            label: "Off"
                            selected: root.connection.killSwitch === "off"
                            enabled: root.knownState && !root.connected && !root.busy &&
                                     ["off", "standard"].indexOf(root.connection.killSwitch) >= 0
                            onClicked: root.act(["kill-switch", "off"])
                        }
                        ProtonButton {
                            fontFamily: root.fontFamily
                            label: "Standard"
                            selected: root.connection.killSwitch === "standard"
                            enabled: root.knownState && !root.connected && !root.busy &&
                                     ["off", "standard"].indexOf(root.connection.killSwitch) >= 0
                            onClicked: root.act(["kill-switch", "standard"])
                        }
                    }
                }
                Text {
                    width: parent.width
                    visible: root.connected
                    text: "Disconnect before changing Kill Switch. The CLI requires this."
                    color: "#E7BE6A"
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
                Rectangle {
                    width: parent.width; height: 216; radius: 11; color: "#191B27"
                    Text {
                        x: 13; y: 13
                        text: "NetShield"
                        color: root.ink
                        font.family: root.fontFamily
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        textFormat: Text.PlainText
                    }
                    Text {
                        x: 13; y: 36; width: parent.width - 26
                        text: "DNS filtering for malware, ads and trackers."
                        color: root.muted
                        font.family: root.fontFamily
                        font.pixelSize: 10
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                    }
                    Column {
                        x: 13; y: 65; width: parent.width - 26; spacing: 7
                        Repeater {
                            model: [
                                {value: "off", label: "Off"},
                                {value: "malware-only", label: "Block malware"},
                                {value: "malware-ads-trackers", label: "Block malware, ads + trackers"}
                            ]
                            ProtonButton {
                                required property var modelData
                                width: parent.width
                                fontFamily: root.fontFamily
                                label: modelData.label
                                selected: root.connection.netshield === modelData.value
                                enabled: !root.busy &&
                                         ["off", "malware-only", "malware-ads-trackers"].indexOf(root.connection.netshield) >= 0
                                onClicked: root.act(["netshield", modelData.value])
                            }
                        }
                    }
                }
                Text {
                    width: parent.width
                    visible: root.freePlan || root.connection.netshield === "Upgrade to enable"
                    text: "NetShield and Secure Core require a paid Proton VPN plan."
                    color: root.muted
                    font.family: root.fontFamily
                    font.pixelSize: 10
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                }
                Rectangle {
                    width: parent.width; height: 48; radius: 10; color: "#191B27"
                    Text {
                        x: 13
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Plan"
                        color: root.ink
                        font.family: root.fontFamily
                        font.pixelSize: 12
                        textFormat: Text.PlainText
                    }
                    Text {
                        anchors.right: parent.right; anchors.rightMargin: 13
                        anchors.verticalCenter: parent.verticalCenter
                        text: !root.catalogLoaded ? "Unknown" : root.freePlan ? "Free" : "Plus"
                        color: root.muted
                        font.family: root.fontFamily
                        font.pixelSize: 11
                        textFormat: Text.PlainText
                    }
                }
            }
        }
    }
}
