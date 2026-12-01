# Правила проекта Zapret DPI Manager 2.0

## Сборка и релиз

- Сборка пакетов: `tools/build_release.sh` → `dist/Zapret_DPI_Manager.tar.gz` (полный пакет;
  в обоих архивах — `main.py`, `core/`, `qml/`, `qmlui/`; установщик ставит `pyside6`/`qt6-declarative`
  или распаковывает prebuilt-бандл) и `dist/zapret_updater.tar.gz` (автообновление, без `config.txt`
  и `files/lists/*_user.txt`); из `installer/install_zapret.sh` пересобирается `install_zapret.tar.gz`.
  В оба архива входит каталог `warp/` (скрипты и юнит WARP), сборка проверяет его состав.
- Prebuilt PySide6/Qt: `tools/build_vendor.sh` скачивает закреплённые abi3-колёса
  (`PySide6-Essentials` + `shiboken6`, `manylinux_2_34_x86_64`), собирает `dist/vendor/` и
  `dist/pyside6_vendor.tar.gz`. Бандл собирается **в CI** (workflow релиза) и публикуется
  ассетом релиза вместе с `SHA256SUMS`; версия PySide6 пинится в скрипте
  (`PYSIDE_VERSION`, по умолчанию 6.12.0).
- Версия хранится в `version.txt` (строка 1) и дублируется в `core/manager_config.py`
  (`current_version`) — менять синхронно. Строка 2 `version.txt` — URL архива обновления.
- Номер версии выбирает пользователь. Патч (`x.y.Z`) — исправления, в том числе установщика
  и способа поставки (prebuilt-бандл зависимостей); минор (`x.Y.0`) — только новый
  пользовательский функционал (новый экран, подсистема, возможность); мажор — по отдельному
  решению. Агент номер версии сам не выбирает.
- Релиз публикуется workflow `.github/workflows/release.yml` (тег `v*` или ручной запуск);
  тег обязан совпадать с `version.txt`. В релиз входят оба архива, `pyside6_vendor.tar.gz`
  и `SHA256SUMS`; без ассета бандла релиз не публикуется.

## Установщик и зависимости

- Все привилегированные команды — от root: в приложении `core/sudo_helper.run_sudo`
  (`sudo -S` с паролем из Qt-модалки; без провайдера — `sudo -A`), в
  `installer/install_zapret.sh` — `run_sudo` (`sudo -S` с паролем из установщика
  либо обычный `sudo`, если `sudo -n true` работает).
- Пароль администратора: в начале установки `prepare_sudo_credentials` проверяет
  `sudo -n true` (passwordless) и статус пароля (`passwd -S`: `P`/`NP`/`L`). При `NP`/`L`
  предлагает задать пароль (Zenity, иначе терминал — общий `ask_password`) и повторно
  проверяет sudo; если sudo отвечает «not in the sudoers file», показывает инструкцию,
  как выдать права (группа `wheel`/`sudo` и строка в `/etc/sudoers`). Значения паролей
  не логируются. Ранние шаги (zenity, PySide6, базовые зависимости) повторно пароль не
  спрашивают.
- Valve SteamOS (`ID=steamos` в `/etc/os-release`) держит `/usr` только для чтения, поэтому
  каждый путь установки пакетов в установщике идёт по контракту
  `steamos_unlock` → установка → `steamos_lock`: `install_zenity_if_needed`,
  `install_pyside6_if_needed`, `ensure_base_dependencies` и основной блок установки.
  На SteamOS перед установкой также снимаются устаревшие `db.lck`, выполняются
  `pacman-key --init`, `pacman-key --populate archlinux`, `pacman -Sy`.
- PySide6: приоритет — prebuilt-бандл (`pyside6_vendor.tar.gz` из релиза, с проверкой
  SHA256 и импорта; распаковывается в `~/Zapret_DPI_Manager/vendor`, `main.py` добавляет
  `vendor/` в `sys.path`). Если бандла нет или импорт не прошёл — пакет ОС
  (`pyside6 qt6-declarative` на Arch/SteamOS), при отсутствии пакета в репозитории или
  ошибке `pacman` — pip-фолбэк в `~/.local` (`PySide6-Essentials`, затем полный `PySide6`).
  Результат всегда проверяется импортом
  `PySide6.QtCore/QtGui/QtQml/QtQuick/QtQuickControls2`. Лог — `/tmp/zapret_install.log`.
  Обновление приложения каталог `vendor/` не заменяет (`core/manager_updater.exclude_from_update`).
- Стенд `tools/check_installer_steamos.sh` извлекает функции по маркерам
  `# >>> steamos helpers` и `# >>> pyside6 install helpers` — маркеры не переименовывать.

## Проверки перед коммитом

```bash
python3 -m compileall -q core ui tools main.py
bash -n zapret/system/starter.sh zapret/system/stopper.sh zapret/system/firewall.sh installer/install_zapret.sh
for f in warp/system/*.sh; do bash -n "$f"; done
python3 -I core/strategy_payloads.py .                # BIN из config/стратегии раскрываются starter.sh
bash tools/check_warp_scripts.sh                    # стенд скриптов WARP (в CI — через sudo)
python3 tools/validate_strategies.py --dry-run     # плейсхолдеры, формат, nfqws --dry-run
python3 tools/convert_flowseal_strategies.py --check
python3 tools/check_bbdpi_convert.py               # конвертер BB DPI (ciadpi) → nfqws + dry-run
python3 tools/check_github_fetch.py                # цепочка провайдеров core/github_fetch.py (без сети)
python3 tools/check_sudo_password.py               # стенд пароля sudo (fake sudo, без root/сети)
bash tools/check_installer_steamos.sh               # стенд установщика: unlock→install→lock, pip-фолбэк, vendor-бандл, пароль/права sudo
bash tools/check_starter.sh                          # стенд starter.sh: стратегия по умолчанию, --filter-*=*, заглушки nft/nfqws (без root)
bash -n tools/build_vendor.sh                       # синтаксис сборки prebuilt PySide6 (сеть нужна только при запуске)
ruff check core qmlui tools main.py                # конфиг в pyproject.toml
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python3 main.py --selftest  # дымовой тест QML-интерфейса (106 проверок)
```

CI (`.github/workflows/ci.yml`) выполняет те же шаги: ставит PySide6 и прогоняет QML-самопроверку
в offscreen; стенд WARP запускается через `sudo`, ему нужен `dev/net/tun` (`tools/warp_scripts_test/`).

## Оформление (Material 3 на Qt Quick)

- Интерфейс — QML (`qml/`) и мост `qmlui/`: `Theme.colors`, `Theme.spaces`, `Theme.radii`,
  `Theme.typeSize(...)` приходят из `qmlui/theme.py` (токены — `qmlui/tokens.py`);
  режим dark/light хранится в `utils/theme.txt`, переключается в меню настроек.
- Компоненты: `qml/components/` (MButton, Card, AppBar, Snackbar, MIcon, MCheckBox,
  MRadioButton, MSwitch, StrategyRow); навигация — одно окно + StackView, экраны в `qml/pages/`.
- Хардкод-цвета в QML запрещены: цвета берутся только из ролей темы.
- Отчёт тестера стратегий — экран `qml/pages/ReportPage.qml` (данные — `utils/reports/*.json`),
  в браузер ничего не открывается автоматически.

## Архитектура (кратко)

- `main.py` → QGuiApplication + `qmlui/app.py` (`Backend` из `qmlui/backend.py`) → `core/`
  → `config.txt` → `/opt/zapret/starter.sh` → `nfqws --qnum=200` + правила NFQUEUE.
  Ядро не зависит от GUI: диалоги и прогресс идут через `core/dialog_port.py` (Qt-версия не
  регистрирует порт — QML-экраны сообщают о результатах сами). Удаление Zapret — исключение
  по форме: `core/zapret_uninstaller.py` принимает колбэки `progress_fn`/`log_fn`/`show_info_fn`
  и `quit_on_success=False`, а экран `qml/pages/UninstallPage.qml` через `Backend.startUninstall()`
  показывает прогресс и журнал сам и закрывает программу после успеха (`Backend.quit()`).
  Так же устроены проверки системы: `core/dependency_checker.py`, `core/zapret_checker.py`,
  `core/file_checker.py` принимают те же колбэки и `progress_available` вместо Tk-`root`.
- Проверка системы вместо стартовых проверок Tk-версии: `Backend.checkSystem(notify)` только
  читает (`DependencyChecker.is_package_installed`, `ZapretChecker.is_zapret_installed`,
  `ZapretFileChecker.check_files`), экран `qml/pages/SystemCheckPage.qml` открывается с
  `qml/pages/InfoPage.qml`; при проблемах после старта показывается уведомление
  `systemCheckOverlay`. Ничего не устанавливается само: `Backend.repairSystem()` (кнопка
  «Исправить») ставит зависимости, файлы и zapret через sudo (в GUI пароль
  спрашивает Qt-модалка).
- GameFilter включается только после предупреждения `warningDialog` в
  `qml/pages/GameFilterPage.qml` (тексты Tk-версии про Steam Deck); выключение — сразу.
- Служба: `/etc/systemd/system/zapret.service`, `Type=oneshot`, `RemainAfterExit=yes`,
  `ExecStart=/bin/bash /opt/zapret/starter.sh`, `ExecStop=/bin/bash /opt/zapret/stopper.sh`.
- Стратегия по умолчанию `General`: `starter.sh` собирает правила функцией `collect_args`
  (`config.txt`), и если файл пуст (свежая установка — в архиве лежит пустой `config.txt`),
  берёт `files/strategy/General` и пишет в журнал `применяю стратегию по умолчанию: General`.
  Имя обязано совпадать в `zapret/system/starter.sh` (`DEFAULT_STRATEGY_NAME`) и
  `core/strategy_data.py` (`DEFAULT_STRATEGY_NAME`), это проверяет `tools/validate_strategies.py`;
  при первом запуске окна `core.strategy_data.ensure_default_strategy()` записывает `General`
  в `config.txt` и `utils/name_strategy.txt`, чтобы интерфейс показывал работающую стратегию.
- `--filter-tcp=*` / `--filter-udp=*` (варианты конструктора стратегий) — «все порты»:
  правило NFQUEUE создаётся без `dport`/`sport` (nftables) и без `-m multiport` (iptables).
- FWTYPE — единый источник истины `core/platform_info.detect_fwtype()` (nft → `nftables`,
  иначе `iptables`). Правила живут в собственной цепочке `ZAPRET` / таблице `inet zapret`,
  чужие правила (Docker/VPN/firewalld) не трогаются. Правила вынесены в
  `zapret/system/firewall.sh` (`zapret_fw_apply/cleanup/cleanup_other/verify`), его
  подключают `starter.sh` и `stopper.sh`; порты нормализуются под бэкенд (iptables `:`,
  nft `-`). Явный выбор пользователя — `/opt/zapret/FWTYPE.user`: starter проверяет
  совпадение с `FWTYPE` (расхождение = отказ), а старую установку `iptables` без
  `FWTYPE.user` переводит на nftables. Управление — `core/firewall_settings.py`
  (`read_state`, транзакционный `apply` с откатом, маркер `/run/zapret/firewall-backend`)
  и экран `qml/pages/FirewallPage.qml`; обновление и установщик сохраняют `FWTYPE.user`.
- Защита запуска: `core/strategy_payloads.py` проверяет обязательные BIN из `config.txt`
  (или стратегии по умолчанию) до остановки службы и правки фаервола — и в GUI
  (`applyStrategy`), и в тестере (preflight), и в `starter.sh` (`python3 -I … --list`).
  `starter.sh` при уже работающем nfqws выходит с ошибкой (а не «успешно»), включает
  `net.netfilter.nf_conntrack_acct=1`, игнорирует `#`-строки и CRLF в config.txt и
  снимает правила при провале запуска.
- IPSet: `core/ipset_runtime.py` собирает merged-списки в `/run/zapret-ipset/<uid-hash>`,
  `starter.sh` подставляет эти пути, поэтому nfqws перечитывает диапазоны сам —
  сохранение из интерфейса применяется без перезапуска службы.
- GameFilter: режим в `utils/gamefilter.mode`, порты — `utils/gamefilter.ports.json`
  (`core/game_filter_settings.py`); без своих портов `core/game_filter_ports.py` отдаёт
  `1024-65535` для выбранных протоколов. Экран `qml/pages/GameFilterPage.qml` —
  «без указания портов / с указанием портов».
- Манифест поставки `core/runtime_resources.py` (обязательные и сохраняемые файлы) —
  единый источник для `core/file_checker.py`, `tools/build_release.sh` и CI; бэкап
  установленного менеджера перед обновлением и откат — `core/update_backup.py`.
- WARP (usque) — независимая от zapret подсистема: `core/warp_manager.py` + `warp/system/*.sh`
  (приложение и установщик ставят их в `/opt/warp`, юнит `/etc/systemd/system/warp.service`),
  состояние — `utils/warp.txt` (enabled/mode/transport/sni/iface/mtu/dns/help_tunnel/lists),
  правила для внешнего трафика туннеля — `utils/warp_rules.txt`, endpoint'ы —
  `files/lists/ipset-warp.txt` (плейсхолдер `{ipset_warp}`). Движок usque (MIT) скачивается
  из GitHub-релизов с проверкой SHA256 уже приложением, аккаунт Cloudflare регистрируется
  только после явного согласия с ToS. `zapret/system/starter.sh` исключает интерфейс туннеля
  из NFQUEUE и либо возвращает endpoint'ы из цепочки (`help_tunnel=0`), либо ставит профили
  WARP перед правилами пользователя (`help_tunnel=1`). `warp_start.sh` после подключения
  сам проверяет, что данные через туннель идут, и иначе снимает маршруты и DNS (полный
  туннель без самопроверки оставлял бы машину без интернета). Порядок включения: zapret
  приводится в рабочее состояние ДО подъёма туннеля, иначе рукопожатие MASQUE ломается.
  Регистрация аккаунта Cloudflare идёт на `api.cloudflareclient.com` и на канале с
  блокировками проходит только при активном zapret — окно WARP об этом предупреждает.
  Обслуживание: `WarpManager.update_usque()` (окно «Обновить Zapret» → «Обновить движок WARP»,
  бэкап движка и атомарная замена), `emergency_cleanup()` (снимает службу, правила 10000-12999,
  таблицу 100, интерфейсы, DNS и выключает WARP) и `uninstall()` (юнит, `/opt/warp` с аккаунтом,
  `utils/warp.txt` и `utils/warp_rules.txt`); кнопки — в карточке «Обслуживание» окна WARP,
  удаление также встроено в общий удалятор `core/zapret_uninstaller.py`. Скрипты в `/opt/warp`
  обновляются при включении WARP, если разошлись с поставкой (`runtime_outdated()`): обновление
  приложения каталог `/opt` не трогает.

- Все привилегированные команды — только через `core/sudo_helper.run_sudo`. В
  приложении пароль спрашивает Qt-модалка `qml/components/SudoPasswordDialog.qml`
  (провайдер — `qmlui/backend.py`): пароль идёт sudo через stdin (`sudo -S`), живёт
  только на одно привилегированное действие. Без галочки «Запомнить» следующее
  действие спрашивает снова; с галочкой — файл 0600
  `~/.cache/zapret_dpi_manager/sudo.cred` и вопросов больше нет. Без провайдера
  (CLI) остаётся `sudo -A` + `core/askpass.py`; zenity в установщике не меняется.
- Плейсхолдеры `{...}` в `config.txt` раскрывает `zapret/system/starter.sh`; набор
  поддерживаемых плейсхолдеров проверяет `tools/validate_strategies.py`.
- Логи ошибок: `~/.local/state/zapret_dpi_manager/error.log` (0600, ротация).
- Скачивание всех raw-файлов GitHub идёт через `core/github_fetch.py` (raw → api.github.com →
  codeload-архив → зеркало jsDelivr/`ZAPRET_GH_MIRROR` → кэш `~/.cache/zapret_dpi_manager/gh_cache`),
  потому что `raw.githubusercontent.com` в РФ периодически недоступен; прямые `urlopen(raw-URL)`
  в новом коде не добавлять.
- Обновление по частям без полного обновления приложения (окно «Обновить Zapret», три
  кнопки — приложение / стратегии / движок): `core/strategies_updater.py` (стратегии и
  payload'ы из Flowseal) и `core/engine_updater.py` (движок nfqws v72.13 из закреплённого коммита апстрима, sha в `PINNED_SHA`).
  Конвертация `.bat` → файл стратегии живёт в `core/flowseal_convert.py` (в релиз попадает
  только `core/`, поэтому `tools/convert_flowseal_strategies.py` — тонкая обёртка для CI).
  Источник стратегий **закреплён** на коммите Flowseal `cf018db` (2026-11-21,
  `FLOWSEAL_COMPAT_COMMIT`) — последнем, где `.bat` собраны для `winws.exe`. С 2026-11-22
  Flowseal перешёл на `winws2` + Lua (zapret2: `--lua-init`, `--lua-desync`, `--template`,
  `--blob`), такие стратегии nfqws не понимает и обновление их пропускает с пояснением.
  Версия стратегий — SHA этого коммита в `utils/strategies_version.txt`; бэкапы перед
  записью — в `~/.cache/zapret_dpi_manager/`. Новые стратегии Flowseal (ALT14, YouTube WS/
  WS2, FAKE TLS AUTO ALT4) в поставку не входят: они существуют только в winws2-формате.
- Источник движка nfqws — **v72.13** (код bol-van, коммит `87e0586` = тег `v72.13`), сборки
  из закреплённого коммита апстрима `1121932` (`.../1121932/zapret/bins/<arch>/nfqws`).
  Бандл `zapret/bins/` держим байт-в-байт равным источнику; sha закреплены в
  `core/engine_updater.PINNED_SHA` (x86 `24519298…`, x86_64 `f3461596…`, arm `a6281e65…`,
  arm64 `75fc3d63…`) и проверяются перед установкой — подмена файла или смена источника
  без обновления sha не пройдёт. Прежний провайдер `ImMALWARE/zapret-linux-easy` отдавал
  v72.12 и больше не используется. Обновление версии движка = новый коммит-источник +
  новые `PINNED_SHA` + пересборка архивов; своей сборкой бандл не подменяем.
- Снапшот `tools/flowseal_src/*.bat` и стратегии `files/strategy/General*` обновляются только
  вместе: скопировать свежие `.bat` из апстрима Flowseal, затем
  `tools/convert_flowseal_strategies.py --write` (иначе шаг CI `--check` расходится).
- Стратегии из BB DPI (движок ciadpi, hufrea/byedpi): `core/bbdpi_convert.py` переводит
  строку ciadpi в аргументы nfqws, экран `qml/pages/BbdpiPage.qml` открывается
  из «Сменить стратегию» → «Стратегия из BB DPI». Результат проверяется `nfqws --dry-run`
  и сохраняется в `files/strategy/` с записью в `config.txt`. Опции без аналога в nfqws
  (`-o/-q/-r/-A/-a/-m/-Y/-T/-L/-u/-y`) не переносятся — окно предупреждает о них перед
  применением. Проверка конвертера — `tools/check_bbdpi_convert.py` (шаг CI).
- Дополнительный источник — стратегии zapret из goodbyeDPI-UI (Storik4pro/goodbyeDPI-UI-configs,
  Apache-2.0, движок winws 72.13): `core/goodbyedpi_ui.py` переводит JSON `custom_parameters`
  в строки nfqws (убирает `--wf-*`/`--comment`, маппит файлы на плейсхолдеры, добавляет
  `*_user`-пары и Telegram-правила). Импорт — `tools/import_goodbyedpi_ui.py --write|--check`,
  исходники избранных стратегий — `tools/goodbyedpiui_src/*.json`; проверка в CI — `--check`.
  Импортированы стратегии с механиками, которых нет у Flowseal: 1 (udplen/tamper),
  3 (dup/ipfrag2), 12/14/18 (fake-tls-mod rndsni/padencap), 17 (WireGuard/ipset-ip/
  dpi-desync-start), 22/23/25 (autottl, свой TLS ClientHello) — файлы `files/strategy/GdpiUI_*`.
  Для них добавлены payload'ы `files/bin/{quic_6,quic_7,tls_clienthello_5,tls_clienthello_11,
  http_fake_MS,tls_clienthello_max_ru_ui}.bin` и плейсхолдеры `{quic6}`, `{quic7}`, `{tls5}`,
  `{tls11}`, `{httpfake_ms}`, `{tlsmaxui}` в `zapret/system/starter.sh`.
- Обход Telegram: `core/flowseal_convert.manager_extra_rules()` добавляет каждой стратегии
  три правила — TCP по hostlist `{list_telegram}` (веб-версия, `t.me`, API), TCP по ipset
  `{ipset_telegram}` (Telegram Desktop ходит на дата-центры MTProto без SNI, hostlist его
  не поймает) и UDP-звонки (`--filter-l7=stun`). hostlist и ipset в nfqws — разные группы
  фильтров и объединяются по AND (bol-van/zapret#2084), поэтому это отдельные правила.
  Плейсхолдер `{telegram}` (конструктор стратегий) ведёт на Telegram-список.
  Цели Telegram — в `utils/test_targets.txt` (критические: `TelegramWeb`, `TelegramAPI`),
  тестер оценивает их как третий сервис рядом с YouTube/Discord. В окне hostlist — галочки
  «Telegram» (домены в `list-telegram_user.txt`) и «Обход Telegram (TCP + звонки)»
  (добавляет/убирает Telegram-строки в `config.txt`); в окне IPSet — вкладка
  «Диапазоны Telegram» (`ipset-telegram_user.txt`); в «Проверке соединения» — блок Telegram.

## Данные

- `files/strategy/` — готовые стратегии (по строке на правило, `--new` в конце строки).
- `files/lists/` — домены/IP; `*_user.txt` — пользовательские, обновление их не перезаписывает.
  Telegram: `list-telegram.txt` (домены) и `ipset-telegram.txt` (официальные CIDR IPv4+IPv6);
  пользовательские дополнения — `list-telegram_user.txt` и `ipset-telegram_user.txt`;
  подставляются плейсхолдерами `{list_telegram}`, `{list_telegram_user}`, `{ipset_telegram}`,
  `{ipset_telegram_user}` (сливаются base+user, как остальные пары).
- `files/bin/` — payload-бинарники; `zapret/bins/<arch>/nfqws` — движок (исполняемый бит обязателен).
- `files/lists/ipset-warp.txt` — endpoint'ы Cloudflare WARP для правил `help_tunnel`; файл
  обновляет окно WARP (`core.warp_manager.write_ipset`) при регистрации аккаунта.
- `core/strategy_data.py` (`STRATEGY_OPTIONS`) — варианты конструктора стратегии;
  `core/game_presets.py` (`GAME_PRESETS`) — игровые пресеты.
- `tools/flowseal_src/*.bat` — исходники стратегий из Flowseal/zapret-discord-youtube
  (версионируются, чтобы `tools/convert_flowseal_strategies.py --check` работал в CI,
  где локального `.dsh/` нет); `--src` переопределяет каталог.
