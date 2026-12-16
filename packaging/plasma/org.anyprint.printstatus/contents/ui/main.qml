import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid
import org.kde.plasma.workspace.dbus

PlasmoidItem {
    id: root

    property var printStatus: ({ active: false })
    property bool requestPending: false
    property int staleAfterMs: 30000

    implicitWidth: 260
    implicitHeight: 140

    Plasmoid.title: "AnyPrint Print Status"
    Plasmoid.status: printStatus.active
        && Date.now() - Number(printStatus.updated_at) <= staleAfterMs
        ? PlasmaCore.Types.ActiveStatus
        : PlasmaCore.Types.HiddenStatus

    preferredRepresentation: Plasmoid.formFactor === PlasmaCore.Types.Planar
        ? fullRepresentation
        : null

    compactRepresentation: RowLayout {
        spacing: 6

        Label {
            text: root.printStatus.state || "Printing"
            font.bold: true
        }

        Label {
            visible: root.printStatus.progress_percent !== null
            text: root.printStatus.progress_percent + "%"
        }

        Label {
            visible: root.printStatus.temperature && root.printStatus.temperature !== "—"
            text: root.printStatus.temperature || ""
        }
    }

    fullRepresentation: ColumnLayout {
        Layout.minimumWidth: 260
        Layout.minimumHeight: 120
        spacing: 8

        Label {
            text: root.printStatus.state || "Printing"
            font.bold: true
            font.pixelSize: 16
        }

        ProgressBar {
            Layout.fillWidth: true
            visible: root.printStatus.progress_percent !== null
            from: 0
            to: 100
            value: root.printStatus.progress_percent || 0
        }

        Label {
            visible: root.printStatus.progress_percent !== null
            text: root.printStatus.progress_percent + "% complete"
        }

        Label {
            visible: root.printStatus.temperature && root.printStatus.temperature !== "—"
            text: "Extruder: " + (root.printStatus.temperature || "")
        }

        Label {
            visible: root.printStatus.elapsed !== null
                || root.printStatus.remaining !== null
            text: {
                const elapsed = root.printStatus.elapsed
                    ? "Elapsed " + root.printStatus.elapsed
                    : ""
                const remaining = root.printStatus.remaining
                    ? "Remaining " + root.printStatus.remaining
                    : ""
                return [elapsed, remaining].filter(Boolean).join("  ·  ")
            }
        }

        Label {
            visible: root.printStatus.finish_time !== null
            text: "Estimated finish: " + (root.printStatus.finish_time || "") + " local time"
        }
    }

    Timer {
        interval: 3000
        repeat: true
        running: true
        onTriggered: root.refreshStatus()
    }

    Component.onCompleted: refreshStatus()

    function refreshStatus() {
        if (requestPending) {
            return
        }
        requestPending = true
        SessionBus.asyncCall({
            "service": "org.anyprint.AnyPrint",
            "path": "/org/anyprint/PrintStatus",
            "iface": "local.PrintStatusService",
            "member": "GetStatus"
        }, function(reply) {
            root.requestPending = false
            try {
                const status = JSON.parse(reply.value)
                const fresh = Date.now() - Number(status.updated_at) <= root.staleAfterMs
                root.printStatus = status.active && fresh ? status : { active: false }
            } catch (error) {
                root.printStatus = { active: false }
            }
        }, function(_error) {
            root.requestPending = false
            root.printStatus = { active: false }
        })
    }
}
