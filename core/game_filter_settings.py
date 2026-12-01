# -*- coding: utf-8 -*-
"""Режим протоколов и порты глобального Game Filter.

Режим лежит в ``utils/gamefilter.mode`` (both/tcp/udp), пользовательские
порты — в ``utils/gamefilter.ports.json`` ({"tcp": "...", "udp": "..."}).
Без своих портов GameFilter использует весь диапазон 1024-65535 (прежний
список портов был неполным и пропускал игры с нестандартными портами).
"""

from __future__ import annotations

import json
import os
import re
import tempfile

from core.game_presets import get_manager_dir

GAMEFILTER_PROTOCOL_BOTH = "both"
GAMEFILTER_PROTOCOL_TCP = "tcp"
GAMEFILTER_PROTOCOL_UDP = "udp"

_VALID_MODES = frozenset(
    {GAMEFILTER_PROTOCOL_BOTH, GAMEFILTER_PROTOCOL_TCP, GAMEFILTER_PROTOCOL_UDP}
)

DEFAULT_GAME_FILTER_TCP_PORTS = "1024-65535"
DEFAULT_GAME_FILTER_UDP_PORTS = "1024-65535"
GAMEFILTER_PORTS_NAME = "gamefilter.ports.json"


def get_game_filter_mode_file(manager_dir: str | None = None) -> str:
    if manager_dir is None:
        manager_dir = get_manager_dir()
    return os.path.join(manager_dir, "utils", "gamefilter.mode")


def normalize_game_filter_protocol_mode(value: str | None) -> str:
    v = (value or "").strip().lower()
    if v in _VALID_MODES:
        return v
    return GAMEFILTER_PROTOCOL_BOTH


def read_game_filter_protocol_mode(manager_dir: str | None = None) -> str:
    path = get_game_filter_mode_file(manager_dir)
    if not os.path.isfile(path):
        return GAMEFILTER_PROTOCOL_BOTH
    try:
        with open(path, "r", encoding="utf-8") as f:
            line = f.readline()
    except OSError:
        return GAMEFILTER_PROTOCOL_BOTH
    return normalize_game_filter_protocol_mode(line)


def write_game_filter_protocol_mode(mode: str, manager_dir: str | None = None) -> None:
    normalized = normalize_game_filter_protocol_mode(mode)
    path = get_game_filter_mode_file(manager_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(normalized + "\n")


def remove_game_filter_protocol_mode_file(manager_dir: str | None = None) -> None:
    path = get_game_filter_mode_file(manager_dir)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def get_game_filter_enable_file(manager_dir: str | None = None) -> str:
    if manager_dir is None:
        manager_dir = get_manager_dir()
    return os.path.join(manager_dir, "utils", "gamefilter.enable")


def disable_standalone_gamefilter(manager_dir: str | None = None) -> bool:
    """Выключает отдельный GameFilter (маркер и режим TCP/UDP). Без перезапуска службы.

    True — маркера/режима нет или они успешно удалены; False — удалить не удалось.
    """
    if manager_dir is None:
        manager_dir = get_manager_dir()
    enable_path = get_game_filter_enable_file(manager_dir)
    ok = True
    try:
        os.remove(enable_path)
    except FileNotFoundError:
        pass
    except OSError as e:
        print(f"Не удалось удалить маркер GameFilter {enable_path}: {e}")
        ok = False
    remove_game_filter_protocol_mode_file(manager_dir)
    return ok


def get_game_filter_ports_file(manager_dir: str | None = None) -> str:
    if manager_dir is None:
        manager_dir = get_manager_dir()
    return os.path.join(manager_dir, "utils", GAMEFILTER_PORTS_NAME)


def normalize_game_filter_ports(value: str) -> str:
    """Проверяет список портов и возвращает канонический вид «1,1024-65535»."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[ \t]*[0-9]+(?:[ \t]*-[ \t]*[0-9]+)?(?:[ \t]*,[ \t]*[0-9]+(?:[ \t]*-[ \t]*[0-9]+)?)*[ \t]*",
        value,
    ):
        raise ValueError("Укажите порты или диапазоны через запятую, например 27000-27100.")
    parts: list[str] = []
    for item in value.split(","):
        numbers = [int(number.strip()) for number in item.split("-")]
        if any(number < 1 or number > 65535 for number in numbers):
            raise ValueError("Порты должны быть в диапазоне от 1 до 65535.")
        if len(numbers) == 2 and numbers[0] > numbers[1]:
            raise ValueError("Начало диапазона должно быть не больше конца.")
        parts.append("-".join(str(number) for number in numbers))
    return ",".join(parts)


def validate_game_filter_custom_ports(mode: str, ports: dict | None) -> dict | None:
    """Проверяет слоты портов под выбранный режим (both/tcp/udp)."""
    if mode not in _VALID_MODES:
        raise ValueError("Некорректный режим GameFilter.")
    if ports is None:
        return None
    if not isinstance(ports, dict) or any(key not in ("tcp", "udp") for key in ports):
        raise ValueError("Некорректные настройки портов GameFilter.")
    protocols = ("tcp", "udp") if mode == GAMEFILTER_PROTOCOL_BOTH else (mode,)
    result: dict[str, str] = {}
    for protocol in protocols:
        raw = ports.get(protocol)
        if raw is None or not str(raw).strip():
            raise ValueError(f"Заполните порты для {protocol.upper()}.")
        result[protocol] = normalize_game_filter_ports(str(raw))
    return result


def read_game_filter_custom_ports(manager_dir: str | None = None) -> dict | None:
    """Сохранённые пользовательские порты или None («без указания портов»)."""
    path = get_game_filter_ports_file(manager_dir)
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    result = {key: str(data[key]) for key in ("tcp", "udp") if key in data}
    if not result:
        return None
    # Некорректный файл — ошибка, а не «тихо 1024-65535»: иначе служба
    # запустится с портами, которых пользователь не выбирал.
    for key, value in result.items():
        result[key] = normalize_game_filter_ports(value)
    return result


def write_game_filter_custom_ports(ports: dict | None, manager_dir: str | None = None) -> None:
    """Атомарно пишет порты; None удаляет файл (возврат к 1024-65535)."""
    path = get_game_filter_ports_file(manager_dir)
    if ports is None:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump({"tcp": ports.get("tcp"), "udp": ports.get("udp")}, stream,
                      ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        try:
            os.remove(temporary)
        except OSError:
            pass
