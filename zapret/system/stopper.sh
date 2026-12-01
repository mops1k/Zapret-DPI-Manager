#!/bin/bash
# Строгий режим: остановка должна быть предсказуемой, а ошибки — видны.
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
  echo "Please run as root"
  exit 1
fi

if pidof /opt/zapret/nfqws > /dev/null 2>&1; then
    killall nfqws || true
fi

if [ -f /opt/zapret/FWTYPE ]; then
    content=$(cat /opt/zapret/FWTYPE)
    if [ "$content" = "iptables" ]; then
        FWTYPE=iptables
    elif [ "$content" = "nftables" ]; then
        FWTYPE=nftables
    else
        echo "Error: invalid value in file FWTYPE."
        exit 1
    fi
    if [ -e /opt/zapret/FWTYPE.user ]; then
        user_fwtype=$(tr -d ' \t\r\n' < /opt/zapret/FWTYPE.user 2>/dev/null || true)
        if [ "$user_fwtype" != "$FWTYPE" ]; then
            echo "Error: FWTYPE.user ($user_fwtype) не совпадает с FWTYPE ($FWTYPE)." >&2
            exit 1
        fi
    fi
    echo "FWTYPE=$FWTYPE" 2>/dev/null
else
    echo "Error: File /opt/zapret/FWTYPE not found."
    exit 1
fi

# Общий helper (zapret/system/firewall.sh): снимает только наши правила.
# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/firewall.sh" || exit 1
if ! zapret_fw_cleanup; then
    echo "Error: не удалось снять правила $FWTYPE." >&2
    exit 1
fi

# Возвращаем прежнее значение sysctl, сохранённое starter.sh.
SYSCTL_KEY="net.netfilter.nf_conntrack_tcp_be_liberal"
SYSCTL_STATE_FILE="/run/zapret/be_liberal.before"
if [ -f "$SYSCTL_STATE_FILE" ]; then
    BEFORE=$(cat "$SYSCTL_STATE_FILE" 2>/dev/null || true)
    if [ -n "${BEFORE:-}" ]; then
        sysctl -q "$SYSCTL_KEY=$BEFORE" || true
    fi
    rm -f "$SYSCTL_STATE_FILE" || true
fi
