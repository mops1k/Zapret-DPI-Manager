#!/bin/bash
# Общие функции правил NFQUEUE для zapret. Подключается starter.sh и stopper.sh:
#
#   source "$(dirname "${BASH_SOURCE[0]}")/firewall.sh"
#   zapret_fw_apply "$TCP_PORTS" "$UDP_PORTS" "$TCP_ALL" "$UDP_ALL"
#   zapret_fw_cleanup
#
# Особенности менеджера, которые обязаны сохраняться:
#   * правила живут в своей цепочке ZAPRET (iptables) / таблице inet zapret
#     (nftables), чужие правила (Docker/VPN/firewalld) не трогаются;
#   * WARP: интерфейс туннеля исключается из NFQUEUE, endpoint'ы туннеля
#     возвращаются из цепочки, если «лечение» выключено (help_tunnel=0);
#   * пустой список портов (или флаг «все порты») — NFQUEUE без dport/sport.
#
# Переменные WARP передаёт вызывающий скрипт:
#   ZAPRET_WARP_ENABLED (0/1), ZAPRET_WARP_HELP (0/1), ZAPRET_WARP_IFACE,
#   ZAPRET_WARP_EP_V4, ZAPRET_WARP_EP_V6 (списки через запятую).

ZAPRET_FW_STATE_DIR=${ZAPRET_FW_STATE_DIR:-/run/zapret}
ZAPRET_FW_MARKER="$ZAPRET_FW_STATE_DIR/firewall-backend"
ZAPRET_FW_QUEUE=${ZAPRET_FW_QUEUE:-200}

zapret_fw_log() {
    printf 'Zapret firewall: %s\n' "$*" >&2
}

zapret_fw_error() {
    printf 'Zapret firewall: ОШИБКА backend=%s: %s\n' "${FWTYPE:-?}" "$*" >&2
}

# Проверка формата списка портов: 443,1024-65535 (диапазоны через -).
zapret_fw_validate_ports() {
    local label=$1 ports=$2
    [ -n "$ports" ] || return 0
    if ! [[ "$ports" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]]; then
        zapret_fw_error "некорректный список портов $label: $ports"
        return 1
    fi
    local item first last
    local IFS=,
    for item in $ports; do
        first=${item%%-*}
        last=${item##*-}
        if [ "$first" -lt 1 ] || [ "$first" -gt 65535 ] ||
           [ "$last" -lt 1 ] || [ "$last" -gt 65535 ] || [ "$first" -gt "$last" ]; then
            zapret_fw_error "порт вне диапазона 1-65535 или диапазон перевёрнут: $item"
            return 1
        fi
    done
    return 0
}

_zapret_fw_save_marker() {
    mkdir -p "$ZAPRET_FW_STATE_DIR" 2>/dev/null || true
    printf '%s\n' "$FWTYPE" > "$ZAPRET_FW_MARKER" 2>/dev/null || true
}

# --- iptables -------------------------------------------------------------

_zapret_ipt_flush_chain() {
    # Удаляем все jump'ы в ZAPRET (включая старые дубликаты), затем цепочку.
    # Предел итераций: сломанная утилита не должна вешать запуск службы.
    local tool=$1 hook chain=ZAPRET attempts=0
    for hook in PREROUTING POSTROUTING; do
        attempts=0
        while [ "$attempts" -lt 50 ] && "$tool" -t mangle -D "$hook" -j "$chain" 2>/dev/null; do
            attempts=$((attempts + 1))
        done
    done
    "$tool" -t mangle -F "$chain" 2>/dev/null || true
    "$tool" -t mangle -X "$chain" 2>/dev/null || true
}

_zapret_ipt_add_rule() {
    # $1 proto, $2 ports, $3 extra flags, $4 out/in flags
    local proto=$1 ports=$2 connbytes=$3 iface_flags=$4
    local dport_match="" sport_match=""
    if [ -n "$ports" ]; then
        dport_match="-m multiport --dports $ports"
        sport_match="-m multiport --sports $ports"
    fi
    # Пустые флаги означают «любой интерфейс».
    local ip6tables_ok=0
    command -v ip6tables >/dev/null 2>&1 && ip6tables_ok=1

    iptables -t mangle -A ZAPRET -p "$proto" $dport_match $iface_flags $connbytes \
        -j NFQUEUE --queue-num "$ZAPRET_FW_QUEUE" --queue-bypass || return 1
    iptables -t mangle -A ZAPRET -p "$proto" $sport_match $iface_flags $connbytes \
        -j NFQUEUE --queue-num "$ZAPRET_FW_QUEUE" --queue-bypass || return 1
    if [ "$ip6tables_ok" = "1" ]; then
        ip6tables -t mangle -A ZAPRET -p "$proto" $dport_match $iface_flags $connbytes \
            -j NFQUEUE --queue-num "$ZAPRET_FW_QUEUE" --queue-bypass || return 1
        ip6tables -t mangle -A ZAPRET -p "$proto" $sport_match $iface_flags $connbytes \
            -j NFQUEUE --queue-num "$ZAPRET_FW_QUEUE" --queue-bypass || return 1
    fi
    return 0
}

_zapret_ipt_apply() {
    local tcp_ports=$1 udp_ports=$2 tcp_all=$3 udp_all=$4
    local tool out_flags in_flags

    # Создаём чистую цепочку и подключаем её к обоим hooks mangle.
    for tool in iptables ip6tables; do
        command -v "$tool" >/dev/null 2>&1 || continue
        _zapret_ipt_flush_chain "$tool"
        if ! "$tool" -t mangle -N ZAPRET 2>/dev/null; then
            zapret_fw_error "не удалось создать цепочку ZAPRET ($tool)"
            return 1
        fi
        "$tool" -t mangle -I PREROUTING -j ZAPRET || return 1
        "$tool" -t mangle -I POSTROUTING -j ZAPRET || return 1
    done

    # Исключение интерфейса туннеля: iptables принимает -o/-i в своей цепочке.
    out_flags=""
    in_flags=""
    if [ -n "${ZAPRET_WARP_IFACE:-}" ]; then
        # Проверяем опытным путём: в пользовательской цепочке mangle iptables
        # принимает -o/-i только в некоторых версиях.
        iptables -t mangle -N ZAPRET_PROBE 2>/dev/null || true
        if iptables -t mangle -A ZAPRET_PROBE -o "$ZAPRET_WARP_IFACE" -j RETURN 2>/dev/null &&
           iptables -t mangle -A ZAPRET_PROBE -i "$ZAPRET_WARP_IFACE" -j RETURN 2>/dev/null; then
            out_flags="! -o $ZAPRET_WARP_IFACE"
            in_flags="! -i $ZAPRET_WARP_IFACE"
        else
            zapret_fw_log "iptables не принимает -o/-i в цепочке ZAPRET — трафик туннеля не исключается"
        fi
        iptables -t mangle -F ZAPRET_PROBE 2>/dev/null || true
        iptables -t mangle -X ZAPRET_PROBE 2>/dev/null || true
    fi

    # WARP endpoint'ы: RETURN в начале цепочки (вставляем через -I 1 после правил).
    local ip
    if [ "${ZAPRET_WARP_ENABLED:-0}" = "1" ] && [ "${ZAPRET_WARP_HELP:-0}" = "0" ]; then
        if [ -n "${ZAPRET_WARP_EP_V4:-}" ]; then
            for ip in ${ZAPRET_WARP_EP_V4//,/ }; do
                iptables -t mangle -I ZAPRET 1 -d "$ip" -j RETURN || return 1
                iptables -t mangle -I ZAPRET 1 -s "$ip" -j RETURN || return 1
            done
        fi
        if [ -n "${ZAPRET_WARP_EP_V6:-}" ]; then
            for ip in ${ZAPRET_WARP_EP_V6//,/ }; do
                ip6tables -t mangle -I ZAPRET 1 -d "$ip" -j RETURN 2>/dev/null || true
                ip6tables -t mangle -I ZAPRET 1 -s "$ip" -j RETURN 2>/dev/null || true
            done
        fi
        if [ -n "${ZAPRET_WARP_EP_V4:-}${ZAPRET_WARP_EP_V6:-}" ]; then
            zapret_fw_log "WARP: endpoint'ы туннеля исключены из NFQUEUE (v4: ${ZAPRET_WARP_EP_V4:-нет}, v6: ${ZAPRET_WARP_EP_V6:-нет})"
        fi
    fi

    if [ "$tcp_all" = "1" ]; then
        _zapret_ipt_add_rule tcp "" \
            "-m connbytes --connbytes-dir=original --connbytes-mode=packets --connbytes 1:12" "$out_flags" || return 1
        _zapret_ipt_add_rule tcp "" \
            "-m connbytes --connbytes-dir=reply --connbytes-mode=packets --connbytes 1:6" "$in_flags" || return 1
    elif [ -n "$tcp_ports" ]; then
        _zapret_ipt_add_rule tcp "$tcp_ports" \
            "-m connbytes --connbytes-dir=original --connbytes-mode=packets --connbytes 1:12" "$out_flags" || return 1
        _zapret_ipt_add_rule tcp "$tcp_ports" \
            "-m connbytes --connbytes-dir=reply --connbytes-mode=packets --connbytes 1:6" "$in_flags" || return 1
    fi
    if [ "$udp_all" = "1" ]; then
        _zapret_ipt_add_rule udp "" \
            "-m connbytes --connbytes-dir=original --connbytes-mode=packets --connbytes 1:12" "$out_flags" || return 1
        _zapret_ipt_add_rule udp "" \
            "-m connbytes --connbytes-dir=reply --connbytes-mode=packets --connbytes 1:6" "$in_flags" || return 1
    elif [ -n "$udp_ports" ]; then
        _zapret_ipt_add_rule udp "$udp_ports" \
            "-m connbytes --connbytes-dir=original --connbytes-mode=packets --connbytes 1:12" "$out_flags" || return 1
        _zapret_ipt_add_rule udp "$udp_ports" \
            "-m connbytes --connbytes-dir=reply --connbytes-mode=packets --connbytes 1:6" "$in_flags" || return 1
    fi
    return 0
}

# --- nftables -------------------------------------------------------------

_zapret_nft_apply() {
    local tcp_ports=$1 udp_ports=$2 tcp_all=$3 udp_all=$4
    local out_iface="" in_iface="" ip

    if ! command -v nft >/dev/null 2>&1; then
        zapret_fw_error "nft не найден"
        return 1
    fi
    nft add table inet zapret 2>/dev/null || true
    nft flush table inet zapret 2>/dev/null || true
    nft add chain inet zapret prerouting \
        '{ type filter hook prerouting priority mangle; }' 2>/dev/null || true
    nft add chain inet zapret postrouting \
        '{ type filter hook postrouting priority mangle; }' 2>/dev/null || true

    if [ -n "${ZAPRET_WARP_IFACE:-}" ]; then
        out_iface="oifname != \"$ZAPRET_WARP_IFACE\""
        in_iface="iifname != \"$ZAPRET_WARP_IFACE\""
    fi

    if [ "${ZAPRET_WARP_ENABLED:-0}" = "1" ] && [ "${ZAPRET_WARP_HELP:-0}" = "0" ]; then
        if [ -n "${ZAPRET_WARP_EP_V4:-}" ]; then
            nft add rule inet zapret postrouting ip daddr { $ZAPRET_WARP_EP_V4 } return || return 1
            nft add rule inet zapret prerouting ip saddr { $ZAPRET_WARP_EP_V4 } return || return 1
        fi
        if [ -n "${ZAPRET_WARP_EP_V6:-}" ]; then
            nft add rule inet zapret postrouting ip6 daddr { $ZAPRET_WARP_EP_V6 } return || return 1
            nft add rule inet zapret prerouting ip6 saddr { $ZAPRET_WARP_EP_V6 } return || return 1
        fi
        if [ -n "${ZAPRET_WARP_EP_V4:-}${ZAPRET_WARP_EP_V6:-}" ]; then
            zapret_fw_log "WARP: endpoint'ы туннеля исключены из NFQUEUE (v4: ${ZAPRET_WARP_EP_V4:-нет}, v6: ${ZAPRET_WARP_EP_V6:-нет})"
        fi
    fi

    if [ "$tcp_all" = "1" ]; then
        nft add rule inet zapret postrouting tcp $out_iface ct original packets 1-12 \
            queue num "$ZAPRET_FW_QUEUE" bypass || return 1
        nft add rule inet zapret prerouting tcp $in_iface ct reply packets 1-6 \
            queue num "$ZAPRET_FW_QUEUE" bypass || return 1
    elif [ -n "$tcp_ports" ]; then
        nft add rule inet zapret postrouting tcp dport { $tcp_ports } $out_iface \
            ct original packets 1-12 queue num "$ZAPRET_FW_QUEUE" bypass || return 1
        nft add rule inet zapret prerouting tcp sport { $tcp_ports } $in_iface \
            ct reply packets 1-6 queue num "$ZAPRET_FW_QUEUE" bypass || return 1
    fi
    if [ "$udp_all" = "1" ]; then
        nft add rule inet zapret postrouting udp $out_iface ct original packets 1-12 \
            queue num "$ZAPRET_FW_QUEUE" bypass || return 1
        nft add rule inet zapret prerouting udp $in_iface ct reply packets 1-6 \
            queue num "$ZAPRET_FW_QUEUE" bypass || return 1
    elif [ -n "$udp_ports" ]; then
        nft add rule inet zapret postrouting udp dport { $udp_ports } $out_iface \
            ct original packets 1-12 queue num "$ZAPRET_FW_QUEUE" bypass || return 1
        nft add rule inet zapret prerouting udp sport { $udp_ports } $in_iface \
            ct reply packets 1-6 queue num "$ZAPRET_FW_QUEUE" bypass || return 1
    fi
    return 0
}

# --- публичный интерфейс --------------------------------------------------

zapret_fw_apply() {
    local tcp_ports=${1:-} udp_ports=${2:-} tcp_all=${3:-0} udp_all=${4:-0}
    zapret_fw_validate_ports tcp "$tcp_ports" || return 1
    zapret_fw_validate_ports udp "$udp_ports" || return 1
    # iptables multiport понимает диапазоны только через «:», nft — через «-».
    case "$FWTYPE" in
        iptables)
            tcp_ports=${tcp_ports//-/:}
            udp_ports=${udp_ports//-/:}
            ;;
        nftables)
            tcp_ports=${tcp_ports//:/-}
            udp_ports=${udp_ports//:/-}
            ;;
    esac
    if [ -n "$tcp_ports$udp_ports" ] || [ "$tcp_all" = "1" ] || [ "$udp_all" = "1" ]; then
        :
    else
        zapret_fw_log "нет портов для NFQUEUE — правила не создаются"
    fi
    case "$FWTYPE" in
        iptables) _zapret_ipt_apply "$tcp_ports" "$udp_ports" "$tcp_all" "$udp_all" || return 1 ;;
        nftables) _zapret_nft_apply "$tcp_ports" "$udp_ports" "$tcp_all" "$udp_all" || return 1 ;;
        *) zapret_fw_error "неизвестный FWTYPE: ${FWTYPE:-пусто}"; return 1 ;;
    esac
    _zapret_fw_save_marker
    return 0
}

zapret_fw_cleanup() {
    case "${FWTYPE:-}" in
        iptables)
            local tool
            for tool in iptables ip6tables; do
                command -v "$tool" >/dev/null 2>&1 || continue
                _zapret_ipt_flush_chain "$tool" || zapret_fw_error "не удалось очистить цепочку ZAPRET ($tool)"
            done
            ;;
        nftables)
            command -v nft >/dev/null 2>&1 || return 0
            nft flush table inet zapret 2>/dev/null || true
            nft delete table inet zapret 2>/dev/null || true
            ;;
        *) return 0 ;;
    esac
    rm -f "$ZAPRET_FW_MARKER" 2>/dev/null || true
    return 0
}

# Снимает правила «другого» бэкенда: после смены nftables↔iptables старые
# правила иначе остаются висеть (nfqws их уже не обслуживает).
zapret_fw_cleanup_other() {
    case "${FWTYPE:-}" in
        iptables)
            command -v nft >/dev/null 2>&1 || return 0
            nft flush table inet zapret 2>/dev/null || true
            nft delete table inet zapret 2>/dev/null || true
            ;;
        nftables)
            local tool
            for tool in iptables ip6tables; do
                command -v "$tool" >/dev/null 2>&1 || continue
                _zapret_ipt_flush_chain "$tool" || true
            done
            ;;
    esac
    return 0
}

# Проверка, что правила NFQUEUE действительно созданы.
zapret_fw_verify() {
    case "${FWTYPE:-}" in
        iptables)
            iptables -t mangle -S ZAPRET 2>/dev/null | grep -q -- '-j NFQUEUE'
            ;;
        nftables)
            nft list chain inet zapret prerouting 2>/dev/null | grep -qE 'queue.*to (*|num )?[0-9]*200|queue.*to 200'
            ;;
        *) return 1 ;;
    esac
}

# Читает активный backend из маркера (пусто, если правила не подняты).
zapret_fw_active_backend() {
    if [ -f "$ZAPRET_FW_MARKER" ]; then
        head -n 1 "$ZAPRET_FW_MARKER" 2>/dev/null | tr -d ' \t\r\n'
    fi
}
