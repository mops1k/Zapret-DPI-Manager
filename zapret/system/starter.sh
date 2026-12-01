#!/bin/bash
# Строгий режим: ошибка конфигурации или правил не должна давать «работающую» службу.
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
  echo "Please run as root"
  exit 1
fi

# Определяем пользователя, который установил Zapret DPI Manager
DETECTED_USER=""
CURRENT_HOME=""

# Способ 1: Используем SUDO_USER (если скрипт запущен через sudo)
if [ -n "${SUDO_USER:-}" ]; then
    DETECTED_USER="$SUDO_USER"
    CURRENT_HOME=$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6 || true)
fi

# Способ 2: Проверяем наличие конфигурации у текущего пользователя сессии
if [ -z "$DETECTED_USER" ] || [ ! -f "$CURRENT_HOME/Zapret_DPI_Manager/config.txt" ]; then
    # Пробуем определить реального пользователя
    REAL_USER=$(logname 2>/dev/null || echo "")
    if [ -n "$REAL_USER" ] && [ "$REAL_USER" != "root" ]; then
        home=$(getent passwd "$REAL_USER" 2>/dev/null | cut -d: -f6 || true)
        if [ -n "$home" ] && [ -f "$home/Zapret_DPI_Manager/config.txt" ]; then
            DETECTED_USER="$REAL_USER"
            CURRENT_HOME="$home"
        fi
    fi
fi

# Способ 3: Ищем любого пользователя с установленной программой
if [ -z "$DETECTED_USER" ] || [ ! -f "$CURRENT_HOME/Zapret_DPI_Manager/config.txt" ]; then
    # Ищем пользователей с домашней директорией, где есть config.txt
    while IFS=: read -r username _ uid _ _ home _; do
        # Пропускаем системных пользователей
        if [ "$uid" -ge 1000 ] || [ "$username" = "deck" ]; then
            if [ -n "$home" ] && [ -f "$home/Zapret_DPI_Manager/config.txt" ]; then
                DETECTED_USER="$username"
                CURRENT_HOME="$home"
                echo "Found Zapret installation for user: $username"
                break
            fi
        fi
    done < /etc/passwd
fi

# Способ 4: Используем первого не-root пользователя с home директорией
if [ -z "$DETECTED_USER" ] || [ ! -f "$CURRENT_HOME/Zapret_DPI_Manager/config.txt" ]; then
    # Находим первого не-root пользователя
    while IFS=: read -r username _ uid _ _ home _; do
        if [ "$uid" -ge 1000 ] && [ "$username" != "nobody" ] && [ -n "$home" ]; then
            DETECTED_USER="$username"
            CURRENT_HOME="$home"
            echo "Using user: $username (first non-root user found)"
            break
        fi
    done < /etc/passwd
fi

# Проверяем, что нашли пользователя
if [ -z "$DETECTED_USER" ] || [ -z "$CURRENT_HOME" ]; then
    echo "Error: Cannot determine user for Zapret DPI Manager"
    echo "Please ensure the program is installed for a non-root user"
    exit 1
fi

# Проверяем наличие конфигурационного файла. Его отсутствие — это «стратегия не
# выбрана», а не повод не запускать службу: ниже применяется стратегия по
# умолчанию (поэтому служба поднимается и на свежей установке).
CONFIG_FILE="$CURRENT_HOME/Zapret_DPI_Manager/config.txt"
DEFAULT_STRATEGY_NAME="General"
DEFAULT_STRATEGY_FILE="$CURRENT_HOME/Zapret_DPI_Manager/files/strategy/$DEFAULT_STRATEGY_NAME"
if [ ! -f "$CONFIG_FILE" ]; then
    echo "Warning: файл настроек не найден: $CONFIG_FILE"
    echo "Warning: будет применена стратегия по умолчанию: $DEFAULT_STRATEGY_NAME"
fi

echo "Using Zapret DPI Manager installation for user: $DETECTED_USER"
echo "Home directory: $CURRENT_HOME"
echo "Config file: $CONFIG_FILE"

# Проверка BIN до остановки службы/правки фаервола: битый фейк — это отказ
# запуска с понятным сообщением, а не «мёртвая» служба с потерянными правилами.
PAYLOAD_CHECKER="$CURRENT_HOME/Zapret_DPI_Manager/core/strategy_payloads.py"
REQUIRED_PAYLOADS=""
if [ -f "$PAYLOAD_CHECKER" ]; then
    if ! REQUIRED_PAYLOADS=$(python3 -I "$PAYLOAD_CHECKER" "$CURRENT_HOME/Zapret_DPI_Manager" --list); then
        echo "Error: проверка обязательных BIN не пройдена; nfqws не запущен." >&2
        exit 1
    fi
else
    echo "Warning: core/strategy_payloads.py не найден — проверка BIN пропущена." >&2
fi

if pidof /opt/zapret/nfqws > /dev/null 2>&1; then
    # Повторный запуск при живом nfqws стирает правила и оставляет старый
    # процесс: лучше явная ошибка, чем «работающая» служба без обхода.
    echo "Error: nfqws уже запущен; повторный запуск изменит правила. Используйте restart." >&2
    exit 1
fi

FWTYPE_FILE="/opt/zapret/FWTYPE"
FWTYPE_USER_FILE="/opt/zapret/FWTYPE.user"
if [ -f "$FWTYPE_FILE" ]; then
    content=$(cat "$FWTYPE_FILE")
    if [ "$content" = "iptables" ]; then
        FWTYPE=iptables
    elif [ "$content" = "nftables" ]; then
        FWTYPE=nftables
    else
        echo "Error: invalid value in file FWTYPE."
        exit 1
    fi
    # Явный выбор пользователя (FWTYPE.user) должен совпадать с действующим:
    # расхождение означает рассинхронизацию настроек, а не повод гадать.
    if [ -e "$FWTYPE_USER_FILE" ]; then
        user_fwtype=$(cat "$FWTYPE_USER_FILE" 2>/dev/null | tr -d ' \t\r\n' || true)
        if [ "$user_fwtype" != "$FWTYPE" ]; then
            echo "Error: FWTYPE.user ($user_fwtype) не совпадает с FWTYPE ($FWTYPE)." >&2
            exit 1
        fi
    elif [ "$FWTYPE" = "iptables" ] && command -v nft >/dev/null 2>&1; then
        # Старая установка без явного выбора: переводим умолчание на nftables.
        fwtype_tmp=$(mktemp "$(dirname "$FWTYPE_FILE")/.FWTYPE.XXXXXX") || exit 1
        if printf 'nftables\n' > "$fwtype_tmp" && chmod 644 "$fwtype_tmp" &&
           mv -f "$fwtype_tmp" "$FWTYPE_FILE"; then
            FWTYPE=nftables
            echo "Migrated the default firewall to nftables."
        else
            rm -f "$fwtype_tmp"
            echo "Warning: не удалось перевести FWTYPE на nftables, используется iptables." >&2
        fi
    fi
    echo "FWTYPE=$FWTYPE"
else
    echo "Error: File /opt/zapret/FWTYPE not found."
    exit 1
fi

# СОЗДАЕМ ВРЕМЕННУЮ ДИРЕКТОРИЮ ДЛЯ ФАЙЛОВ
TEMP_DIR=$(mktemp -d)
echo "Using temp directory: $TEMP_DIR"

# КОПИРУЕМ ВСЕ НЕОБХОДИМЫЕ ФАЙЛЫ
echo "Copying files to temp directory..."
cp -f "$CURRENT_HOME/Zapret_DPI_Manager/files/lists/"* "$TEMP_DIR/" 2>/dev/null || true
cp -f "$CURRENT_HOME/Zapret_DPI_Manager/files/bin/"* "$TEMP_DIR/" 2>/dev/null || true

# Обязательные BIN копируем явно: сбой массового cp из-за постороннего файла
# не должен оставить nfqws без фейка.
while IFS= read -r payload; do
    [ -n "$payload" ] || continue
    if [ -L "$payload" ] || [ ! -f "$payload" ] || [ ! -s "$payload" ] || [ ! -r "$payload" ]; then
        echo "Error: недопустимый обязательный BIN: $payload; nfqws не запущен." >&2
        rm -rf "$TEMP_DIR"
        exit 1
    fi
    if ! cp -f -- "$payload" "$TEMP_DIR/$(basename "$payload")"; then
        echo "Error: не удалось скопировать обязательный BIN: $payload" >&2
        rm -rf "$TEMP_DIR"
        exit 1
    fi
done <<< "$REQUIRED_PAYLOADS"

# ОБЪЕДИНЯЕМ ОСНОВНЫЕ И USER-СПИСКИ В ОДИН ФАЙЛ
# Это исключает зависимость от порядка повторяющихся --hostlist/--hostlist-exclude/--ipset-exclude.
merge_unique_lists() {
    local out_file="$1"
    shift
    local inputs=("$@")

    : > "$out_file"
    local existing=()
    for file in "${inputs[@]}"; do
        [ -f "$file" ] || continue
        existing+=("$file")
    done

    if [ "${#existing[@]}" -gt 0 ]; then
        awk '
            {
                sub(/\r$/, "");
                if (!seen[$0]++) print $0
            }
        ' "${existing[@]}" > "$out_file"
    fi
}

merge_unique_lists \
    "$TEMP_DIR/list-general_merged.txt" \
    "$TEMP_DIR/list-general.txt" \
    "$TEMP_DIR/list-general_user.txt"
merge_unique_lists \
    "$TEMP_DIR/list-exclude_merged.txt" \
    "$TEMP_DIR/list-exclude.txt" \
    "$TEMP_DIR/list-exclude_user.txt"
merge_unique_lists \
    "$TEMP_DIR/ipset-exclude_merged.txt" \
    "$TEMP_DIR/ipset-exclude.txt" \
    "$TEMP_DIR/ipset-exclude_user.txt"
merge_unique_lists \
    "$TEMP_DIR/ipset-all_merged.txt" \
    "$TEMP_DIR/ipset-all.txt" \
    "$TEMP_DIR/ipset-all_user.txt"
merge_unique_lists \
    "$TEMP_DIR/list-telegram_merged.txt" \
    "$TEMP_DIR/list-telegram.txt" \
    "$TEMP_DIR/list-telegram_user.txt"
merge_unique_lists \
    "$TEMP_DIR/ipset-telegram_merged.txt" \
    "$TEMP_DIR/ipset-telegram.txt" \
    "$TEMP_DIR/ipset-telegram_user.txt"

# ПРОВЕРЯЕМ НАЛИЧИЕ ФАЙЛА gamefilter.enable В ИСХОДНОЙ ПАПКЕ
GAME_FILTER_TCP_VALUE="12"  # значение по умолчанию для TCP
GAME_FILTER_UDP_VALUE="12"  # значение по умолчанию для UDP
GAME_FILTER_FILE="$CURRENT_HOME/Zapret_DPI_Manager/utils/gamefilter.enable"
GAME_FILTER_MODE_FILE="$CURRENT_HOME/Zapret_DPI_Manager/utils/gamefilter.mode"
GAME_FILTER_MODE="both"
if [ -f "$GAME_FILTER_MODE_FILE" ]; then
    GAME_FILTER_MODE=$(head -n 1 "$GAME_FILTER_MODE_FILE" | tr -d '\r\n' | tr '[:upper:]' '[:lower:]' || true)
fi
if [ "$GAME_FILTER_MODE" != "tcp" ] && [ "$GAME_FILTER_MODE" != "udp" ] && [ "$GAME_FILTER_MODE" != "both" ]; then
    GAME_FILTER_MODE="both"
fi

if [ -f "$GAME_FILTER_FILE" ]; then
    echo "Game filter enabled (mode: $GAME_FILTER_MODE)."
    GAME_FILTER_HELPER="$CURRENT_HOME/Zapret_DPI_Manager/core/game_filter_ports.py"
    if [ -f "$GAME_FILTER_HELPER" ]; then
        # Пользовательские порты (utils/gamefilter.ports.json) или 1024-65535.
        if ! GAME_FILTER_VALUES=$(python3 -I "$GAME_FILTER_HELPER" "$CURRENT_HOME/Zapret_DPI_Manager"); then
            echo "Error: некорректные порты GameFilter; nfqws не запущен." >&2
            exit 1
        fi
        GAME_FILTER_TCP_VALUE="${GAME_FILTER_VALUES%%$'\n'*}"
        GAME_FILTER_UDP_VALUE="${GAME_FILTER_VALUES#*$'\n'}"
    else
        # Старый менеджер без helper: весь диапазон по выбранному режиму.
        echo "Warning: game_filter_ports.py не найден — использую 1024-65535." >&2
        if [ "$GAME_FILTER_MODE" != "udp" ]; then
            GAME_FILTER_TCP_VALUE="1024-65535"
        fi
        if [ "$GAME_FILTER_MODE" != "tcp" ]; then
            GAME_FILTER_UDP_VALUE="1024-65535"
        fi
    fi
else
    echo "Game filter enabled file not found. Using default value 12."
fi

# ДАЕМ ПРАВА НА ЧТЕНИЕ
chmod -R a+r "$TEMP_DIR"

# --- WARP (usque) ---------------------------------------------------------
# WARP должен работать одновременно с zapret, поэтому:
#   * интерфейс туннеля исключаем из NFQUEUE: трафик ВНУТРИ туннеля десинку не
#     поддаётся (он уже зашифрован туннелем) и только мешает его работе;
#   * endpoint'ы туннеля (трафик НАРУЖУ туннеля) исключаем из NFQUEUE, если
#     «лечение через zapret» выключено; если включено — для них добавляются
#     профили nfqws перед правилами пользователя (utils/warp_rules.txt).
WARP_ENABLED=0
WARP_IFACE="warp0"
WARP_HELP="0"
WARP_STATE_FILE="$CURRENT_HOME/Zapret_DPI_Manager/utils/warp.txt"
WARP_RULES_FILE="$CURRENT_HOME/Zapret_DPI_Manager/utils/warp_rules.txt"
if [ -f "$WARP_STATE_FILE" ]; then
    while IFS='=' read -r key value || [ -n "$key" ]; do
        value="${value%$'\r'}"
        case "$key" in
            enabled) WARP_ENABLED="$value" ;;
            iface) WARP_IFACE="$value" ;;
            help_tunnel) WARP_HELP="$value" ;;
        esac
    done < "$WARP_STATE_FILE"
fi
case "$WARP_ENABLED" in 1) ;; *) WARP_ENABLED=0 ;; esac
case "$WARP_HELP" in 1) ;; *) WARP_HELP=0 ;; esac
if ! [[ "$WARP_IFACE" =~ ^[A-Za-z0-9_.-]{1,15}$ ]]; then
    echo "Warning: WARP: недопустимое имя интерфейса '$WARP_IFACE' — исключение по интерфейсу отключено." >&2
    WARP_IFACE=""
fi
if [ "$WARP_ENABLED" = "1" ]; then
    echo "WARP: включён (интерфейс ${WARP_IFACE:-не задан}, лечение через zapret: $WARP_HELP)"
fi

# Условия исключения интерфейса туннеля для nftables (пустое имя — без условия).
WARP_IFACE_NFT_OUT=""
WARP_IFACE_NFT_IN=""
if [ -n "$WARP_IFACE" ]; then
    WARP_IFACE_NFT_OUT="oifname != \"$WARP_IFACE\""
    WARP_IFACE_NFT_IN="iifname != \"$WARP_IFACE\""
fi

# Endpoint'ы WARP: список ведёт приложение (files/lists/ipset-warp.txt);
# фактический адрес текущего подключения берём из /run/warp/endpoint.
WARP_EP_V4=""
WARP_EP_V6=""
add_warp_endpoint() {
    local ip="$1"
    [ -n "$ip" ] || return 0
    if [[ "$ip" == *:* ]]; then
        case ",$WARP_EP_V6," in
            *",$ip,"*) ;;
            *) WARP_EP_V6="${WARP_EP_V6:+$WARP_EP_V6,}$ip" ;;
        esac
    else
        case ",$WARP_EP_V4," in
            *",$ip,"*) ;;
            *) WARP_EP_V4="${WARP_EP_V4:+$WARP_EP_V4,}$ip" ;;
        esac
    fi
}
if [ "$WARP_ENABLED" = "1" ]; then
    if [ -f "$TEMP_DIR/ipset-warp.txt" ]; then
        while IFS= read -r ip || [ -n "$ip" ]; do
            ip="${ip%%#*}"
            ip="$(printf '%s' "$ip" | tr -d ' \t\r')"
            add_warp_endpoint "$ip"
        done < "$TEMP_DIR/ipset-warp.txt"
    fi
    if [ -f /run/warp/endpoint ]; then
        add_warp_endpoint "$(head -n 1 /run/warp/endpoint 2>/dev/null | tr -d ' \t\r\n' || true)"
    fi
fi

# Раскрытие плейсхолдеров в правилах WARP. Набор обязан совпадать с шаблонами
# QUIC_PROFILE/HTTP2_PROFILE в core/warp_manager.py; нераскрытый плейсхолдер —
# ошибка конфигурации, а не повод тихо пропустить правило.
EXPANDED_RULE=""
expand_warp_rule() {
    local value="$1"
    value="${value//\{ipset_warp\}/$TEMP_DIR/ipset-warp.txt}"
    value="${value//\{quicgoogle\}/$TEMP_DIR/quic_initial_www_google_com.bin}"
    value="${value//\{tlsgoogle\}/$TEMP_DIR/tls_clienthello_www_google_com.bin}"
    if [[ "$value" == *"{"*"}"* ]]; then
        echo "ERROR: неизвестный плейсхолдер в правилах WARP: $1" >&2
        return 1
    fi
    EXPANDED_RULE="$value"
    return 0
}

ARGS=""
echo "Reading config from $CONFIG_FILE"

# Сборка аргументов nfqws из файла правил (config.txt или стратегия по
# умолчанию). Файл — единственный источник правил, поэтому стратегия по
# умолчанию проходит тот же конвейер, что и выбранная пользователем.
# >>> starter collect_args
collect_args() {
    local rules_file="$1"
    local line
    ARGS=""
    [ -f "$rules_file" ] || return 0
    while IFS= read -r line || [[ -n "$line" ]]; do
        # CRLF и строки-комментарии — допустимый ввод, в nfqws они не идут.
        line="${line%$'\r'}"
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        # ЗАМЕНЯЕМ ПУТИ НА ВРЕМЕННЫЕ
        line="${line//\{list_general\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{list_exclude\}/$TEMP_DIR/list-exclude_merged.txt}"
        line="${line//\{ipset_exclude\}/$TEMP_DIR/ipset-exclude_merged.txt}"
        line="${line//\{list_google\}/$TEMP_DIR/list-google.txt}"
        line="${line//\{ipset_all\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_all_user\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_exclude_user\}/$TEMP_DIR/ipset-exclude_merged.txt}"
        line="${line//\{list_telegram\}/$TEMP_DIR/list-telegram_merged.txt}"
        line="${line//\{list_telegram_user\}/$TEMP_DIR/list-telegram_merged.txt}"
        line="${line//\{ipset_telegram\}/$TEMP_DIR/ipset-telegram_merged.txt}"
        line="${line//\{ipset_telegram_user\}/$TEMP_DIR/ipset-telegram_merged.txt}"
        line="${line//\{list_general_user\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{list_exclude_user\}/$TEMP_DIR/list-exclude_merged.txt}"
        line="${line//\{gw\}/$TEMP_DIR/gw.txt}"
        line="${line//\{other\}/$TEMP_DIR/other.txt}"
        line="${line//\{quicgoogle\}/$TEMP_DIR/quic_initial_www_google_com.bin}"
        line="${line//\{tlsgoogle\}/$TEMP_DIR/tls_clienthello_www_google_com.bin}"
        line="${line//\{tls4pda\}/$TEMP_DIR/tls_clienthello_4pda_to.bin}"
        line="${line//\{tlsmax\}/$TEMP_DIR/tls_clienthello_max_ru.bin}"
        line="${line//\{tlsmaxui\}/$TEMP_DIR/tls_clienthello_max_ru_ui.bin}"
        line="${line//\{tls5\}/$TEMP_DIR/tls_clienthello_5.bin}"
        line="${line//\{tls11\}/$TEMP_DIR/tls_clienthello_11.bin}"
        line="${line//\{quic6\}/$TEMP_DIR/quic_6.bin}"
        line="${line//\{quic7\}/$TEMP_DIR/quic_7.bin}"
        line="${line//\{httpfake_ms\}/$TEMP_DIR/http_fake_MS.bin}"
        line="${line//\{stun\}/$TEMP_DIR/stun.bin}"
        line="${line//\{stun2\}/$TEMP_DIR/stun2.bin}"
        line="${line//\{tlssochi\}/$TEMP_DIR/tls_clienthello_sochi_park.bin}"
        line="${line//\{quic4pda\}/$TEMP_DIR/quic_initial_4pda_to.bin}"
        line="${line//\{dbankcloud\}/$TEMP_DIR/quic_initial_dbankcloud_ru.bin}"
        # ACTIVE_*.bin — «активные» фейки Flowseal (раньше подставлялся {dbankcloud}).
        line="${line//\{ACTIVE_DISCORD_UDP\}/$TEMP_DIR/ACTIVE_DISCORD_UDP.bin}"
        line="${line//\{ACTIVE_GAME_UDP\}/$TEMP_DIR/ACTIVE_GAME_UDP.bin}"
        line="${line//\{quic5ka\}/$TEMP_DIR/quic_initial_5ka_ru.bin}"
        line="${line//\{quicrutube\}/$TEMP_DIR/quic_initial_rutube_ru.bin}"
        line="${line//\{quicsteam\}/$TEMP_DIR/quic_initial_steamcommunity_com.bin}"
        line="${line//\{quictencent\}/$TEMP_DIR/quic_initial_tencent_com.bin}"
        line="${line//\{tls5ka\}/$TEMP_DIR/tls_clienthello_5ka_ru.bin}"
        line="${line//\{tlssferum\}/$TEMP_DIR/tls_clienthello_www_sferum_ru.bin}"

        # Алиасы наборов конструктора стратегий: у менеджера один общий ipset-файл
        # (ipset-all_merged) и один общий hostlist (list-general_merged).
        line="${line//\{ipset_all2\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_base\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_cloudflare\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_cloudflare1\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_discord\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{ipset_dns\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{cloudflare_ipset\}/$TEMP_DIR/ipset-all_merged.txt}"
        line="${line//\{discord\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{telegram\}/$TEMP_DIR/list-telegram_merged.txt}"
        line="${line//\{youtube\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{rutracker\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{hosts\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{netrogat\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{other2\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{russia_blacklist\}/$TEMP_DIR/list-general_merged.txt}"
        line="${line//\{russia_youtube_rtmps\}/$TEMP_DIR/list-general_merged.txt}"

        # ЗАМЕНЯЕМ {GameFilter} НА ЗНАЧЕНИЕ В ЗАВИСИМОСТИ ОТ ПРОТОКОЛА
        if [[ "$line" == *"--filter-tcp"* && "$line" == *"{GameFilter}"* ]]; then
            # Для TCP строк используем TCP значение
            line="${line//\{GameFilter\}/$GAME_FILTER_TCP_VALUE}"
        elif [[ "$line" == *"--filter-udp"* && "$line" == *"{GameFilter}"* ]]; then
            # Для UDP строк используем UDP значение
            line="${line//\{GameFilter\}/$GAME_FILTER_UDP_VALUE}"
        fi

        # УДАЛЯЕМ --wf-* ОПЦИИ
        line="$(echo "$line" | sed -E 's/--wf-(tcp|udp)=[^ ]+//g')"

        # НОРМАЛИЗУЕМ ПРОБЕЛЫ
        line="$(echo "$line" | sed -E 's/  +/ /g' | sed -E 's/^ //;s/ $//')"

            # ДОБАВЛЯЕМ В ARGS
            if [ -n "$line" ]; then
                ARGS+=" $line"
            fi
    done < "$rules_file"
}
# <<< starter collect_args

collect_args "$CONFIG_FILE"

# Стратегия не выбрана (свежая установка кладёт пустой config.txt): служба не
# может создать правила NFQUEUE и падала с «правила NFQUEUE не созданы».
# Вместо отказа применяем поставляемую стратегию по умолчанию — служба
# запускается и работает, а в журнале прямо сказано, чьи это правила.
# Откуда взяты правила — попадает в диагностику, если правила NFQUEUE не создались.
ARGS_SOURCE="config.txt ($CONFIG_FILE)"

if [ -z "${ARGS//[[:space:]]/}" ]; then
    echo "Warning: стратегия не выбрана (config.txt пуст или отсутствует)."
    if [ ! -f "$DEFAULT_STRATEGY_FILE" ]; then
        echo "ERROR: стратегия не выбрана, а файл стратегии по умолчанию не найден: $DEFAULT_STRATEGY_FILE" >&2
        echo "ERROR: выберите стратегию в Zapret DPI Manager и запустите службу снова." >&2
        exit 1
    fi
    echo "Warning: применяю стратегию по умолчанию: $DEFAULT_STRATEGY_NAME ($DEFAULT_STRATEGY_FILE)"
    echo "Warning: выберите стратегию в Zapret DPI Manager, чтобы заменить её."
    collect_args "$DEFAULT_STRATEGY_FILE"
    ARGS_SOURCE="стратегия по умолчанию $DEFAULT_STRATEGY_NAME ($DEFAULT_STRATEGY_FILE)"
    if [ -z "${ARGS//[[:space:]]/}" ]; then
        echo "ERROR: файл стратегии по умолчанию пуст: $DEFAULT_STRATEGY_FILE" >&2
        exit 1
    fi
else
    echo "Config: правила взяты из $CONFIG_FILE"
fi

# Постоянные IPSet-списки: nfqws перечитывает их сам, поэтому изменение
# диапазонов в интерфейсе не требует перезапуска службы.
IPSET_MANAGER_DIR="$CURRENT_HOME/Zapret_DPI_Manager"
if [ -f "$IPSET_MANAGER_DIR/core/ipset_runtime.py" ]; then
    if ! IPSET_RUNTIME_DIR=$(python3 -I "$IPSET_MANAGER_DIR/core/ipset_runtime.py" "$IPSET_MANAGER_DIR"); then
        echo "Error: не удалось подготовить IPSet-списки; nfqws не запущен." >&2
        rm -rf "$TEMP_DIR"
        exit 1
    fi
    ARGS="${ARGS//$TEMP_DIR\/ipset-all_merged.txt/$IPSET_RUNTIME_DIR/ipset-all_merged.txt}"
    ARGS="${ARGS//$TEMP_DIR\/ipset-exclude_merged.txt/$IPSET_RUNTIME_DIR/ipset-exclude_merged.txt}"
    echo "IPSet: постоянные списки в $IPSET_RUNTIME_DIR"
else
    echo "Warning: core/ipset_runtime.py не найден — IPSet обновляется только перезапуском." >&2
fi

# Профили WARP для внешнего трафика туннеля: nfqws применяет первый совпавший
# профиль, поэтому они идут ПЕРЕД правилами пользователя.
if [ "$WARP_ENABLED" = "1" ] && [ "$WARP_HELP" = "1" ] && [ -f "$WARP_RULES_FILE" ]; then
    WARP_ARGS=""
    while IFS= read -r line || [ -n "$line" ]; do
        [ -n "${line//[[:space:]]/}" ] || continue
        expand_warp_rule "$line" || exit 1
        WARP_ARGS+=" $EXPANDED_RULE"
    done < "$WARP_RULES_FILE"
    if [ -n "$WARP_ARGS" ]; then
        echo "WARP: профили для внешнего трафика туннеля:$WARP_ARGS"
        ARGS="$WARP_ARGS$ARGS"
    fi
elif [ "$WARP_ENABLED" = "1" ]; then
    echo "WARP: лечение через zapret выключено — endpoint'ы туннеля исключаются из NFQUEUE"
fi

echo "Final ARGS: $ARGS"

# Сохраняем прежнее значение sysctl, чтобы stopper.sh мог его вернуть.
SYSCTL_KEY="net.netfilter.nf_conntrack_tcp_be_liberal"
SYSCTL_STATE_DIR="/run/zapret"
mkdir -p "$SYSCTL_STATE_DIR"
if sysctl -n "$SYSCTL_KEY" > /dev/null 2>&1; then
    # Исходное значение сохраняем один раз: повторные запуски не должны его перезаписывать.
    if [ ! -f "$SYSCTL_STATE_DIR/be_liberal.before" ]; then
        sysctl -n "$SYSCTL_KEY" > "$SYSCTL_STATE_DIR/be_liberal.before" 2>/dev/null || true
    fi
    sysctl -q "$SYSCTL_KEY=1" || echo "Warning: не удалось применить $SYSCTL_KEY=1"
else
    echo "Warning: $SYSCTL_KEY недоступен (модуль nf_conntrack не загружен?)"
fi

# connbytes/ct packets требуют учёта пакетов в conntrack; на свежей загрузке
# модуль может быть ещё не загружен.
if ! sysctl -q net.netfilter.nf_conntrack_acct=1 2>/dev/null; then
    if ! modprobe nf_conntrack 2>/dev/null || ! sysctl -q net.netfilter.nf_conntrack_acct=1; then
        echo "Error: не удалось включить учёт пакетов conntrack; nfqws не запущен." >&2
        exit 1
    fi
fi

TCP_PORTS=$(echo "$ARGS" | tr -s ' ' '\n' | sed -n 's/^--filter-tcp=//p' | paste -sd, | sed 's/:/-/g' || true)
UDP_PORTS=$(echo "$ARGS" | tr -s ' ' '\n' | sed -n 's/^--filter-udp=//p' | paste -sd, | sed 's/:/-/g' || true)

# `--filter-tcp=*` / `--filter-udp=*` (варианты конструктора стратегий) означают
# «все порты»: NFQUEUE-правило создаётся без ограничения порта. Раньше `*`
# попадал в set портов nftables и ронял службу на синтаксисе.
TCP_ALL_PORTS=0
UDP_ALL_PORTS=0
split_all_ports() {
    # $1 — строка портов; результат: PORTS_WITHOUT_ALL и PORTS_ALL (0/1).
    local ports="$1"
    local item
    local -a kept=()
    PORTS_WITHOUT_ALL=""
    PORTS_ALL=0
    while IFS= read -r item; do
        item="${item// /}"
        [ -n "$item" ] || continue
        if [ "$item" = "*" ]; then
            PORTS_ALL=1
            continue
        fi
        kept+=("$item")
    done < <(printf '%s\n' "$ports" | tr ',' '\n')
    if [ "${#kept[@]}" -gt 0 ]; then
        PORTS_WITHOUT_ALL="$(printf '%s\n' "${kept[@]}" | paste -sd, -)"
    fi
}

split_all_ports "$TCP_PORTS"
TCP_PORTS="$PORTS_WITHOUT_ALL"
TCP_ALL_PORTS="$PORTS_ALL"
split_all_ports "$UDP_PORTS"
UDP_PORTS="$PORTS_WITHOUT_ALL"
UDP_ALL_PORTS="$PORTS_ALL"

# Удаляем дубликаты портов
TCP_PORTS=$(echo "$TCP_PORTS" | tr ',' '\n' | sort -u | tr '\n' ',' | sed 's/,$//')
UDP_PORTS=$(echo "$UDP_PORTS" | tr ',' '\n' | sort -u | tr '\n' ',' | sed 's/,$//')

TCP_PORTS_LABEL="${TCP_PORTS:-нет}"
UDP_PORTS_LABEL="${UDP_PORTS:-нет}"
if [ "$TCP_ALL_PORTS" = "1" ]; then
    TCP_PORTS_LABEL="* (все порты)"
fi
if [ "$UDP_ALL_PORTS" = "1" ]; then
    UDP_PORTS_LABEL="* (все порты)"
fi

echo "Configuring $FWTYPE for TCP ports: $TCP_PORTS_LABEL"
echo "Configuring $FWTYPE for UDP ports: $UDP_PORTS_LABEL"

# Единый helper правил: zapret/system/firewall.sh (собственные цепочки,
# исключения WARP, проверка портов). Переменные WARP передаются ему явно.
export ZAPRET_WARP_ENABLED="$WARP_ENABLED"
export ZAPRET_WARP_HELP="$WARP_HELP"
export ZAPRET_WARP_IFACE="$WARP_IFACE"
export ZAPRET_WARP_EP_V4="$WARP_EP_V4"
export ZAPRET_WARP_EP_V6="$WARP_EP_V6"
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/firewall.sh" || exit 1
# После смены nftables↔iptables старые правила другого бэкенда не должны висеть.
zapret_fw_cleanup_other || true
if ! zapret_fw_apply "$TCP_PORTS" "$UDP_PORTS" "$TCP_ALL_PORTS" "$UDP_ALL_PORTS"; then
    echo "ERROR: не удалось создать правила $FWTYPE; nfqws не запущен." >&2
    zapret_fw_cleanup || true
    exit 1
fi

# ПРОВЕРЯЕМ, ЧТО ПРАВИЛА NFQUEUE РЕАЛЬНО СОЗДАНЫ
if ! zapret_fw_verify; then
    echo "ERROR: правила NFQUEUE не созданы ($FWTYPE)" >&2
    echo "ERROR: порты TCP: $TCP_PORTS_LABEL, UDP: $UDP_PORTS_LABEL; стратегия: ${ARGS_SOURCE:-config.txt}" >&2
    if [ "$FWTYPE" = "nftables" ]; then
        echo "ERROR: проверьте, что nftables установлен и модуль nf_conntrack загружен (nft list table inet zapret)." >&2
    fi
    exit 1
fi

# ЗАПУСКАЕМ NFQWS С ВРЕМЕННЫМИ ФАЙЛАМИ
echo "Starting nfqws with temp files..."
if [ "${1:-}" = "--foreground" ]; then
    /opt/zapret/nfqws --qnum=200 --uid=0:0 $ARGS
else
    /opt/zapret/nfqws --qnum=200 --uid=0:0 $ARGS &
fi
NFQWS_PID=$!

# ПРОВЕРЯЕМ ЗАПУСК
sleep 2
if ps -p $NFQWS_PID > /dev/null; then
    echo "nfqws successfully started with PID: $NFQWS_PID"
    # УДАЛЯЕМ ВРЕМЕННЫЕ ФАЙЛЫ ПОСЛЕ УСПЕШНОГО ЗАПУСКА
    rm -rf "$TEMP_DIR"
    echo "Temp files cleaned up"
else
    echo "ERROR: nfqws failed to start!"
    echo "Check above for errors"
    zapret_fw_cleanup || true
    rm -rf "$TEMP_DIR"
    exit 1
fi
