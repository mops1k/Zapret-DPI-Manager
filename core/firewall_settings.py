"""Выбор сетевого бэкенда zapret (nftables/iptables) и его сохранение.

Явный выбор пользователя живёт в ``/opt/zapret/FWTYPE.user`` и обязан совпадать
с действующим ``/opt/zapret/FWTYPE`` (starter.sh проверяет это при старте).
Переключение транзакционное: при ошибке применения возвращаются прежние
настройки, а работавшая служба — в рабочее состояние.

Модуль не зависит от Qt: привилегированные команды идут через
``core.sudo_helper.run_sudo``, состояние службы — через ``ServiceManager``.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from core.service_manager import ServiceManager
from core.sudo_helper import run_sudo

BACKENDS = ("nftables", "iptables")
DEFAULT_BACKEND = "nftables"
BACKEND_TITLES = {
    "nftables": "nftables (рекомендуется)",
    "iptables": "iptables (совместимость)",
}

FWTYPE_PATH = Path("/opt/zapret/FWTYPE")
FWTYPE_USER_PATH = Path("/opt/zapret/FWTYPE.user")
STATE_MARKER = Path("/run/zapret/firewall-backend")

BACKEND_TOOLS = {
    "nftables": ("nft",),
    "iptables": ("iptables", "ip6tables"),
}


class FirewallSettingsError(RuntimeError):
    """Ошибка чтения или применения выбора фаервола."""


@dataclass
class _State:
    installed: bool = False
    configured: str | None = None
    explicit: bool = False
    service_active: bool = False
    active: str | None = None
    available: dict[str, bool] | None = None
    error: str = ""


def available_backends(which=shutil.which) -> dict[str, bool]:
    return {
        name: all(which(tool) for tool in tools)
        for name, tools in BACKEND_TOOLS.items()
    }


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _service_active() -> bool:
    try:
        return ServiceManager().get_service_status() == "active"
    except Exception:  # noqa: BLE001 - состояние недоступно, считаем выключенной
        return False


class FirewallSettings:
    """Чтение состояния и транзакционное переключение бэкенда."""

    def __init__(self, runner=run_sudo, service=None, which=shutil.which):
        self._run = runner
        self._service = service or ServiceManager()
        self._which = which

    def _command(self, argv: list[str], timeout: float = 60):
        try:
            return self._run(argv, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - ошибка запуска sudo
            raise FirewallSettingsError(f"Не удалось выполнить {argv[0]}: {exc}") from exc

    def _write_choice(self, backend: str, explicit: bool) -> None:
        if backend not in BACKENDS:
            raise FirewallSettingsError(f"Неизвестный бэкенд: {backend}")
        script = f"printf '%s\\n' '{backend}' > {FWTYPE_PATH}"
        if explicit:
            script += f" && printf '%s\\n' '{backend}' > {FWTYPE_USER_PATH}"
        else:
            script += f" && rm -f {FWTYPE_USER_PATH}"
        code, _out, err = self._command(["bash", "-c", script])
        if code != 0:
            raise FirewallSettingsError(
                "Не удалось записать FWTYPE: " + (err.strip() or "нет ответа")
            )

    def _restore(self, configured: str | None, explicit: bool) -> None:
        if not configured:
            return
        try:
            self._write_choice(configured, explicit)
        except FirewallSettingsError:
            pass

    def read_state(self) -> dict:
        state = _State()
        state.available = available_backends(self._which)
        state.installed = FWTYPE_PATH.is_file()
        configured = _read_text(FWTYPE_PATH)
        if configured in BACKENDS:
            state.configured = configured
        elif state.installed:
            state.error = "Некорректный FWTYPE: ожидается nftables или iptables"
        explicit = _read_text(FWTYPE_USER_PATH)
        if explicit is not None:
            if explicit not in BACKENDS:
                state.error = "Некорректный FWTYPE.user: ожидается nftables или iptables"
            elif explicit != configured:
                state.error = "FWTYPE.user не совпадает с FWTYPE"
            else:
                state.explicit = True
        state.service_active = _service_active()
        if state.service_active:
            marker = _read_text(STATE_MARKER)
            if marker in BACKENDS:
                state.active = marker
        return {
            "installed": state.installed,
            "configured": state.configured,
            "configuredTitle": BACKEND_TITLES.get(state.configured or "", ""),
            "explicit": state.explicit,
            "serviceActive": state.service_active,
            "active": state.active,
            "activeTitle": BACKEND_TITLES.get(state.active or "", ""),
            "available": state.available or {},
            "default": DEFAULT_BACKEND,
            "error": state.error,
        }

    def apply(self, backend: str) -> tuple[bool, str, dict]:
        """Переключает бэкенд. Возвращает (ok, сообщение, новое состояние)."""
        backend = (backend or "").strip().lower()
        if backend not in BACKENDS:
            return False, f"Неизвестный фаервол: {backend}", self.read_state()
        available = available_backends(self._which)
        if not available.get(backend):
            return False, f"Фаервол {backend} недоступен: нет команды {BACKEND_TOOLS[backend][0]}", self.read_state()

        before = self.read_state()
        if backend == before.get("configured"):
            return True, f"Фаервол {backend} уже выбран", before

        was_active = bool(before.get("serviceActive"))
        try:
            self._write_choice(backend, explicit=True)
        except FirewallSettingsError as exc:
            self._restore(before.get("configured"), bool(before.get("explicit")))
            return False, str(exc), self.read_state()

        if was_active:
            ok, message = self._service.restart_service()
            if not ok:
                self._restore(before.get("configured"), bool(before.get("explicit")))
                self._service.restart_service()
                return (
                    False,
                    "Не удалось перезапустить zapret с новым фаерволом: "
                    + _shorten(message)
                    + ". Прежний выбор восстановлен.",
                    self.read_state(),
                )
            state = self.read_state()
            if state.get("active") != backend:
                self._restore(before.get("configured"), bool(before.get("explicit")))
                self._service.restart_service()
                return (
                    False,
                    "Служба не подтвердила новый фаервол. Прежний выбор восстановлен.",
                    self.read_state(),
                )
            return True, f"Фаервол переключён на {backend}, zapret перезапущен", state

        return True, f"Фаервол {backend} сохранён; применится при следующем запуске zapret", self.read_state()


def _shorten(message: str, limit: int = 200) -> str:
    text = " ".join(str(message or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
