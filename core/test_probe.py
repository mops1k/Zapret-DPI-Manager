"""Проверка достижимости цели с контролем полноты ответа.

Ключевая идея: «стратегия работает» — это когда сервер отдал тело целиком,
а не когда он ответил HTTP-кодом. При DPI-обрыве заголовки и часть тела
проходят, поэтому HEAD или проверка одного кода 200 дают ложное «работает»
(ровно так блокируется Telegram: рукопожатие проходит, данные рвутся).

Модуль не тянет новых зависимостей: используется системный curl, а признаком
обрыва служит код возврата 18 (partial transfer) и сверка размера с ожидаемым.

Причины сбоя классифицируются так же, как в NetFix Mobile, чтобы в отчёте
было видно «стратегия не работает» против «сеть/DNS сломаны».
"""

from __future__ import annotations

import asyncio
import json as _json
import shlex
import time
from pathlib import Path
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

DEFAULT_TIMEOUT = 5.0
DEFAULT_CONNECT_TIMEOUT = 1.0
DEFAULT_MAX_BYTES = 256 * 1024
#: Коды, означающие, что сервер ответил содержимым.
DEFAULT_SUCCESS_CODES = frozenset({200, 201, 202, 203, 204, 205, 206, 301, 302, 303, 304, 307, 308})
#: Коды, при которых тело может отсутствовать по протоколу.
NO_BODY_CODES = frozenset({204, 304})
#: Редиректы: тело по определению не несёт контента, но ответ получен.
#: Редиректы НЕ разворачиваются (-L): иначе youtu.be уводит на www.youtube.com,
#: где системный DNS отдаёт NXDOMAIN, и цель ложно считается недоступной.
REDIRECT_CODES = frozenset({301, 302, 303, 305, 307, 308})

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

#: Причины сбоя (строки — чтобы без потерь писать в JSON отчёта).
#: Интерфейс WARP и файл состояния: в full-туннеле IPv4 к YouTube часто
#: таймаутится, а IPv6 работает — жёсткий `-4` даёт ложные «провалы».
WARP_IFACE = "warp0"


def _warp_active() -> bool:
    """Признак включённого WARP (полный туннель)."""
    if not Path(f"/sys/class/net/{WARP_IFACE}").exists():
        return False
    try:
        text = (Path.home() / "Zapret_DPI_Manager" / "utils" / "warp.txt").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return False
    return any(line.strip().replace(" ", "") == "enabled=1" for line in text.splitlines())


REASON_OK = "ok"
REASON_DNS = "dns"
REASON_TIMEOUT = "timeout"
REASON_REFUSED = "refused"
REASON_RESET = "reset"
REASON_TLS = "tls"
REASON_INCOMPLETE = "incomplete"
REASON_HTTP = "http"
REASON_EMPTY = "empty"
REASON_ERROR = "error"


@dataclass
class ProbeResult:
    """Результат проверки одной цели."""

    url: str
    method: str = "GET"
    success: bool = False
    http_code: int = 0
    reason: str = REASON_ERROR
    detail: str = ""
    #: Время до первого байта ответа / полное время, мс.
    ttfb_ms: int = 0
    total_ms: int = 0
    #: Сколько байт реально получено и сколько ожидалось (0 — размер неизвестен).
    size: int = 0
    expected: int = 0
    stderr: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def complete(self) -> bool:
        """Тело получено полностью (или тело по протоколу отсутствует)."""
        return self.success and (
            self.http_code in NO_BODY_CODES
            or self.expected <= 0
            or self.size >= self.expected
        )


def _classify(returncode: int, stderr: str) -> str:
    text = (stderr or "").lower()
    if returncode == 18:
        return REASON_INCOMPLETE
    if returncode == 28:
        return REASON_TIMEOUT
    if returncode == 6:
        return REASON_DNS
    if returncode == 7:
        return REASON_REFUSED
    if returncode in (35, 51, 53, 54, 58, 59, 60, 64, 66, 77, 80, 83):
        return REASON_TLS
    if returncode in (52, 55, 56, 92):
        return REASON_RESET
    if "reset" in text:
        return REASON_RESET
    if "ssl" in text or "certificate" in text:
        return REASON_TLS
    if "could not resolve" in text or "name or service" in text:
        return REASON_DNS
    if "timed out" in text:
        return REASON_TIMEOUT
    return REASON_ERROR


def _num(value: str, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def build_argv(
    url: str,
    *,
    method: str = "GET",
    timeout: float = DEFAULT_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    extra_args: Optional[Sequence[str]] = None,
    ip_family: str = "ipv4",
) -> List[str]:
    """Собирает аргументы curl для проверки с чтением тела.

    ``Range`` ограничивает объём: сервер отдаёт 206 и ровно запрошенный кусок,
    поэтому обрыв тела виден по коду возврата 18 даже на многомегабайтных
    страницах. Серверы без поддержки Range отвечают 200 и полным телом — это
    тоже успех (проверяется по коду ответа).
    """
    argv = [
        "curl",
        "-sS",
        "-o",
        "/dev/null",
        "-k",
        "--connect-timeout",
        f"{connect_timeout:g}",
        "--max-time",
        f"{timeout:g}",
        "-A",
        USER_AGENT,
        "-w",
        "%{http_code}::%{time_starttransfer}::%{time_total}::%{size_download}::%{speed_download}",
    ]
    if ip_family == "ipv4":
        argv.append("-4")
    elif ip_family == "ipv6":
        argv.append("-6")
    if method.upper() == "HEAD":
        argv.append("-I")
    elif max_bytes > 0:
        argv += ["-r", f"0-{max_bytes - 1}"]
    if extra_args:
        argv.extend(str(arg) for arg in extra_args)
    argv.append(url)
    return argv


async def resolve_doh(host: str, timeout: float = 2.0) -> List[str]:
    """A-записи через DoH (параллельно по эндпоинтам, с кэшем).

    Возвращает IPv4-адреса в порядке ответа. Ошибки — пустой список.
    """
    now = time.monotonic()
    cached = _DOH_CACHE.get(host)
    if cached and now - cached[1] < DOH_CACHE_TTL:
        return list(cached[0])

    async def ask(endpoint: str, host_name: str, ip: str) -> List[str]:
        url = f"{endpoint}?name={host}&type=A"
        argv = [
            "curl", "-sS", "--connect-timeout", "2", "--max-time", f"{timeout:g}",
            "--resolve", f"{host_name}:443:{ip}",
            "-H", "accept: application/dns-json", url,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
        except Exception:  # noqa: BLE001
            return []
        try:
            data = _json.loads((stdout or b"").decode("utf-8", errors="replace"))
        except ValueError:
            return []
        answers = data.get("Answer") or []
        return [
            item.get("data")
            for item in answers
            if item.get("type") == 1 and item.get("data")
            and not str(item.get("data")).startswith("127.")
        ]

    tasks = [asyncio.create_task(ask(*endpoint)) for endpoint in DOH_ENDPOINTS]
    ips: List[str] = []
    try:
        for finished in asyncio.as_completed(tasks, timeout=timeout + 1.5):
            ips = await finished
            if ips:
                break
    except Exception:  # noqa: BLE001 - таймаут as_completed
        pass
    finally:
        for task in tasks:
            task.cancel()
    if ips:
        _DOH_CACHE[host] = (list(ips), now)
    return ips


def _host_port(url: str) -> Tuple[str, int]:
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.hostname or "", port


async def probe(
    url: str,
    *,
    method: str = "GET",
    timeout: float = DEFAULT_TIMEOUT,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    expected_codes: Optional[Sequence[int]] = None,
    extra_args: Optional[Sequence[str]] = None,
    doh_fallback: bool = True,
    ip_family: str | None = None,
) -> ProbeResult:
    """Проверяет URL с чтением тела; возвращает результат с причиной сбоя.

    ``ip_family``: "ipv4" (по умолчанию), "ipv6" или "any". При активном WARP
    форсировать IPv4 нельзя: в full-туннеле IPv4 к YouTube таймаутится, а
    браузер идёт по IPv6 — тестер показывал ложные «YouTube не работает».
    """
    # Ожидаемые коды приходят из EXPECTED_HTTP_CODES строками — приводим к int,
    # иначе сравнение с int-кодом curl всегда ложно (ложные «провалы»).
    codes = frozenset(int(code) for code in expected_codes) if expected_codes else DEFAULT_SUCCESS_CODES
    family = ip_family or ("any" if _warp_active() else "ipv4")
    argv = build_argv(
        url,
        method=method,
        timeout=timeout,
        connect_timeout=connect_timeout,
        max_bytes=max_bytes,
        extra_args=extra_args,
        ip_family=family,
    )
    result = ProbeResult(url=url, method=method.upper())
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
    except FileNotFoundError:
        result.reason = REASON_ERROR
        result.detail = "curl не найден"
        return result
    except Exception as exc:  # noqa: BLE001 - пробник не должен ронять тестер
        result.reason = REASON_ERROR
        result.detail = f"исключение: {exc}"
        return result

    output = (stdout or b"").decode("utf-8", errors="replace").strip()
    err = (stderr or b"").decode("utf-8", errors="replace").strip()
    result.stderr = err
    code = 0
    if "::" in output:
        parts = output.split("::")
        if len(parts) >= 5:
            code = _num(parts[0])
            result.ttfb_ms = _num(float(parts[1]) * 1000)
            result.total_ms = _num(float(parts[2]) * 1000)
            result.size = _num(parts[3])
    result.http_code = code

    if process.returncode != 0:
        result.reason = _classify(process.returncode, err)
        result.detail = _describe(result.reason, code, result.size, err)
        # Сетевой сбой на IPv4: пробуем «любой» стек (IPv6 может работать,
        # особенно в WARP). DNS/refused/reset покрывает DoH-ветка ниже.
        if (
            family == "ipv4"
            and not extra_args
            and result.reason in (REASON_TIMEOUT, REASON_REFUSED, REASON_RESET)
        ):
            retry = await probe(
                url,
                method=method,
                timeout=timeout,
                connect_timeout=connect_timeout,
                max_bytes=max_bytes,
                expected_codes=expected_codes,
                extra_args=None,
                doh_fallback=doh_fallback,
                ip_family="any",
            )
            if retry.success:
                retry.detail = (retry.detail or "") + " (IPv4 не ответил, сработал IPv6)"
                return retry
        # DNS-блокировка: системный резолвер отдал отказ, браузер в такой сети
        # идёт через DoH. Повторяем запрос на IP из DoH, сохраняя SNI.
        # Таймаут тоже повод: системный DNS мог вернуть подменённый IP,
        # к которому соединение не устанавливается.
        if doh_fallback and not extra_args and method != "HEAD" and result.reason in (
            REASON_DNS,
            REASON_REFUSED,
            REASON_RESET,
            REASON_TIMEOUT,
        ):
            host, port = _host_port(url)
            if host:
                ips = await resolve_doh(host)
                retry_timeout = min(timeout, 3.0)
                for ip in ips[:2]:
                    retry = await probe(
                        url,
                        method=method,
                        timeout=retry_timeout,
                        connect_timeout=connect_timeout,
                        max_bytes=max_bytes,
                        expected_codes=expected_codes,
                        extra_args=[f"--resolve", f"{host}:{port}:{ip}"],
                        doh_fallback=False,
                    )
                    if retry.success:
                        retry.detail = f"{retry.detail} (через DoH {ip})"
                        retry.extra["doh_ip"] = ip
                        return retry
                if ips:
                    result.detail = (
                        f"{result.detail} (DoH: {len(ips)} IP, ни один не прошёл)"
                    )
        return result

    if code == 0:
        result.reason = REASON_EMPTY
        result.detail = "curl завершился без кода ответа"
        return result

    result.expected = result.size if code == 206 else 0
    if code in codes:
        # HEAD и редиректы тела не приносят по определению — достаточно кода.
        if (
            code in NO_BODY_CODES
            or code in REDIRECT_CODES
            or result.method == "HEAD"
            or result.size > 0
        ):
            result.success = True
            result.reason = REASON_OK
            result.detail = f"HTTP {code}, {result.size} Б, TTFB {result.ttfb_ms} мс"
        else:
            result.reason = REASON_EMPTY
            result.detail = f"HTTP {code}, пустое тело"
        return result

    if 200 <= code < 400:
        # Редирект/частичный ответ без тела: для целей тестера это не подтверждение.
        result.reason = REASON_EMPTY
        result.detail = f"HTTP {code}, тело не получено"
        return result

    result.reason = REASON_HTTP
    result.detail = _describe(result.reason, code, result.size, err)
    return result


def _describe(reason: str, code: int, size: int, stderr: str) -> str:
    labels = {
        REASON_DNS: "DNS не резолвится",
        REASON_TIMEOUT: "таймаут",
        REASON_REFUSED: "соединение отклонено",
        REASON_RESET: "сброс соединения",
        REASON_TLS: "ошибка TLS",
        REASON_INCOMPLETE: "тело ответа оборвано",
        REASON_HTTP: f"HTTP {code}",
        REASON_EMPTY: "пустой ответ",
        REASON_ERROR: "ошибка curl",
    }
    text = labels.get(reason, reason)
    if reason == REASON_INCOMPLETE and size:
        text = f"тело оборвано на {size} Б"
    if stderr:
        short = stderr.splitlines()[0][:160]
        return f"{text} ({short})"
    return text


#: DoH-эндпоинты (JSON API). Системный DNS в сетях с блокировками отдаёт
#: NXDOMAIN для части доменов, а браузеры обходят это через DoH — тестеру
#: нужен тот же путь, иначе «стратегия не работает» на самом деле про DNS.
#: (URL, host для SNI, IP): резолвим по IP, чтобы DoH не зависел от того же
#: системного DNS, который и отдаёт NXDOMAIN.
DOH_ENDPOINTS = (
    ("https://cloudflare-dns.com/dns-query", "cloudflare-dns.com", "1.1.1.1"),
    ("https://dns.google/resolve", "dns.google", "8.8.8.8"),
    ("https://dns.quad9.net/dns-query", "dns.quad9.net", "9.9.9.9"),
)
DOH_CACHE_TTL = 300.0
_DOH_CACHE: Dict[str, Tuple[List[str], float]] = {}

PLAYER_URL = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"
PLAYER_CLIENT = {
    "client": {
        "clientName": "IOS",
        "clientVersion": "20.10.4",
        "deviceMake": "Apple",
        "deviceModel": "iPhone16,2",
        "osName": "iPhone",
        "osVersion": "18.3.2.22D82",
        "hl": "en",
        "gl": "US",
    }
}
PLAYER_UA = "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)"
VIDEO_PROBE_ID = "jNQXAC9IVRw"


def _pick_video_url(player_json: dict, min_bytes: int) -> Optional[str]:
    """Выбирает самую лёгкую видеодорожку не меньше min_bytes."""
    status = (player_json.get("playabilityStatus") or {}).get("status")
    if status != "OK":
        return None
    formats = (player_json.get("streamingData") or {}).get("adaptiveFormats") or []
    best: Optional[tuple] = None
    for fmt in formats:
        mime = str(fmt.get("mimeType") or "")
        url = fmt.get("url") or ""
        if not mime.startswith("video/") or not url:
            continue
        try:
            length = int(fmt.get("contentLength") or 0)
            bitrate = int(fmt.get("bitrate") or 0)
        except (TypeError, ValueError):
            continue
        if length < min_bytes:
            continue
        if best is None or bitrate < best[0]:
            best = (bitrate, url)
    return best[1] if best else None


async def probe_video(
    *,
    video_id: str = VIDEO_PROBE_ID,
    bytes_wanted: int = 64 * 1024,
    timeout: float = 6.0,
    player_url: str = PLAYER_URL,
) -> ProbeResult:
    """Проба видеопотока: player API → Range-запрос к googlevideo.

    Проверяет то, что не видно по HTTP-коду главной страницы: реальную
    доставку медиа. Ошибки player API (нет ссылки, статус плеера) — провал
    с причиной, а не исключение.
    """
    import json as _json

    payload = _json.dumps({"videoId": video_id, "context": PLAYER_CLIENT})
    family = "any" if _warp_active() else "ipv4"
    argv = [
        "curl", "-sS", "-L", "-k",
        *(["-4"] if family == "ipv4" else []),
        "--connect-timeout", "1.5", "--max-time", f"{timeout:g}",
        "-A", PLAYER_UA,
        "-H", "Content-Type: application/json",
        "-H", "X-YouTube-Client-Name: 5",
        "-H", "X-YouTube-Client-Version: 20.10.4",
        "--data-binary", payload,
        "-w", "\n%{http_code}",
        player_url,
    ]
    result = ProbeResult(url=player_url, method="POST", reason=REASON_ERROR)
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
    except Exception as exc:  # noqa: BLE001
        result.detail = f"player: {exc}"
        return result

    text = (stdout or b"").decode("utf-8", errors="replace")
    err = (stderr or b"").decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        result.reason = _classify(proc.returncode, err)
        result.detail = _describe(result.reason, 0, 0, err)
        return result

    body, _, code_text = text.rpartition("\n")
    try:
        code = int(code_text.strip())
    except ValueError:
        code = 0
    result.http_code = code
    if code != 200:
        result.reason = REASON_HTTP
        result.detail = f"player: HTTP {code}"
        return result
    try:
        player = _json.loads(body)
    except ValueError:
        result.reason = REASON_ERROR
        result.detail = "player: не JSON"
        return result

    video_url = _pick_video_url(player, bytes_wanted)
    if not video_url:
        result.reason = REASON_EMPTY
        status = (player.get("playabilityStatus") or {}).get("status") or "без ссылки"
        result.detail = f"player: {status}"
        return result

    stream = await probe_stream(video_url, bytes_wanted=bytes_wanted, timeout=timeout)
    stream.extra["player_url"] = player_url
    stream.extra["video_url"] = video_url
    return stream


async def probe_stream(
    url: str,
    *,
    bytes_wanted: int = 64 * 1024,
    timeout: float = DEFAULT_TIMEOUT,
    extra_args: Optional[Sequence[str]] = None,
) -> ProbeResult:
    """Проверяет, что с URL можно получить фрагмент тела заданного размера.

    Используется для «видео-пробы»: 64–128 КБ с googlevideo должны прийти
    полностью, иначе стратегия считается нерабочей для медиа.
    """
    result = await probe(
        url,
        timeout=timeout,
        max_bytes=bytes_wanted,
        expected_codes=(200, 206),
        extra_args=extra_args,
    )
    result.expected = bytes_wanted
    if result.success and result.size < bytes_wanted:
        result.success = False
        result.reason = REASON_INCOMPLETE
        result.detail = f"получено {result.size} из {bytes_wanted} Б"
    elif result.success:
        result.detail = f"{result.size} Б, TTFB {result.ttfb_ms} мс, {result.total_ms} мс"
    return result


def shell_preview(argv: Sequence[str]) -> str:
    """Строка команды для логов (без мусора и лишних кавычек)."""
    return " ".join(shlex.quote(str(part)) for part in argv)
