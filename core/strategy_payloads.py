"""Проверка payload-файлов (BIN), на которые ссылаются правила zapret.

Зачем: nfqws падает или ведёт себя непредсказуемо, если фейк-BIN удалён,
опустел, стал символической ссылкой или не раскрывается starter.sh. Служба
при этом не должна останавливать работающий обход: проверка вызывается до
перезапуска/запуска (в GUI и в тестере) и в самом starter.sh (``python3 -I``).

Модуль не зависит от Qt и не требует root/сети: только чтение файлов
установленного менеджера.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# Плейсхолдер -> файл в files/bin (должен совпадать со starter.sh и
# tools/validate_strategies.py). Если плейсхолдер встретился в правилах,
# файл обязан существовать и быть обычным непустым файлом.
PAYLOAD_PLACEHOLDERS = {
    "quicgoogle": "quic_initial_www_google_com.bin",
    "tlsgoogle": "tls_clienthello_www_google_com.bin",
    "tls4pda": "tls_clienthello_4pda_to.bin",
    "tlsmax": "tls_clienthello_max_ru.bin",
    "tlsmaxui": "tls_clienthello_max_ru_ui.bin",
    "tls5": "tls_clienthello_5.bin",
    "tls11": "tls_clienthello_11.bin",
    "quic6": "quic_6.bin",
    "quic7": "quic_7.bin",
    "httpfake_ms": "http_fake_MS.bin",
    "stun": "stun.bin",
    "stun2": "stun2.bin",
    "tlssochi": "tls_clienthello_sochi_park.bin",
    "quic4pda": "quic_initial_4pda_to.bin",
    "dbankcloud": "quic_initial_dbankcloud_ru.bin",
    "quic5ka": "quic_initial_5ka_ru.bin",
    "quicrutube": "quic_initial_rutube_ru.bin",
    "quicsteam": "quic_initial_steamcommunity_com.bin",
    "quictencent": "quic_initial_tencent_com.bin",
    "tls5ka": "tls_clienthello_5ka_ru.bin",
    "tlssferum": "tls_clienthello_www_sferum_ru.bin",
    "ACTIVE_DISCORD_UDP": "ACTIVE_DISCORD_UDP.bin",
    "ACTIVE_GAME_UDP": "ACTIVE_GAME_UDP.bin",
}

# Плейсхолдеры списков: их подставляет starter.sh, файла в files/bin нет.
LIST_PLACEHOLDERS = {
    "list_general", "list_general_user", "list_exclude", "list_exclude_user",
    "ipset_all", "ipset_all_user", "ipset_exclude", "ipset_exclude_user",
    "list_telegram", "list_telegram_user", "ipset_telegram", "ipset_telegram_user",
    "ipset_warp", "list_google", "gw", "other", "GameFilter",
}

PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
DEFAULT_STRATEGY = "General"


class PayloadError(ValueError):
    """Правила ссылаются на отсутствующий или недопустимый payload."""


def manager_root(manager_dir: str | Path | None = None) -> Path:
    if manager_dir is not None:
        return Path(manager_dir)
    return Path.home() / "Zapret_DPI_Manager"


def read_rules_text(manager_dir: str | Path | None = None) -> tuple[str, str]:
    """Текст действующих правил: config.txt, иначе стратегия по умолчанию.

    Возвращает (текст, описание источника). Пустой config.txt — не ошибка:
    starter.sh применит стратегию по умолчанию, проверяем её.
    """
    root = manager_root(manager_dir)
    config = root / "config.txt"
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    if text.strip():
        return text, str(config)
    default = root / "files" / "strategy" / DEFAULT_STRATEGY
    try:
        return default.read_text(encoding="utf-8", errors="replace"), str(default)
    except OSError as exc:
        raise PayloadError(
            f"нет ни config.txt, ни стратегии по умолчанию {DEFAULT_STRATEGY}: {exc}"
        ) from exc


def starter_placeholders(manager_dir: str | Path | None = None) -> set[str]:
    """Набор плейсхолдеров, которые реально раскрывает starter.sh установки."""
    root = manager_root(manager_dir)
    candidates = [
        Path("/opt/zapret/starter.sh"),
        root / "zapret" / "system" / "starter.sh",
        Path(__file__).resolve().parents[1] / "zapret" / "system" / "starter.sh",
    ]
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = set(re.findall(r"\\\{([A-Za-z0-9_]+)\\\}", text))
        if found:
            return found
    return set()


def status_for(path: Path) -> str | None:
    """None, если файл пригоден; иначе причина отказа."""
    if path.is_symlink():
        return "символическая ссылка"
    if not path.is_file():
        return "файл не найден"
    try:
        size = path.stat().st_size
    except OSError:
        return "нет доступа к файлу"
    if size == 0:
        return "файл пуст"
    if not os.access(path, os.R_OK):
        return "файл не читается"
    return None


def payload_paths(text: str, manager_dir: str | Path | None = None,
                  starter: set[str] | None = None) -> list[Path]:
    """Пути BIN-файлов, на которые ссылаются правила (с проверкой начала)."""
    root = manager_root(manager_dir)
    allowed = starter if starter is not None else starter_placeholders(root)
    files: list[Path] = []
    seen: set[Path] = set()

    for name in PLACEHOLDER_RE.findall(text):
        if name in LIST_PLACEHOLDERS:
            continue
        filename = PAYLOAD_PLACEHOLDERS.get(name)
        if filename is None:
            if allowed and name not in allowed:
                raise PayloadError(f"плейсхолдер {{{name}}} не раскрывается starter.sh")
            continue
        if allowed and name not in allowed:
            raise PayloadError(f"плейсхолдер {{{name}}} не раскрывается starter.sh")
        path = root / "files" / "bin" / filename
        if path not in seen:
            seen.add(path)
            files.append(path)

    # Явные пути в правилах (например, после ручного импорта стратегии).
    for match in re.finditer(r"(?<![\w{])/[\w./-]+\.bin\b", text):
        path = Path(match.group(0))
        if path not in seen:
            seen.add(path)
            files.append(path)
    return files


def validate_payloads(text: str, manager_dir: str | Path | None = None) -> list[Path]:
    """Проверяет все BIN из правил; при проблеме — PayloadError с перечнем."""
    root = manager_root(manager_dir)
    starter = starter_placeholders(root)
    problems: list[str] = []
    files = payload_paths(text, root, starter)
    for path in files:
        reason = status_for(path)
        if reason:
            display = path.name if path.parent == root / "files" / "bin" else str(path)
            problems.append(f"{display}: {reason}")
    if problems:
        raise PayloadError("проблемы с BIN: " + "; ".join(problems))
    return files


def validate_active(manager_dir: str | Path | None = None) -> list[Path]:
    """Проверка действующих правил (config.txt или стратегия по умолчанию)."""
    text, _source = read_rules_text(manager_dir)
    return validate_payloads(text, manager_dir)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 1 or len(args) > 2:
        print("Usage: strategy_payloads.py MANAGER_DIR [--list]", file=sys.stderr)
        return 2
    root = Path(args[0])
    try:
        files = validate_active(root)
    except PayloadError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if "--list" in args:
        for path in files:
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
