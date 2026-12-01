import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Выбор сетевого бэкенда zapret: nftables (по умолчанию) или iptables.
Item {
    id: page

    objectName: "firewallPage"

    signal back()

    readonly property var info: Backend.firewallInfo
    readonly property bool busy: Backend.firewallBusy

    //: Пользовательский выбор; до первого чтения состояния — умолчание.
    property string selected: "nftables"
    property bool loaded: false

    function backendTitle(name) {
        if (name === "nftables") return "nftables (рекомендуется)"
        if (name === "iptables") return "iptables (совместимость)"
        return "—"
    }

    function isAvailable(name) {
        return !!(page.info.available || {})[name]
    }

    function reload() {
        page.selected = page.info.configured || "nftables"
        page.loaded = true
    }

    function apply() {
        Backend.applyFirewall(page.selected)
    }

    Keys.onEscapePressed: page.back()

    Component.onCompleted: {
        Backend.refreshFirewall()
        focusTimer.start()
    }

    onVisibleChanged: if (visible) focusTimer.start()

    Timer {
        id: focusTimer
        interval: 60
        onTriggered: backButton.forceActiveFocus()
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: Theme.spaces.xl
        anchors.rightMargin: Theme.spaces.xl
        anchors.topMargin: Theme.spaces.lg
        anchors.bottomMargin: Theme.spaces.lg
        spacing: Theme.spaces.md

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.spaces.sm

            MButton {
                id: backButton
                variant: "icon"
                iconSource: "../icons/back.svg"
                onClicked: page.back()
                ToolTip.visible: hovered
                ToolTip.text: "Назад"
                KeyNavigation.down: nftRadio
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0

                Text {
                    text: "Настройка Firewall"
                    color: Theme.colors.on_surface
                    font.pixelSize: Theme.typeSize("title_large")
                    font.weight: Font.Medium
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }

                Text {
                    text: "Способ, которым zapret направляет трафик на обработку"
                    color: Theme.colors.on_surface_variant
                    font.pixelSize: Theme.typeSize("body_small")
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }
            }
        }

        Card {
            Layout.fillWidth: true
            title: "Состояние"
            subtitle: "Какой способ сохранён и какой работает сейчас"

            Text {
                width: parent.width
                text: page.info.installed === false
                    ? "Служба zapret не установлена"
                    : "В конфигурации: " + (page.info.configuredTitle || "не задано")
                color: page.info.installed === false ? Theme.colors.error : Theme.colors.on_surface
                font.pixelSize: Theme.typeSize("body_large")
                wrapMode: Text.WordWrap
            }

            Text {
                width: parent.width
                text: {
                    if (page.info.serviceActive !== true) return "Активный фаервол: служба остановлена"
                    return "Активный фаервол: " + (page.info.activeTitle || "неизвестно")
                }
                color: Theme.colors.on_surface_variant
                font.pixelSize: Theme.typeSize("body_medium")
                wrapMode: Text.WordWrap
            }

            Text {
                width: parent.width
                visible: (page.info.error || "").length > 0
                text: page.info.error || ""
                color: Theme.colors.error
                font.pixelSize: Theme.typeSize("body_small")
                wrapMode: Text.WordWrap
            }
        }

        Card {
            Layout.fillWidth: true
            title: "Способ подключения правил"
            subtitle: "Если всё работает, менять не нужно"

            ColumnLayout {
                width: parent.width
                spacing: Theme.spaces.xs

                MRadioButton {
                    id: nftRadio
                    objectName: "firewallNftRadio"
                    text: "nftables (рекомендуется)"
                    checked: page.selected === "nftables"
                    enabled: page.isAvailable("nftables") && !page.busy
                    onClicked: page.selected = "nftables"
                    KeyNavigation.down: iptRadio
                }

                MRadioButton {
                    id: iptRadio
                    objectName: "firewallIpRadio"
                    text: "iptables (совместимость)"
                    checked: page.selected === "iptables"
                    enabled: page.isAvailable("iptables") && !page.busy
                    onClicked: page.selected = "iptables"
                    KeyNavigation.up: nftRadio
                    KeyNavigation.down: applyButton
                }

                Text {
                    width: parent.width
                    visible: !page.isAvailable("nftables") || !page.isAvailable("iptables")
                    text: "Один из вариантов недоступен: в системе нет нужной утилиты (nft или iptables)."
                    color: Theme.colors.error
                    font.pixelSize: Theme.typeSize("body_small")
                    wrapMode: Text.WordWrap
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.spaces.sm

            MButton {
                id: applyButton
                objectName: "firewallApplyButton"
                text: page.busy ? "Применяется…" : "Применить"
                variant: "filled"
                enabled: !page.busy && page.info.installed !== false
                onClicked: page.apply()
                KeyNavigation.up: nftRadio
                KeyNavigation.right: refreshButton
            }

            MButton {
                id: refreshButton
                text: "Обновить"
                variant: "text"
                enabled: !page.busy
                onClicked: Backend.refreshFirewall()
                KeyNavigation.left: applyButton
            }

            Item { Layout.fillWidth: true }
        }

        Text {
            Layout.fillWidth: true
            text: page.info.serviceActive === true
                ? "Служба zapret будет перезапущена: сеть может пропасть на несколько секунд. "
                  + "При ошибке прежний выбор восстановится."
                : "Служба выключена: выбор сохранится и применится при следующем запуске."
            color: Theme.colors.on_surface_variant
            font.pixelSize: Theme.typeSize("body_small")
            wrapMode: Text.WordWrap
        }

        Item { Layout.fillHeight: true }
    }

    Connections {
        target: Backend

        function onFirewallChanged() {
            if (!page.loaded) {
                page.reload()
            }
        }
    }
}
