#!/usr/bin/env python3
"""Офлайн-стенд core/test_probe.py: полное, оборванное и медленное тело.

Проверяет, что «успех» означает дочитанное тело, а обрыв (curl rc 18)
и таймаут (rc 28) классифицируются как incomplete/timeout, а не как успех.
Сеть не нужна: сервер поднимается на 127.0.0.1 со случайным портом.

Запуск: python3 tools/check_probe.py
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import test_probe  # noqa: E402

BODY = b"z" * 8192
TRUNCATED_DECLARED = 100_000


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D401 - тишина в стенде
        return

    def _body(self, code: int, body: bytes, declared: int | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(declared if declared is not None else len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if path == "/player":
            payload = {
                "playabilityStatus": {"status": "OK"},
                "streamingData": {
                    "adaptiveFormats": [
                        {"mimeType": "video/mp4", "url": self.server.base_url + "/video",
                         "contentLength": "200000", "bitrate": 120},
                        {"mimeType": "video/mp4", "url": self.server.base_url + "/video",
                         "contentLength": "200000", "bitrate": 90},
                        {"mimeType": "audio/mp4", "url": self.server.base_url + "/video",
                         "contentLength": "200000", "bitrate": 50},
                    ]
                },
            }
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/player-empty":
            body = json.dumps({"playabilityStatus": {"status": "OK"}, "streamingData": {}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._body(404, b"unknown")

    def do_GET(self):  # noqa: N802 - имя задаёт http.server
        path = self.path.split("?")[0]
        if path == "/video":
            self._body(200, b"v" * (256 * 1024))
        elif path == "/ok":
            self._body(200, BODY)
        elif path == "/empty":
            self._body(204, b"")
        elif path == "/404":
            self._body(404, b"not found")
        elif path == "/truncated":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(TRUNCATED_DECLARED))
            self.end_headers()
            self.wfile.write(b"x" * 100)
            self.wfile.flush()
            # Обрываем соединение, не дослав объявленный Content-Length.
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.close_connection = True
        elif path == "/redirect":
            self.send_response(303)
            self.send_header("Location", "/ok")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/slow":
            time.sleep(3)
            self._body(200, BODY)
        else:
            self._body(404, b"unknown")

    def do_HEAD(self):  # noqa: N802
        path = self.path.split("?")[0]
        code = 200 if path in ("/ok", "/slow", "/truncated") else 404
        self.send_response(code)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()


def start_server() -> Tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    server.base_url = base  # type: ignore[attr-defined]
    return server, base


async def run_checks(base: str) -> List[Tuple[str, bool, str]]:
    checks: List[Tuple[str, bool, str]] = []

    async def expect(name, url, ok, reason, *, method="GET", timeout=4.0,
                     max_bytes=test_probe.DEFAULT_MAX_BYTES, expected=None):
        result = await test_probe.probe(
            url, method=method, timeout=timeout, max_bytes=max_bytes,
            expected_codes=expected,
        )
        passed = result.success is ok and result.reason == reason
        detail = (
            f"success={result.success} reason={result.reason} "
            f"code={result.http_code} size={result.size} ({result.detail})"
        )
        checks.append((name, passed, detail))

    await expect("полное тело → ok", f"{base}/ok", True, test_probe.REASON_OK)
    await expect("HEAD 200 → ok без тела", f"{base}/ok", True, test_probe.REASON_OK, method="HEAD")
    await expect("204 → ok без тела", f"{base}/empty", True, test_probe.REASON_OK)
    # EXPECTED_HTTP_CODES в strategy_tester хранит строки: int-код curl должен
    # совпадать со строковым ожиданием, иначе 204/404 ложно считаются провалом.
    await expect(
        "строковый ожидаемый код 204 → ok",
        f"{base}/empty", True, test_probe.REASON_OK, expected={"204"},
    )
    await expect("404 → http", f"{base}/404", False, test_probe.REASON_HTTP)
    await expect("оборванное тело → incomplete", f"{base}/truncated", False, test_probe.REASON_INCOMPLETE)
    await expect("медленный ответ → timeout", f"{base}/slow", False, test_probe.REASON_TIMEOUT, timeout=1.0)
    await expect("закрытый порт → refused", "http://127.0.0.1:1/", False, test_probe.REASON_REFUSED, timeout=1.0)
    await expect("нерезолвящийся домен → dns", "http://nonexistent.invalid/", False, test_probe.REASON_DNS)

    stream_ok = await test_probe.probe_stream(f"{base}/ok", bytes_wanted=4096, timeout=4.0)
    checks.append(
        (
            "фрагмент 4 КБ получен",
            stream_ok.success and stream_ok.size >= 4096,
            f"success={stream_ok.success} size={stream_ok.size} reason={stream_ok.reason}",
        )
    )
    # Редирект не разворачивается: youtu.be отвечает 303 на www.youtube.com,
    # и с -L цель ложно проваливалась на DNS второго хоста.
    redirect = await test_probe.probe(f"{base}/redirect", timeout=4)
    checks.append(
        (
            "редирект не разворачивается → 303 считается успехом",
            redirect.success and redirect.http_code == 303,
            f"success={redirect.success} code={redirect.http_code} reason={redirect.reason}",
        )
    )

    # DoH-fallback: системный DNS не знает домен, резолвер подменён заглушкой,
    # запрос должен пройти на 127.0.0.1 с сохранением SNI/Host.
    original_doh = test_probe.resolve_doh

    async def fake_doh(host, timeout=2.0):
        return ["127.0.0.1"]

    test_probe.resolve_doh = fake_doh
    try:
        port = base.rsplit(":", 1)[1]
        doh_result = await test_probe.probe(
            f"http://doh-fallback.invalid:{port}/ok", timeout=4
        )
    finally:
        test_probe.resolve_doh = original_doh
    checks.append(
        (
            "DoH-fallback при DNS-отказе",
            doh_result.success and doh_result.extra.get("doh_ip") == "127.0.0.1",
            f"success={doh_result.success} reason={doh_result.reason} "
            f"doh={doh_result.extra.get('doh_ip')}",
        )
    )

    video = await test_probe.probe_video(
        bytes_wanted=64 * 1024, timeout=4.0, player_url=f"{base}/player"
    )
    checks.append(
        (
            "видео-проба: player API + фрагмент googlevideo",
            video.success and video.size >= 64 * 1024,
            f"success={video.success} size={video.size} reason={video.reason} ({video.detail})",
        )
    )
    video_empty = await test_probe.probe_video(
        bytes_wanted=64 * 1024, timeout=4.0, player_url=f"{base}/player-empty"
    )
    checks.append(
        (
            "видео-проба: нет ссылки на поток → пусто",
            not video_empty.success and video_empty.reason == test_probe.REASON_EMPTY,
            f"success={video_empty.success} reason={video_empty.reason}",
        )
    )
    stream_bad = await test_probe.probe_stream(f"{base}/truncated", bytes_wanted=64 * 1024, timeout=4.0)
    checks.append(
        (
            "оборванный фрагмент → incomplete",
            not stream_bad.success and stream_bad.reason == test_probe.REASON_INCOMPLETE,
            f"success={stream_bad.success} reason={stream_bad.reason} size={stream_bad.size}",
        )
    )
    return checks


def main() -> int:
    server, base = start_server()
    try:
        checks = asyncio.run(run_checks(base))
    finally:
        server.shutdown()
        server.server_close()

    failed = [item for item in checks if not item[1]]
    for name, passed, detail in checks:
        print(f"{'OK  ' if passed else 'FAIL'} {name}: {detail}")
    print(f"\n{len(checks) - len(failed)}/{len(checks)} проверок прошло")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
