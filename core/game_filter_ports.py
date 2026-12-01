"""CLI для starter.sh: выводит два значения {GameFilter} — TCP и UDP.

Первая строка — значение для ``--filter-tcp``, вторая — для ``--filter-udp``.
Без включённого GameFilter обе строки «12» (поведение прежних версий).
Вызывается как ``python3 -I core/game_filter_ports.py MANAGER_DIR``.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Прямой запуск (python3 -I) должен работать без каталога разработки.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.game_filter_settings import (  # noqa: E402
    DEFAULT_GAME_FILTER_TCP_PORTS,
    DEFAULT_GAME_FILTER_UDP_PORTS,
    get_game_filter_enable_file,
    read_game_filter_custom_ports,
    read_game_filter_protocol_mode,
)


def resolve_game_filter_ports(manager_dir: str) -> tuple[str, str]:
    """(tcp, udp) для подстановки {GameFilter}."""
    if not Path(get_game_filter_enable_file(manager_dir)).is_file():
        return "12", "12"
    mode = read_game_filter_protocol_mode(manager_dir)
    custom = read_game_filter_custom_ports(manager_dir)
    ports = custom if custom is not None else {
        "tcp": DEFAULT_GAME_FILTER_TCP_PORTS,
        "udp": DEFAULT_GAME_FILTER_UDP_PORTS,
    }
    return (
        ports.get("tcp") if mode in ("both", "tcp") else "12",
        ports.get("udp") if mode in ("both", "udp") else "12",
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("Usage: game_filter_ports.py MANAGER_DIR", file=sys.stderr)
        return 2
    try:
        tcp, udp = resolve_game_filter_ports(args[0])
    except (ValueError, OSError) as exc:
        print(f"Error: invalid GameFilter port settings: {exc}", file=sys.stderr)
        return 1
    print(tcp)
    print(udp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
