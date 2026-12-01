"""Манифест поставки: что обязано быть в установленном менеджере.

Единый источник истины для ``core/file_checker.py``, ``tools/build_release.sh``
и CI. Раньше список «обязательных файлов» жил в двух местах и расходился
(min_files_in_dir требовал 58 бинарников там, где их было 9), из-за чего
проверка целостности бесконечно предлагала «восстановить файлы».

Здесь только имена относительно каталога установки (~/Zapret_DPI_Manager).
Пользовательские данные (``*_user.txt``, выбор стратегии, отчёты, пресеты)
в обязательные не входят: они создаются при работе и обновлением не
перезаписываются (PRESERVED_UPDATE_FILES).
"""

from __future__ import annotations

# Обязательные файлы приложения: ядро, QML-интерфейс, данные, скрипты службы.
REQUIRED_APP_FILES = (
    "main.py",
    "config.txt",
    # --- ядро -------------------------------------------------------------
    "core/app_logging.py",
    "core/askpass.py",
    "core/bbdpi_convert.py",
    "core/dependency_checker.py",
    "core/dialog_port.py",
    "core/engine_updater.py",
    "core/file_checker.py",
    "core/firewall_settings.py",
    "core/flowseal_convert.py",
    "core/game_filter_ports.py",
    "core/game_filter_settings.py",
    "core/game_presets.py",
    "core/github_fetch.py",
    "core/github_release.py",
    "core/goodbyedpi_ui.py",
    "core/ipset_runtime.py",
    "core/manager_config.py",
    "core/manager_updater.py",
    "core/runtime_resources.py",
    "core/platform_info.py",
    "core/service_data.py",
    "core/service_manager.py",
    "core/strategies_updater.py",
    "core/strategy_data.py",
    "core/strategy_payloads.py",
    "core/strategy_tester.py",
    "core/sudo_helper.py",
    "core/test_probe.py",
    "core/update_backup.py",
    "core/updater_base.py",
    "core/warp_manager.py",
    "core/zapret_checker.py",
    "core/zapret_uninstaller.py",
    "core/zapret_updater.py",
    # --- Qt Quick ---------------------------------------------------------
    "qml/main.qml",
    "qml/components/AppBar.qml",
    "qml/components/Card.qml",
    "qml/components/MButton.qml",
    "qml/components/MCheckBox.qml",
    "qml/components/MIcon.qml",
    "qml/components/MRadioButton.qml",
    "qml/components/MSwitch.qml",
    "qml/components/Snackbar.qml",
    "qml/components/StrategyRow.qml",
    "qml/components/SudoPasswordDialog.qml",
    "qml/pages/BbdpiPage.qml",
    "qml/pages/ConnectionCheckPage.qml",
    "qml/pages/CustomStrategyPage.qml",
    "qml/pages/DnsPage.qml",
    "qml/pages/FirewallPage.qml",
    "qml/pages/GameFilterPage.qml",
    "qml/pages/HostlistPage.qml",
    "qml/pages/InfoPage.qml",
    "qml/pages/IpsetPage.qml",
    "qml/pages/MainPage.qml",
    "qml/pages/ReportPage.qml",
    "qml/pages/StrategyPage.qml",
    "qml/pages/SystemCheckPage.qml",
    "qml/pages/TesterPage.qml",
    "qml/pages/UninstallPage.qml",
    "qml/pages/UnlockPage.qml",
    "qml/pages/UpdatePage.qml",
    "qml/pages/WarpPage.qml",
    "qmlui/__init__.py",
    "qmlui/app.py",
    "qmlui/backend.py",
    "qmlui/theme.py",
    "qmlui/tokens.py",
    # --- данные -----------------------------------------------------------
    "ico/zapret.png",
    "utils/chosen_strategies.txt",
    "files/strategy/General",
    "files/bin/ACTIVE_DISCORD_UDP.bin",
    "files/bin/ACTIVE_GAME_UDP.bin",
    "files/bin/quic_initial_www_google_com.bin",
    "files/bin/tls_clienthello_www_google_com.bin",
    "files/bin/tls_clienthello_4pda_to.bin",
    "files/bin/stun.bin",
    "files/bin/stun2.bin",
    "files/lists/gw.txt",
    "files/lists/ipset-all.txt",
    "files/lists/ipset-exclude.txt",
    "files/lists/ipset-telegram.txt",
    "files/lists/ipset-warp.txt",
    "files/lists/list-exclude.txt",
    "files/lists/list-general.txt",
    "files/lists/list-google.txt",
    "files/lists/list-telegram.txt",
    "files/lists/other.txt",
    # --- скрипты службы и WARP -------------------------------------------
    "zapret/system/FWTYPE",
    "zapret/system/starter.sh",
    "zapret/system/stopper.sh",
    "zapret/system/firewall.sh",
    "zapret/system/zapret.service",
    "warp/system/warp.service",
    "warp/system/warp_down.sh",
    "warp/system/warp_start.sh",
    "warp/system/warp_stop.sh",
    "warp/system/warp_up.sh",
)

# Файлы, которые обновление приложения не перезаписывает (состояние пользователя).
PRESERVED_UPDATE_FILES = (
    "config.txt",
    "utils/chosen_strategies.txt",
    "utils/name_strategy.txt",
    "utils/working_strategies.txt",
    "utils/theme.txt",
    "utils/warp.txt",
    "utils/warp_rules.txt",
    "utils/gamefilter.enable",
    "utils/gamefilter.mode",
    "utils/gamefilter.ports.json",
    "utils/for games/ipset-all_fallguys.txt",
    "utils/for games/ipset-all_roblox.txt",
    "utils/for games/list-general_fallguys.txt",
    "utils/for games/list-general_roblox.txt",
    "files/lists/ipset-all_user.txt",
    "files/lists/ipset-exclude_user.txt",
    "files/lists/list-exclude_user.txt",
    "files/lists/list-general_user.txt",
    "files/lists/ipset-telegram_user.txt",
    "files/lists/list-telegram_user.txt",
    "files/lists/ipset-warp_user.txt",
)

# Пользовательские данные, которые сохраняются при обновлении, но не обязаны
# существовать на свежей установке.
USER_STATE_DIRS = (
    "utils/reports",
    "vendor",
)

# Минимальный набор полей каталогов (для проверки «каталог на месте»).
REQUIRED_DIRS = (
    "core",
    "qml/pages",
    "qml/components",
    "qmlui",
    "files/strategy",
    "files/bin",
    "files/lists",
    "ico",
    "utils",
    "zapret/system",
    "warp/system",
)
