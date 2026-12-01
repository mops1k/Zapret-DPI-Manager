import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../components"

// Автоподбор стратегий: выбор стратегий в модальном окне (три колонки),
// запуск и прогресс по фазам без лог-бокса.
Item {
    id: page

    signal back()
    signal openReport()

    readonly property var allStrategies: Backend.strategies
    readonly property bool running: Backend.testerRunning
    readonly property var progress: Backend.testerProgress
    //: Порядок как в простом выборе стратегий: заполнение по столбцам
    //: (1,2,3… вниз в первой колонке, затем вторая), а не по строкам.
    readonly property int columns: 3
    readonly property int perColumn: allStrategies.length === 0 ? 0
        : Math.ceil(allStrategies.length / columns)
    readonly property var orderedStrategies: {
        const source = page.allStrategies
        const cols = page.columns
        const perCol = page.perColumn
        if (perCol <= 0) {
            return source
        }
        const ordered = []
        for (let slot = 0; slot < source.length; slot++) {
            const row = Math.floor(slot / cols)
            const col = slot % cols
            const index = col * perCol + row
            if (index < source.length) {
                ordered.push(source[index])
            }
        }
        return ordered
    }
    readonly property int selectedCount: {
        let count = 0
        for (const name in page.selected) {
            if (page.selected[name]) {
                count += 1
            }
        }
        return count
    }
    readonly property real progressValue: {
        if (page.progress.total > 0 && page.running) {
            return page.progress.current / page.progress.total
        }
        return page.progress.phase === "Готово" ? 1.0 : 0.0
    }

    property var selected: ({})
    property string mode: "standard"
    property bool logOpen: false

    function selectAll(value) {
        const next = {}
        for (let i = 0; i < page.allStrategies.length; i++) {
            next[page.allStrategies[i].name] = value
        }
        page.selected = next
    }

    function kindColor(kind) {
        switch (kind) {
        case "success": return Theme.colors.success
        case "warning": return Theme.colors.warning
        case "error": return Theme.colors.error
        case "primary": return Theme.colors.primary
        default: return Theme.colors.on_surface
        }
    }

    function toggle(name) {
        const next = Object.assign({}, page.selected)
        next[name] = !next[name]
        page.selected = next
    }

    function start() {
        const names = []
        for (const name in page.selected) {
            if (page.selected[name]) {
                names.push(name)
            }
        }
        if (names.length === 0) {
            return
        }
        Backend.startStrategyTest(page.mode, names)
    }

    function statusText() {
        if (page.running) {
            const p = page.progress
            if (p.total > 0) {
                return p.phase + " · стратегия " + p.current + " из " + p.total
                    + (p.label ? " · " + p.label : "")
            }
            return (p.phase || "Подготовка") + "…"
        }
        if (page.progress.phase === "Готово" && Backend.testerSummary.length > 0) {
            return Backend.testerSummary
        }
        return "Выберите стратегии и запустите перебор"
    }

    Keys.onEscapePressed: page.back()

    Component.onCompleted: {
        Backend.refreshStrategies()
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
                KeyNavigation.down: modeBox
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0

                Text {
                    text: "Автоподбор стратегий"
                    color: Theme.colors.on_surface
                    font.pixelSize: Theme.typeSize("title_large")
                    font.weight: Font.Medium
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }

                Text {
                    text: "Перебор стратегий с проверкой YouTube, Discord и Telegram"
                    color: Theme.colors.on_surface_variant
                    font.pixelSize: Theme.typeSize("body_small")
                    Layout.fillWidth: true
                    elide: Text.ElideRight
                }
            }

            BusyIndicator {
                running: page.running
                visible: page.running
                implicitWidth: 22
                implicitHeight: 22
            }
        }

        // Параметры запуска.
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.spaces.sm

            ComboBox {
                id: modeBox
                Layout.preferredWidth: 320
                model: Backend.testerModes
                textRole: "label"
                enabled: !page.running
                currentIndex: 0
                onActivated: {
                    const items = Backend.testerModes
                    page.mode = items[currentIndex].value
                }
                indicator: Text {
                    x: modeBox.width - width - Theme.spaces.md
                    y: (modeBox.height - height) / 2
                    text: "▾"
                    color: Theme.colors.on_surface_variant
                    font.pixelSize: 14
                }
                background: Rectangle {
                    radius: Theme.radii.sm
                    color: Theme.colors.surface_container_high
                    border.width: 1
                    border.color: modeBox.activeFocus ? Theme.colors.primary
                        : Theme.colors.outline_variant
                }
                contentItem: Text {
                    leftPadding: Theme.spaces.sm
                    verticalAlignment: Text.AlignVCenter
                    text: modeBox.displayText
                    color: Theme.colors.on_surface
                    font.pixelSize: Theme.typeSize("body_large")
                    elide: Text.ElideRight
                }
                KeyNavigation.down: startButton
            }

            MButton {
                id: startButton
                text: page.running ? "Остановить тест" : "Запустить тест"
                variant: "filled"
                enabled: page.running || page.selectedCount > 0
                iconSource: page.running ? "../icons/close.svg" : "../icons/play.svg"
                onClicked: page.running ? Backend.stopStrategyTest() : page.start()
                KeyNavigation.right: applyButton
                KeyNavigation.up: modeBox
            }

            MButton {
                id: reportButton
                text: "Отчёт"
                variant: "outlined"
                enabled: Backend.testerReport.length > 0
                onClicked: page.openReport()
            }

            MButton {
                id: applyButton
                text: "Применить лучшую"
                variant: "tonal"
                enabled: !page.running && Backend.testerBest.length > 0
                onClicked: Backend.applyBestStrategy(Backend.testerBest)
                KeyNavigation.left: startButton
            }
        }

        // Выбор стратегий: отдельное модальное окно, три колонки.
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.spaces.sm

            MButton {
                id: pickButton
                text: "Выбрать стратегии…"
                variant: "outlined"
                enabled: !page.running
                onClicked: picker.open()
            }

            Text {
                Layout.fillWidth: true
                text: "Стратегий: " + page.selectedCount + " из " + page.allStrategies.length
                    + (page.selectedCount === 0 ? " · выберите хотя бы одну" : "")
                color: Theme.colors.on_surface_variant
                font.pixelSize: Theme.typeSize("body_medium")
                elide: Text.ElideRight
            }
        }

        // Прогресс: фаза и номер стратегии, без лог-бокса.
        ColumnLayout {
            Layout.fillWidth: true
            spacing: Theme.spaces.sm

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 10
                radius: 5
                color: Theme.colors.surface_container_highest

                Rectangle {
                    width: parent.width * Math.max(0, Math.min(1, page.progressValue))
                    height: parent.height
                    radius: 5
                    color: Theme.colors.primary

                    Behavior on width {
                        NumberAnimation { duration: 180 }
                    }
                }
            }

            Text {
                id: progressLabel
                Layout.fillWidth: true
                text: page.statusText()
                color: Theme.colors.on_surface
                font.pixelSize: Theme.typeSize("body_large")
                elide: Text.ElideRight
            }

            Text {
                Layout.fillWidth: true
                visible: Backend.testerBest.length > 0 && !page.running
                text: "Лучшая стратегия: " + Backend.testerBest
                color: Theme.colors.primary
                font.pixelSize: Theme.typeSize("body_medium")
                elide: Text.ElideRight
            }
        }

        // Лог автоподбора: снизу, раскрывается по кнопке.
        MButton {
            Layout.alignment: Qt.AlignLeft
            text: (page.logOpen ? "▾  " : "▸  ") + "Лог автоподбора"
            variant: "text"
            onClicked: page.logOpen = !page.logOpen
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: page.logOpen
            visible: page.logOpen
            radius: Theme.radii.md
            color: Theme.colors.surface_container_low
            border.width: 1
            border.color: Theme.colors.outline_variant

            Flickable {
                id: logFlick
                anchors.fill: parent
                anchors.margins: Theme.spaces.md
                clip: true
                contentWidth: width
                contentHeight: logColumn.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                // Автопрокрутка только пока пользователь внизу: если он ушёл
                // вверх, новые строки не должны дёргать лог обратно вниз.
                property bool follow: true

                function atBottom() {
                    return contentY + height >= contentHeight - 4
                }

                onContentYChanged: follow = atBottom()
                onContentHeightChanged: {
                    if (follow) {
                        contentY = Math.max(0, contentHeight - height)
                    }
                }

                Column {
                    id: logColumn
                    width: logFlick.width
                    spacing: 2

                    Repeater {
                        model: Backend.testerLog

                        delegate: Text {
                            width: logColumn.width
                            text: modelData.text
                            color: page.kindColor(modelData.kind)
                            font.family: "monospace"
                            font.pixelSize: Theme.typeSize("body_small")
                            wrapMode: Text.WordWrap
                        }
                    }

                    Text {
                        visible: Backend.testerLog.length === 0
                        width: logColumn.width
                        text: "Лог появится после запуска автоподбора."
                        color: Theme.colors.on_surface_variant
                        font.pixelSize: Theme.typeSize("body_medium")
                        wrapMode: Text.WordWrap
                    }
                }
            }
        }

        // Пока лог свёрнут, свободную высоту забирает распорка — блоки стоят сверху.
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: !page.logOpen
            visible: !page.logOpen
        }
    }

    // Модальное окно выбора стратегий: Choose all / конкретные / начать подбор.
    Popup {
        id: picker
        parent: page
        anchors.centerIn: parent
        modal: true
        focus: true
        padding: Theme.spaces.lg
        width: Math.min(page.width - Theme.spaces.xl * 2, 1000)
        height: Math.min(implicitHeight, page.height - Theme.spaces.xl * 2)
        closePolicy: Popup.CloseOnEscape

        background: Rectangle {
            color: Theme.colors.surface_container_high
            radius: Theme.radii.lg
            border.width: 1
            border.color: Theme.colors.outline_variant
        }

        contentItem: ColumnLayout {
            spacing: Theme.spaces.md

            Text {
                text: "Стратегии для автоподбора"
                color: Theme.colors.on_surface
                font.pixelSize: Theme.typeSize("title_medium")
                font.weight: Font.Medium
                Layout.fillWidth: true
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.spaces.sm

                MButton {
                    text: "Выбрать все"
                    variant: "text"
                    onClicked: page.selectAll(true)
                }

                MButton {
                    text: "Снять все"
                    variant: "text"
                    onClicked: page.selectAll(false)
                }

                Text {
                    Layout.fillWidth: true
                    text: "Выбрано: " + page.selectedCount + " из " + page.allStrategies.length
                    color: Theme.colors.on_surface_variant
                    font.pixelSize: Theme.typeSize("body_medium")
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                }
            }

            ScrollView {
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(strategyGrid.implicitHeight + Theme.spaces.sm, 420)
                clip: true
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                Grid {
                    id: strategyGrid
                    width: picker.availableWidth
                    columns: page.columns
                    spacing: Theme.spaces.xs

                    Repeater {
                        model: page.orderedStrategies

                        delegate: MCheckBox {
                            width: (strategyGrid.width
                                - strategyGrid.spacing * (strategyGrid.columns - 1))
                                / strategyGrid.columns
                            text: modelData.name
                            checked: page.selected[modelData.name] === true
                            onClicked: page.toggle(modelData.name)
                        }
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.spaces.sm

                Item { Layout.fillWidth: true }

                MButton {
                    text: "Отмена"
                    variant: "text"
                    onClicked: picker.close()
                }

                MButton {
                    text: "Начать подбор"
                    variant: "filled"
                    enabled: page.selectedCount > 0
                    iconSource: "../icons/play.svg"
                    onClicked: {
                        picker.close()
                        page.start()
                    }
                }
            }
        }
    }

    Connections {
        target: Backend

        function onStrategiesChanged() {
            if (Object.keys(page.selected).length === 0) {
                page.selectAll(true)
            }
        }
    }
}
