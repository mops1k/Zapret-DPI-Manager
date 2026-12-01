import asyncio
import subprocess
import json
import time
import shutil
import tempfile
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Tuple, Optional
import re
import os
import shlex
from core.strategy_data import natural_sort_key
from core.sudo_helper import run_sudo
from core import test_probe

# Коды, означающие, что сервер ответил (403/404/405 сюда не входят: они не
# доказывают доступность ресурса).
DEFAULT_SUCCESS_CODES = {"200", "204", "301", "302", "303", "304", "307", "308"}

# Цели, для которых «неуспешный» код на самом деле ожидаем.
# 204 у YouTubeVideoRedirect и GoogleGstatic — маячки generate_204: корни
# redirector.googlevideo.com и www.gstatic.com отдают 404, а curl идёт с -L,
# поэтому ожидать 30x бессмысленно (финальный код — не 30x).
# Decky_loader_official не поддерживает HEAD (405), GET отдаёт 200.
EXPECTED_HTTP_CODES = {
    "generate_204": {"204"},
    # 400 от googleapis — тоже ответ сервера (неверный тестовый ключ),
    # то есть запрос дошёл; 404 сохранён для совместимости.
    "YouTube_API": {"400", "404"},
    "DiscordUpdates": {"404"},
    "YouTubeVideoRedirect": {"204"},
    "GoogleGstatic": {"204"},
    "Decky_loader_official": {"405"},
}

def strategy_rank_key(item: dict) -> tuple:
    """Единый порядок «от лучшей к худшей» для отчёта и выбора в интерфейсе.

    Критерии (по указанию пользователя): (1) полнота прогона, (2) доступность —
    сколько целей реально открылось, (3) приоритетные сервисы YouTube/Discord/
    Telegram, (4) среди равных — меньшая латентность, (5) доля, (6) всего целей.
    """
    successful = int(item.get("successful", 0) or 0)
    total = int(item.get("total", 0) or item.get("total_targets", 0) or 0)
    passed = sum(
        1
        for key in ("youtube_passed", "discord_passed", "telegram_passed")
        if item.get(key) is True
    )
    latency = int(item.get("avg_ms", 0) or 0)
    latency_key = latency if latency > 0 else 10 ** 9
    rate = float(item.get("success_rate", 0) or 0)
    return (
        1 if item.get("phase") == "full" else 0,
        successful,
        passed,
        -latency_key,
        round(rate, 1),
        total,
    )


class StrategyTester:
    """
    Класс для автоматического тестирования различных стратегий обхода блокировок
    """

    #: Пауза после подтверждённого перезапуска nfqws: правилам NFQUEUE нужно
    #: встать до первых пакетов теста (раньше здесь стояли 5 секунд).
    NFQWS_SETTLE_SECONDS = 1.5

    def __init__(self, project_root: str, sudo_password: Optional[str] = None):
        self.project_root = Path(project_root)
        self.sudo_password = sudo_password
        self.config_path = self.project_root / "config.txt"
        self.stop_requested = False

        # Пути к файлам
        self.files_dir = self.project_root / "files"
        self.lists_dir = self.files_dir / "lists"
        self.strategies_dir = self.files_dir / "strategy"
        self.utils_dir = self.project_root / "utils"
        self.reports_dir = self.utils_dir / "reports"

        # Создаем необходимые директории
        self.reports_dir.mkdir(exist_ok=True)

        # Результаты тестирования
        self.results = []
        #: Проверять видеопоток у финалистов (не влияет на pass/fail).
        self.video_probe = True

    @staticmethod
    def _probe_to_result(probe, protocol: str = "") -> Dict:
        """Переводит ProbeResult в словарь, совместимый с прежними полями."""
        return {
            "success": probe.success,
            "blocked": probe.reason in (test_probe.REASON_RESET, test_probe.REASON_TLS),
            "http_code": probe.http_code,
            "time_taken": f"{probe.total_ms / 1000:.2f}" if probe.total_ms else "0",
            "ttfb_ms": probe.ttfb_ms,
            "total_ms": probe.total_ms,
            "size": probe.size,
            "reason": probe.reason,
            "details": probe.detail,
            "raw_output": probe.stderr,
            "protocol": protocol or ("HTTP" if probe.method == "GET" else probe.method),
        }

    def stop_testing(self):
        """
        Устанавливает флаг остановки тестирования
        """
        self.stop_requested = True
        print("⚠️  Получен запрос на остановку тестирования...")

    def _run_command(self, command: str, use_sudo: bool = False, timeout: int = 10) -> Tuple[bool, str]:
        """Выполняет команду; при use_sudo — через sudo -A (пароль спрашивает askpass)."""
        try:
            if use_sudo:
                code, out, err = run_sudo(shlex.split(command), timeout=timeout)
                if code == 0:
                    return True, (out or "").strip()
                return False, (err or out or "").strip()

            result = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout
            )

            if result.returncode == 0:
                return True, result.stdout.strip()
            else:
                return False, result.stderr.strip()

        except subprocess.TimeoutExpired:
            return False, "Таймаут выполнения команды"
        except Exception as e:
            return False, str(e)

    def _load_targets(self, mode: str = "standard") -> List[Dict]:
        """
        Загружает цели для тестирования
        """

        if mode == "dpi":
            # DPI-цели
            dpi_targets = [
                {"name": "US.Cloudflare.1", "url": "https://cdn.cookielaw.org/scripttemplates/202501.2.0/otBannerSdk.js", "ping_only": False},
                {"name": "US.Cloudflare.2", "url": "https://genshin.jmp.blue/characters/all#", "ping_only": False},
                {"name": "US.Cloudflare.3", "url": "https://api.frankfurter.dev/v1/2000-01-01..2002-12-31", "ping_only": False},
                {"name": "US.DigitalOcean", "url": "https://genderize.io/", "ping_only": False},
                {"name": "DE.Hetzner.1", "url": "https://j.dejure.org/jcg/doctrine/doctrine_banner.webp", "ping_only": False},
                {"name": "FI.Hetzner.2", "url": "https://tcp1620-01.dubybot.live/1MB.bin", "ping_only": False},
                {"name": "FI.Hetzner.3", "url": "https://tcp1620-02.dubybot.live/1MB.bin", "ping_only": False},
                {"name": "FI.Hetzner.4", "url": "https://tcp1620-05.dubybot.live/1MB.bin", "ping_only": False},
                {"name": "FI.Hetzner.5", "url": "https://tcp1620-06.dubybot.live/1MB.bin", "ping_only": False},
                {"name": "FR.OVH.1", "url": "https://eu.api.ovh.com/console/rapidoc-min.js", "ping_only": False},
                {"name": "FR.OVH.2", "url": "https://ovh.sfx.ovh/10M.bin", "ping_only": False},
                {"name": "SE.Oracle", "url": "https://oracle.sfx.ovh/10M.bin", "ping_only": False},
                {"name": "DE.AWS.1", "url": "https://tms.delta.com/delta/dl_anderson/Bootstrap.js", "ping_only": False},
                {"name": "US.AWS.2", "url": "https://corp.kaltura.com/wp-content/cache/min/1/wp-content/themes/airfleet/dist/styles/theme.css", "ping_only": False},
                {"name": "US.GoogleCloud", "url": "https://api.usercentrics.eu/gvl/v3/en.json", "ping_only": False},
                {"name": "US.Fastly.1", "url": "https://openoffice.apache.org/images/blog/rejected.png", "ping_only": False},
                {"name": "US.Fastly.2", "url": "https://www.juniper.net/etc.clientlibs/juniper/clientlibs/clientlib-site/resources/fonts/lato/Lato-Regular.woff2", "ping_only": False},
                {"name": "PL.Akamai.1", "url": "https://www.lg.com/lg5-common-gp/library/jquery.min.js", "ping_only": False},
                {"name": "PL.Akamai.2", "url": "https://media-assets.stryker.com/is/image/stryker/gateway_1?$max_width_1410$", "ping_only": False},
                {"name": "US.CDN77", "url": "https://cdn.eso.org/images/banner1920/eso2520a.jpg", "ping_only": False},
                {"name": "DE.Contabo", "url": "https://cloudlets.io/wp-content/themes/Avada/includes/lib/assets/fonts/fontawesome/webfonts/fa-solid-900.woff2", "ping_only": False},
                {"name": "FR.Scaleway", "url": "https://renklisigorta.com.tr/teklif-al", "ping_only": False},
                {"name": "US.Constant", "url": "https://cdn.xuansiwei.com/common/lib/font-awesome/4.7.0/fontawesome-webfont.woff2?v=4.7.0", "ping_only": False},
            ]
            return dpi_targets

        elif mode == "YouTube/Discord":
            # Режим только YouTube/Discord
            return self._load_youtube_discord_targets()

        else:
            # Стандартные цели из test_targets.txt
            return self._load_standard_targets()

    def _load_youtube_discord_targets(self) -> List[Dict]:
        """Загружает только цели связанные с YouTube и Discord"""
        targets = []
        targets_file = self.utils_dir / "test_targets.txt"

        if not targets_file.exists():
            return [
                {"name": "YouTubeWeb", "url": "https://www.youtube.com", "ping_target": "www.youtube.com", "ping_only": False},
                {"name": "DiscordMain", "url": "https://discord.com", "ping_target": "discord.com", "ping_only": False}
            ]

        with open(targets_file, 'r', encoding='utf-8') as f:
            current_section = None

            for line in f:
                line = line.strip()

                # Определяем секцию
                if line.startswith('###'):
                    current_section = line.replace('###', '').strip().lower()
                    continue

                # Пропускаем пустые строки и комментарии
                if not line or line.startswith('#'):
                    continue

                # Парсим строки вида: Name = "value"
                match = re.match(r'^\s*([A-Za-z0-9_]+)\s*=\s*"(.+)"\s*$', line)
                if match:
                    name = match.group(1)
                    value = match.group(2)

                    # Проверяем, относится ли цель к секциям YouTube, Discord или Telegram
                    should_include = False

                    # Проверка по секции
                    if current_section and (
                        'youtube' in current_section
                        or 'discord' in current_section
                        or 'telegram' in current_section
                    ):
                        should_include = True

                    # Проверка по имени (дополнительная безопасность)
                    name_lower = name.lower()
                    if 'youtube' in name_lower or 'discord' in name_lower or 'telegram' in name_lower:
                        should_include = True

                    # Проверка по URL значению
                    value_lower = value.lower()
                    if 'youtube' in value_lower or 'youtu.be' in value_lower or 'youtube.com' in value_lower:
                        should_include = True
                    elif 'discord' in value_lower or 'discordapp.com' in value_lower:
                        should_include = True
                    elif 'telegram' in value_lower or 'telesco.pe' in value_lower or value_lower.startswith('https://t.me'):
                        should_include = True

                    # Также включаем generate_204 (хотя он не содержит youtube в названии, но связан с YouTube)
                    if name.lower() == 'generate_204':
                        should_include = True

                    if should_include:
                        if value.upper().startswith('PING:'):
                            ping_target = value[5:].strip()
                            targets.append({
                                "name": name,
                                "ping_target": ping_target,
                                "ping_only": True
                            })
                        else:
                            try:
                                from urllib.parse import urlparse
                                parsed = urlparse(value)
                                ping_target = parsed.hostname or value
                            except Exception:
                                ping_target = value

                            targets.append({
                                "name": name,
                                "url": value,
                                "ping_target": ping_target,
                                "ping_only": False
                            })

        # Сортируем: сначала YouTube цели, потом Discord, затем Telegram
        youtube_targets = []
        discord_targets = []
        telegram_targets = []

        for target in targets:
            name_lower = target['name'].lower()
            if 'youtube' in name_lower:
                youtube_targets.append(target)
            elif 'discord' in name_lower:
                discord_targets.append(target)
            elif 'telegram' in name_lower:
                telegram_targets.append(target)
            else:
                # Для целей без явного указания в имени (например, generate_204)
                # смотрим по URL или добавляем в начало
                url_lower = target.get('url', '').lower()
                if 'youtube' in url_lower:
                    youtube_targets.append(target)
                elif 'discord' in url_lower:
                    discord_targets.append(target)
                elif 'telegram' in url_lower or 'telesco.pe' in url_lower:
                    telegram_targets.append(target)
                else:
                    # generate_204 добавляем к YouTube целям
                    youtube_targets.append(target)

        sorted_targets = youtube_targets + discord_targets + telegram_targets

        if not sorted_targets:
            sorted_targets = [
                {"name": "YouTubeWeb", "url": "https://www.youtube.com", "ping_target": "www.youtube.com", "ping_only": False},
                {"name": "DiscordMain", "url": "https://discord.com", "ping_target": "discord.com", "ping_only": False},
                {"name": "TelegramWeb", "url": "https://web.telegram.org", "ping_target": "web.telegram.org", "ping_only": False}
            ]

        print(
            f"  Загружено YouTube целей: {len(youtube_targets)}, "
            f"Discord целей: {len(discord_targets)}, "
            f"Telegram целей: {len(telegram_targets)}"
        )

        return sorted_targets

    async def _rutracker_test(self, target: Dict, result: Dict) -> Dict:
        """Проверка Rutracker как в браузере: https-страница с телом.

        Раньше успех определялся по заголовку ``Connection: keep-alive``
        у http-редиректа 301 — это подтверждало только ответ Cloudflare на
        порт 80 и не проверяло https-страницу, которая в браузере не
        открывалась. Теперь основной критерий — полный ответ https-страницы,
        а Connection остаётся справочной строкой.
        """
        url = target.get("url") or "https://rutracker.org"
        secure = url.replace("http://", "https://", 1) if url.startswith("http://") else url
        probe = await test_probe.probe(secure, timeout=float(target.get("timeout", 6)))
        result.update(self._probe_to_result(probe, "HTTPS"))
        result["details"] = probe.detail
        headers = await self._fetch_headers(secure)
        connection = ""
        for line in headers.splitlines():
            if line.lower().startswith("connection:"):
                connection = line.split(":", 1)[1].strip()
                break
        if connection:
            result["details"] = f"{result['details']}; Connection: {connection}"
        return result

    async def _fetch_headers(self, url: str, timeout: float = 5.0) -> str:
        """Заголовки ответа (HEAD, без разворота редиректов); ошибки — пусто."""
        cmd = [
            "curl", "-sS", "-I", "-k", "-4",
            "--connect-timeout", "3", "--max-time", f"{timeout:g}",
            "-A", test_probe.USER_AGENT, url,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            return (stdout or b"").decode("utf-8", errors="ignore")
        except Exception:  # noqa: BLE001 - заголовки нужны только справочно
            return ""

    def _load_standard_targets(self) -> List[Dict]:
        """Загружает все стандартные цели"""
        targets = []
        targets_file = self.utils_dir / "test_targets.txt"

        if not targets_file.exists():
            return [
                {"name": "YouTube", "url": "https://www.youtube.com", "ping_target": "www.youtube.com", "ping_only": False},
                {"name": "Discord", "url": "https://discord.com", "ping_target": "discord.com", "ping_only": False}
            ]

        # Парсим все цели
        with open(targets_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue

                match = re.match(r'^\s*([A-Za-z0-9_]+)\s*=\s*"(.+)"\s*$', line)
                if match:
                    name = match.group(1)
                    value = match.group(2)

                    if value.upper().startswith('PING:'):
                        ping_target = value[5:].strip()
                        targets.append({
                            "name": name,
                            "ping_target": ping_target,
                            "ping_only": True
                        })
                    else:
                        try:
                            from urllib.parse import urlparse
                            parsed = urlparse(value)
                            ping_target = parsed.hostname or value
                        except Exception:
                            ping_target = value

                        targets.append({
                            "name": name,
                            "url": value,
                            "ping_target": ping_target,
                            "ping_only": False
                        })

        return targets

    #: Цели первой фазы, если utils/quick_targets.txt отсутствует.
    QUICK_TARGETS_FALLBACK = [
        {"name": "YouTubeWeb", "url": "https://www.youtube.com", "ping_target": "www.youtube.com", "ping_only": False},
        {"name": "YouTubeImage", "url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg", "ping_target": "i.ytimg.com", "ping_only": False},
        {"name": "DiscordMain", "url": "https://discord.com", "ping_target": "discord.com", "ping_only": False},
        {"name": "DiscordGateway", "url": "https://discord.com/api/v9/gateway", "ping_target": "discord.com", "ping_only": False},
        {"name": "TelegramWeb", "url": "https://web.telegram.org", "ping_target": "web.telegram.org", "ping_only": False},
        {"name": "TelegramAPI", "url": "https://api.telegram.org", "ping_target": "api.telegram.org", "ping_only": False},
    ]

    def _network_label(self) -> str:
        """Имя интерфейса сети по умолчанию — для отчёта и профилей."""
        try:
            result = subprocess.run(
                ["ip", "route", "show", "default"],
                capture_output=True, text=True, timeout=2,
            )
            output = (result.stdout or "").strip()
            parts = output.split()
            if "dev" in parts:
                index = parts.index("dev")
                if index + 1 < len(parts):
                    return parts[index + 1]
        except Exception:  # noqa: BLE001 - сеть не критична для теста
            pass
        return "unknown"

    def _load_quick_targets(self) -> List[Dict]:
        """Короткий набор целей для первой фазы автоподбора (10 штук)."""
        targets_file = self.utils_dir / "quick_targets.txt"
        if not targets_file.exists():
            return [dict(item) for item in self.QUICK_TARGETS_FALLBACK]
        targets: List[Dict] = []
        with open(targets_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                match = re.match(r'^\s*([A-Za-z0-9_]+)\s*=\s*"(.+)"\s*$', line)
                if not match:
                    continue
                name, value = match.group(1), match.group(2)
                if value.upper().startswith('PING:'):
                    targets.append({
                        "name": name,
                        "ping_target": value[5:].strip(),
                        "ping_only": True,
                    })
                    continue
                from urllib.parse import urlparse
                try:
                    parsed = urlparse(value)
                    ping_target = parsed.hostname or value
                except Exception:
                    ping_target = value
                targets.append({
                    "name": name,
                    "url": value,
                    "ping_target": ping_target,
                    "ping_only": False,
                })
        return targets or [dict(item) for item in self.QUICK_TARGETS_FALLBACK]

    def _prepare_strategy_config(self, strategy_name: str) -> Optional[Path]:
        """
        Подготавливает конфигурационный файл для конкретной стратегии

        :param strategy_name: Имя стратегии (без расширения)
        :return: Путь к временному конфигу или None при ошибке
        """
        try:
            # Ищем файл стратегии без расширения
            strategy_file = self.strategies_dir / strategy_name

            if not strategy_file.exists():
                # Попробуем найти с любым расширением
                matching_files = list(self.strategies_dir.glob(strategy_name + ".*"))
                if not matching_files:
                    print(f"  Файл стратегии не найден: {strategy_file}")
                    return None
                strategy_file = matching_files[0]

            # Читаем настройки стратегии
            with open(strategy_file, 'r', encoding='utf-8') as f:
                strategy_content = f.read()

            # Создаем временный конфиг
            temp_dir = Path(tempfile.gettempdir())
            temp_config = temp_dir / f"zapret_test_{strategy_name}_{int(time.time())}.txt"

            with open(temp_config, 'w', encoding='utf-8') as f:
                f.write(strategy_content)

            return temp_config

        except Exception as e:
            print(f"  Ошибка подготовки конфига: {e}")
            return None

    def _cleanup_ipset_for_dpi(self) -> bool:
        """
        Очищает ipset файлы для DPI-тестирования
        """
        try:
            ipset_file = self.lists_dir / "ipset-all.txt"
            if not ipset_file.exists():
                print(f"  Файл ipset-all.txt не найден: {ipset_file}")
                return False

            # Создаем бэкап
            backup_file = ipset_file.with_suffix('.test-backup.txt')
            shutil.copy2(ipset_file, backup_file)

            # Очищаем файл (оставляем комментарий)
            with open(ipset_file, 'w', encoding='utf-8') as f:
                f.write("# Очищено для DPI-теста\n# Все IP временно удалены\n")

            print(f"  Очищен ipset-all.txt, создан бэкап: {backup_file}")
            return True

        except Exception as e:
            print(f"  Ошибка очистки ipset: {e}")
            return False

    def _restore_ipset(self) -> bool:
        """
        Восстанавливает оригинальные ipset файлы
        """
        try:
            ipset_file = self.lists_dir / "ipset-all.txt"
            backup_file = ipset_file.with_suffix('.test-backup.txt')

            if backup_file.exists():
                shutil.copy2(backup_file, ipset_file)
                backup_file.unlink()
                print(f"  Восстановлен ipset-all.txt из бэкапа")
                return True
            else:
                print(f"  Бэкап не найден: {backup_file}")
                return False

        except Exception as e:
            print(f"  Ошибка восстановления ipset: {e}")
            return False

    async def _test_single_target(self, target: Dict) -> Dict:
        """
        Тестирует одну цель
        """
        result = {
            "target_name": target["name"],
            "timestamp": datetime.now().isoformat(),
            "success": False,
            "blocked": False,
            "details": "",
            "protocol": "N/A"
        }

        if target.get("ping_only", False):
            # Ping-тест
            return await self._ping_test(target, result)
        else:
            # Проверяем специальные цели
            target_name_lower = target["name"].lower()

            if "rutracker" in target_name_lower:
                # Специальный тест для Rutracker
                return await self._rutracker_test(target, result)
            elif "decky" in target_name_lower:
                # JSON-тест для Decky loader
                return await self._json_test(target, result)
            else:
                # HTTP/HTTPS тест для остальных
                return await self._curl_test(target, result)


    async def _ping_test(self, target: Dict, result: Dict) -> Dict:
        """Выполняет ping тест"""
        host = target["ping_target"]

        try:
            # Запускаем ping с таймаутом 3 секунды
            proc = await asyncio.create_subprocess_exec(
                'ping', '-c', '2', '-W', '3', host,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )

            stdout, stderr = await proc.communicate()
            output = stdout.decode('utf-8', errors='ignore')

            if proc.returncode == 0:
                # Извлекаем время
                time_match = re.search(r'time=([\d.]+)\s*ms', output)
                if time_match:
                    ping_time = time_match.group(1)
                    result["details"] = f"Ping: {ping_time} ms"
                else:
                    result["details"] = "Ping: успешно"
                result["success"] = True
            else:
                result["details"] = "Ping: неудачно"
                result["success"] = False

        except Exception as e:
            result["details"] = f"Ping ошибка: {str(e)}"
            result["success"] = False

        return result

    async def _json_test(self, target: Dict, result: Dict) -> Dict:
        """Проверка JSON-цели: полное тело + разбор структуры."""
        url = target["url"]
        probe = await test_probe.probe(
            url,
            timeout=float(target.get("timeout", 5)),
            expected_codes={"200"},
            extra_args=["-H", "Accept: application/json", "-H", "User-Agent: Zapret-Tester/1.0"],
        )
        if not probe.success:
            result.update(self._probe_to_result(probe, "JSON"))
            return result

        body = await self._fetch_body(url, timeout=3.0)
        if not body:
            result.update(self._probe_to_result(probe, "JSON"))
            result["success"] = False
            result["reason"] = test_probe.REASON_EMPTY
            result["details"] = "JSON: пустой ответ"
            return result

        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            result.update(self._probe_to_result(probe, "JSON"))
            result["success"] = False
            result["reason"] = test_probe.REASON_ERROR
            result["details"] = f"JSON: невалидный ({exc})"
            return result

        result.update(self._probe_to_result(probe, "JSON"))
        result["success"] = False
        result["details"] = "JSON: ответ не является объектом/массивом"
        if isinstance(data, list):
            if data and isinstance(data[0], dict):
                expected = ("id", "name", "versions")
                found = [key for key in expected if key in data[0]]
                if len(found) >= 2 or any(key in data[0] for key in ("name", "author", "description")):
                    result["success"] = True
                    result["details"] = f"JSON: список, {len(data)} элементов"
        elif isinstance(data, dict):
            if len(data) >= 3:
                result["success"] = True
                result["details"] = f"JSON: объект, {len(data)} полей"
        return result

    async def _fetch_body(self, url: str, timeout: float = 3.0) -> str:
        """Забирает тело (для JSON-проверок); ошибки — пустая строка."""
        cmd = [
            "curl", "-s", "-L", "-k", "-4", "--max-time", f"{timeout:g}",
            "-A", test_probe.USER_AGENT, url,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            return (stdout or b"").decode("utf-8", errors="ignore").strip()
        except Exception:  # noqa: BLE001 - тело нужно только для JSON
            return ""

    async def _curl_test(self, target: Dict, result: Dict) -> Dict:
        """HTTP-проверка: GET с полным телом.

        TLS1.2 пробуется повторно только если первый запрос упал на TLS:
        держать три «протокола» на каждую цель дорого и больше не нужно.
        """
        url = target["url"]
        expected_codes = EXPECTED_HTTP_CODES.get(target.get("name", ""))
        timeout = float(target.get("timeout", 5))
        probe = await test_probe.probe(
            url, timeout=timeout, expected_codes=expected_codes
        )
        protocol = "HTTP"
        if not probe.success and probe.reason == test_probe.REASON_TLS:
            retry = await test_probe.probe(
                url,
                timeout=timeout,
                expected_codes=expected_codes,
                extra_args=["--tlsv1.2", "--tls-max", "1.2"],
            )
            if retry.success:
                protocol = "TLS1.2"
            probe = retry if retry.success else probe
        result.update(self._probe_to_result(probe, protocol))
        return result

    async def test_strategy(
        self,
        strategy_name: str,
        mode: str = "standard",
        targets: Optional[List[Dict]] = None,
        phase: str = "full",
    ) -> Dict:
        """Тестирует одну стратегию на заданном наборе целей.

        phase="quick" — короткий набор для отсева, phase="full" — полный набор
        (вызывается только для финалистов).
        """
        # Проверяем флаг остановки в начале
        if self.stop_requested:
            print(f"⏹️  Остановка тестирования стратегии {strategy_name}")
            return {
                "strategy": strategy_name,
                "mode": mode,
                "timestamp": datetime.now().isoformat(),
                "success": False,
                "error": "Test stopped by user",
                "total_targets": 0,
                "successful": 0,
                "failed": 0,
                "blocked": 0,
                "success_rate": 0,
                "critical_fail": False,
                "critical_fail_reason": ""
            }

        print(f"\n{'='*60}")
        print(f"Тестируем стратегию: {strategy_name}")
        print(f"Режим: {mode}")
        print(f"{'='*60}")

        # Проверяем статус службы перед тестом
        self.check_service_status()

        # Загружаем цели (фаза 1 передаёт короткий список явно)
        if targets is None:
            targets = self._load_targets(mode)

        # ОПРЕДЕЛЯЕМ КРИТИЧЕСКИЕ ЦЕЛИ ИЗ ЗАГРУЖЕННЫХ ТАРГЕТОВ
        critical_targets = {
            "youtube": [],
            "discord": [],
            "telegram": []
        }

        # Определяем критические тесты из загруженных целей
        for target in targets:
            target_name = target["name"]

            if mode == "YouTube/Discord":
                # Для YouTube/Discord режима - только критические тесты
                # Берем названия критических тестов из загруженных целей
                if "YouTubeWeb" == target_name or "YouTubeVideoRedirect" == target_name:
                    critical_targets["youtube"].append(target_name)
                elif "DiscordMain" == target_name or "DiscordGateway" == target_name:
                    critical_targets["discord"].append(target_name)
                elif "TelegramWeb" == target_name or "TelegramAPI" == target_name:
                    critical_targets["telegram"].append(target_name)
            else:
                # Для стандартного режима - все YouTube/Discord/Telegram цели
                name_lower = target_name.lower()
                if "youtube" in name_lower:
                    critical_targets["youtube"].append(target_name)
                elif "discord" in name_lower:
                    critical_targets["discord"].append(target_name)
                elif "telegram" in name_lower:
                    critical_targets["telegram"].append(target_name)

        # Проверяем флаг остановки
        if self.stop_requested:
            print(f"⏹️  Остановка тестирования перед началом")
            return {
                "strategy": strategy_name,
                "mode": mode,
                "timestamp": datetime.now().isoformat(),
                "success": False,
                "error": "Test stopped by user",
                "total_targets": 0,
                "successful": 0,
                "failed": 0,
                "blocked": 0,
                "success_rate": 0,
                "critical_fail": False,
                "critical_fail_reason": ""
            }

        # Подготавливаем конфиг стратегии
        temp_config = self._prepare_strategy_config(strategy_name)
        if not temp_config:
            return {
                "strategy": strategy_name,
                "mode": mode,
                "success": False,
                "error": "Не удалось подготовить конфигурацию стратегии",
                "critical_fail": False,
                "critical_fail_reason": ""
            }

        # Preflight до остановки рабочей службы: битый BIN не должен ронять обход.
        try:
            from core.strategy_payloads import validate_payloads

            validate_payloads(Path(temp_config).read_text(encoding="utf-8"), self.project_root)
        except Exception as exc:  # noqa: BLE001 - причина уже сформулирована модулем
            print(f"  ⚠️  Стратегия {strategy_name} пропущена: {exc}")
            return {
                "strategy": strategy_name,
                "mode": mode,
                "success": False,
                "error": str(exc),
                "critical_fail": False,
                "critical_fail_reason": ""
            }

        # Для DPI режима очищаем ipset
        if mode == "dpi":
            print("  [DPI] Очищаем ipset-all.txt...")
            self._cleanup_ipset_for_dpi()

        # Останавливаем текущий сервис
        print("  Останавливаем службу zapret...")
        success, output = self._run_command("systemctl stop zapret", use_sudo=True)
        if not success:
            print(f"  Предупреждение: {output}")

        # Убиваем оставшиеся процессы nfqws и ждём, пока они реально уйдут.
        pid_before = self._nfqws_pid()
        self._run_command("pkill -9 nfqws", use_sudo=True)
        await self._wait_until(lambda: not self._nfqws_running(), 2.0)

        try:
            # ВРЕМЕННО ЗАМЕНЯЕМ КОНФИГ И ЗАПУСКАЕМ СЛУЖБУ

            # 1. Создаем бэкап оригинального config.txt
            config_file = self.project_root / "config.txt"
            backup_config = config_file.with_suffix('.test_backup.txt')

            # Если остался бэкап от прерванного/упавшего теста — сначала восстанавливаем его.
            if backup_config.exists():
                shutil.copy2(backup_config, config_file)
                backup_config.unlink()
                print("  ⚠️  Найден бэкап от прерванного теста — config.txt восстановлен")

            if config_file.exists():
                shutil.copy2(config_file, backup_config)

                # 2. Копируем конфиг стратегии в основной config.txt
                with open(temp_config, 'r', encoding='utf-8') as src:
                    strategy_content = src.read()

                with open(config_file, 'w', encoding='utf-8') as dst:
                    dst.write(strategy_content)

                print(f"  Конфиг стратегии записан в {config_file}")

                # 3. ПЕРЕЗАПУСКАЕМ СЛУЖБУ ZAPRET С НОВЫМ КОНФИГОМ
                print("  Перезапускаем службу zapret...")

                # Останавливаем службу
                self._run_command("systemctl stop zapret", use_sudo=True)
                await self._wait_until(lambda: not self._nfqws_running(), 2.0)

                # Запускаем службу (она использует обновленный config.txt)
                success, output = self._run_command("systemctl start zapret", use_sudo=True, timeout=10)

                if not success:
                    print(f"  Ошибка запуска службы: {output}")
                    # Запускаем вручную через systemd-run
                    print("  Пробуем запустить вручную...")
                    manual_cmd = f"systemd-run --unit=zapret-test-{strategy_name} systemctl start zapret"
                    success, output = self._run_command(manual_cmd, use_sudo=True, timeout=10)

                # Ждём активный юнит и живой nfqws, но главное — НОВЫЙ процесс:
                # иначе стартер мог выйти из-за «pidof nfqws уже есть», и тест
                # пошёл бы на прежней стратегии.
                def switched() -> bool:
                    pid = self._nfqws_pid()
                    return pid is not None and pid != pid_before

                print("  Ожидание переключения на новую стратегию...")
                await self._wait_until(
                    lambda: self._service_active() and self._nfqws_running(), 3.0
                )
                if not await self._wait_until(switched, 3.0):
                    print("  ⚠️  nfqws не перезапустился с новой стратегией — повторяю")
                    self._run_command("systemctl stop zapret", use_sudo=True)
                    self._run_command("pkill -9 nfqws", use_sudo=True)
                    await self._wait_until(lambda: not self._nfqws_running(), 2.0)
                    self._run_command("systemctl start zapret", use_sudo=True, timeout=10)
                    await self._wait_until(switched, 3.0)
                pid_after = self._nfqws_pid()
                print(f"  nfqws pid: {pid_before or '—'} → {pid_after or '—'}")
                # Правила NFQUEUE должны встать до первых пакетов теста.
                await asyncio.sleep(self.NFQWS_SETTLE_SECONDS)

                # Проверяем статус службы
                status_success, status_output = self._run_command("systemctl is-active zapret", use_sudo=False)

                if status_success and "active" in status_output:
                    print(f"  ✅ Служба zapret запущена")
                else:
                    print(f"  ⚠️  Служба zapret не активна: {status_output}")
                    # Проверяем процессы nfqws
                    pgrep_success, pgrep_output = self._run_command("pgrep nfqws", use_sudo=False)
                    if pgrep_success and pgrep_output.strip():
                        print(f"  ✅ Процесс nfqws запущен (PID: {pgrep_output.strip()})")
                    else:
                        print(f"  ❌ Процесс nfqws не запущен")

            # 4. ТЕСТИРУЕМ ЦЕЛИ
            print(f"  Тестируем {len(targets)} целей...")

            target_results = []
            successful = 0
            failed = 0
            blocked = 0

            semaphore = asyncio.Semaphore(8)

            async def run_one(target: Dict) -> Dict:
                async with semaphore:
                    if self.stop_requested:
                        return {"target_name": target["name"], "stopped": True}
                    item = await self._test_single_target(target)
                    item["strategy"] = strategy_name
                    return item

            checked = await asyncio.gather(*(run_one(target) for target in targets))
            for target, target_result in zip(targets, checked):
                if target_result.get("stopped"):
                    continue
                target_results.append(target_result)

                if target_result["success"]:
                    successful += 1
                    status = "✓ УСПЕХ"
                elif target_result["blocked"]:
                    blocked += 1
                    status = "✗ БЛОКИРОВКА"
                else:
                    failed += 1
                    status = "✗ ОШИБКА"

                details = target_result.get('details', '')
                if details:
                    print(f"    {status}: {target['name']} - {details}")
                else:
                    print(f"    {status}: {target['name']}")

            # Проверяем, была ли остановка
            if self.stop_requested:
                print(f"  ⏹️  Тестирование стратегии прервано")

        except Exception as e:
            print(f"  ❌ Ошибка тестирования: {e}")
            import traceback
            traceback.print_exc()
            target_results = []
            successful = failed = blocked = 0

        finally:
            # ВОССТАНАВЛИВАЕМ ОРИГИНАЛЬНОЕ СОСТОЯНИЕ
            print("  Завершение теста и восстановление...")

            try:
                # 1. Останавливаем службу
                self._run_command("systemctl stop zapret", use_sudo=True)
                self._run_command("pkill -9 nfqws", use_sudo=True)
                await asyncio.sleep(2)

                # 2. Восстанавливаем оригинальный config.txt
                if 'backup_config' in locals() and backup_config.exists():
                    shutil.copy2(backup_config, config_file)
                    backup_config.unlink()
                    print(f"  ✅ Оригинальный config.txt восстановлен")

                # 3. Запускаем оригинальную службу (если она была включена)
                # Проверяем, была ли служба запущена до теста
                if hasattr(self, 'service_was_running') and self.service_was_running:
                    print("  Восстанавливаем оригинальную службу...")
                    self._run_command("systemctl start zapret", use_sudo=True)

                # 4. Восстанавливаем ipset для DPI режима
                if mode == "dpi":
                    self._restore_ipset()

                # 5. Удаляем временные файлы
                if 'temp_config' in locals() and temp_config and temp_config.exists():
                    try:
                        temp_config.unlink()
                    except Exception:
                        pass

            except Exception as e:
                print(f"  ⚠️  Ошибка при восстановлении: {e}")

        # ТЕПЕРЬ ИЗМЕНЯЕМ ЛОГИКУ ОЦЕНКИ РЕЗУЛЬТАТОВ
        # УБИРАЕМ ВЫВОД "Анализируем результаты..."
        # Просто собираем данные без вывода

        # Собираем результаты по критическим тестам
        critical_results = {
            "youtube": [],
            "discord": [],
            "telegram": []
        }

        for target_result in target_results:
            target_name = target_result.get("target_name", "")

            if mode == "YouTube/Discord":
                # Для режима YouTube/Discord/Telegram — только критические цели
                for key in critical_results:
                    if target_name in critical_targets[key]:
                        critical_results[key].append(target_result)
                        break
            else:
                # Для стандартного режима (старая логика)
                name_lower = target_name.lower()
                if "youtube" in name_lower:
                    critical_results["youtube"].append(target_result)
                elif "discord" in name_lower:
                    critical_results["discord"].append(target_result)
                elif "telegram" in name_lower:
                    critical_results["telegram"].append(target_result)

        youtube_critical_results = critical_results["youtube"]
        discord_critical_results = critical_results["discord"]
        telegram_critical_results = critical_results["telegram"]

        # АНАЛИЗИРУЕМ РЕЗУЛЬТАТЫ в зависимости от режима
        if mode == "YouTube/Discord":
            # РЕЖИМ YouTube/Discord/Telegram - ОЦЕНКА ТОЛЬКО ПО КРИТИЧЕСКИМ ТЕСТАМ
            critical_fail = False
            critical_fail_reason = ""
            service_labels = (
                ("youtube", "YouTube"),
                ("discord", "Discord"),
                ("telegram", "Telegram"),
            )
            service_results = {}

            for key, _label in service_labels:
                if not critical_targets[key]:
                    service_results[key] = None  # None означает "не проверялось"
                    continue

                passed_all = True
                for target_name in critical_targets[key]:
                    found = False
                    passed = False
                    for result in critical_results[key]:
                        if result.get("target_name") == target_name:
                            found = True
                            if result.get("success", False):
                                passed = True
                            break

                    # Нет результата — цель не подтверждена, стратегия не прошла.
                    if not found or not passed:
                        passed_all = False

                service_results[key] = passed_all

            youtube_passed = service_results["youtube"]
            discord_passed = service_results["discord"]
            telegram_passed = service_results["telegram"]

            failed_labels = [label for key, label in service_labels if service_results[key] is False]
            passed_labels = [label for key, label in service_labels if service_results[key] is True]

            if failed_labels:
                critical_fail = True
                if passed_labels:
                    critical_fail_reason = (
                        f"{', '.join(failed_labels)} не работает "
                        f"(работает: {', '.join(passed_labels)})"
                    )
                else:
                    critical_fail_reason = (
                        f"{', '.join(failed_labels)} не работает (критические тесты не пройдены)"
                    )
            elif not passed_labels:
                critical_fail_reason = "Ни один сервис не проверялся"

        else:
            # СТАНДАРТНЫЙ РЕЖИМ - СТАРАЯ ЛОГИКА
            youtube_passed = False
            discord_passed = False
            telegram_passed = False
            critical_fail = False
            critical_fail_reason = ""

            # Проверяем наличие обязательных целей в тесте
            youtube_targets = [t for t in targets if "youtube" in t["name"].lower()]
            discord_targets = [t for t in targets if "discord" in t["name"].lower()]
            telegram_targets = [t for t in targets if "telegram" in t["name"].lower()]

            # Если целей Telegram нет в test_targets.txt, сервис считается непроверяемым.
            if not telegram_targets:
                telegram_passed = None

            # Проверяем результаты для YouTube
            if youtube_targets:
                # Для YouTube критически важны: YouTubeWeb и YouTubeVideoRedirect
                youtube_critical_names = ["YouTubeWeb", "YouTubeVideoRedirect"]
                youtube_critical_targets = [t for t in youtube_targets if t["name"] in youtube_critical_names]

                if youtube_critical_targets:
                    # Проверяем результаты для критических целей
                    critical_success = True
                    for target in youtube_critical_targets:
                        target_name = target["name"]
                        # Ищем результат для этой цели
                        result_found = False
                        for target_result in target_results:
                            if target_result.get("target_name") == target_name:
                                result_found = True
                                if not target_result.get("success", False):
                                    critical_success = False
                                break
                        # Отсутствие результата — цель не подтверждена.
                        if not result_found:
                            critical_success = False

                    if critical_success:
                        youtube_passed = True

            # Проверяем результаты для Discord
            if discord_targets:
                # Для Discord критически важны: DiscordMain и DiscordGateway
                discord_critical_names = ["DiscordMain", "DiscordGateway"]
                discord_critical_targets = [t for t in discord_targets if t["name"] in discord_critical_names]

                if discord_critical_targets:
                    # Проверяем результаты для критических целей
                    critical_success = True
                    for target in discord_critical_targets:
                        target_name = target["name"]
                        # Ищем результат для этой цели
                        result_found = False
                        for target_result in target_results:
                            if target_result.get("target_name") == target_name:
                                result_found = True
                                if not target_result.get("success", False):
                                    critical_success = False
                                break
                        # Отсутствие результата — цель не подтверждена.
                        if not result_found:
                            critical_success = False

                    if critical_success:
                        discord_passed = True

            # Проверяем результаты для Telegram
            if telegram_targets:
                # Для Telegram критически важны: TelegramWeb и TelegramAPI
                telegram_critical_names = ["TelegramWeb", "TelegramAPI"]
                telegram_critical_targets = [t for t in telegram_targets if t["name"] in telegram_critical_names]

                if telegram_critical_targets:
                    # Проверяем результаты для критических целей
                    critical_success = True
                    for target in telegram_critical_targets:
                        target_name = target["name"]
                        # Ищем результат для этой цели
                        result_found = False
                        for target_result in target_results:
                            if target_result.get("target_name") == target_name:
                                result_found = True
                                if not target_result.get("success", False):
                                    critical_success = False
                                break
                        # Отсутствие результата — цель не подтверждена.
                        if not result_found:
                            critical_success = False

                    if critical_success:
                        telegram_passed = True

            # Определяем критическую ошибку по всем проверяемым сервисам
            failed_services = []
            if youtube_targets and not youtube_passed:
                failed_services.append("YouTube")
            if discord_targets and not discord_passed:
                failed_services.append("Discord")
            if telegram_targets and not telegram_passed:
                failed_services.append("Telegram")
            if failed_services:
                critical_fail = True
                critical_fail_reason = (
                    f"{', '.join(failed_services)} не работает (критические тесты не пройдены)"
                )

        # Собираем результаты
        latencies = [
            int(item.get("ttfb_ms") or 0)
            for item in target_results
            if item.get("success") and item.get("ttfb_ms")
        ]
        video_loaded = False
        video_detail = ""
        if phase == "full" and self.video_probe and successful > 0:
            try:
                video = await test_probe.probe_video(timeout=6.0)
                video_loaded = video.success
                video_detail = video.detail
            except Exception as exc:  # noqa: BLE001 - видео не должно ронять прогон
                video_detail = f"ошибка видео-пробы: {exc}"
        results = {
            "strategy": strategy_name,
            "mode": mode,
            "phase": phase,
            "avg_ms": round(sum(latencies) / len(latencies)) if latencies else 0,
            "video_loaded": video_loaded,
            "video_detail": video_detail,
            "timestamp": datetime.now().isoformat(),
            "total_targets": len(targets),
            "successful": successful,
            "failed": failed,
            "blocked": blocked,
            "success_rate": (successful / len(targets) * 100) if targets else 0,
            "youtube_passed": youtube_passed,
            "discord_passed": discord_passed,
            "telegram_passed": telegram_passed,
            "critical_fail": critical_fail,
            "critical_fail_reason": critical_fail_reason,
            "target_results": target_results,
            # Добавляем информацию о критических тестах
            "youtube_critical_targets": critical_targets["youtube"],
            "discord_critical_targets": critical_targets["discord"],
            "telegram_critical_targets": critical_targets["telegram"],
            "youtube_critical_results": youtube_critical_results,
            "discord_critical_results": discord_critical_results,
            "telegram_critical_results": telegram_critical_results
        }

        if self.stop_requested:
            print(f"  ⏹️  Тестирование стратегии остановлено досрочно")

        return results

    async def _wait_until(self, predicate, timeout: float, step: float = 0.1) -> bool:
        """Ждёт выполнения предиката (вместо фиксированных пауз)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            await asyncio.sleep(step)
        return bool(predicate())

    def _service_active(self) -> bool:
        ok, out = self._run_command("systemctl is-active zapret", use_sudo=False)
        return ok and "active" in (out or "").lower()

    def _nfqws_running(self) -> bool:
        return self._nfqws_pid() is not None

    def _nfqws_pid(self) -> Optional[int]:
        ok, out = self._run_command("pgrep -x nfqws", use_sudo=False)
        if not ok or not (out or "").strip():
            return None
        try:
            pid = int((out or "").split()[0])
        except (TypeError, ValueError):
            return None
        return pid if pid > 0 else None

    def check_service_status(self) -> bool:
        """
        Проверяет, запущена ли служба zapret перед тестом
        """
        success, output = self._run_command("systemctl is-active zapret", use_sudo=False)
        self.service_was_running = success and "active" in output.lower()

        if self.service_was_running:
            print(f"  ℹ️  Служба zapret была запущена до теста")
        else:
            print(f"  ℹ️  Служба zapret не была запущена")

        return self.service_was_running

    def get_available_strategies(self) -> List[str]:
        """
        Получает список доступных стратегий

        :return: Список имен стратегий (без расширения)
        """
        strategies = []

        try:
            # Получаем все файлы в папке strategies (без расширений)
            for file in self.strategies_dir.iterdir():
                if file.is_file():
                    # Получаем имя файла без пути
                    strategy_name = file.name

                    # Пропускаем скрытые файлы и технические
                    if strategy_name.startswith('.'):
                        continue

                    # Пропускаем файлы с известными расширениями
                    lower_name = strategy_name.lower()
                    if any(lower_name.endswith(ext) for ext in
                        ['.txt', '.md', '.bak', '.tmp', '.old']):
                        continue

                    # Пропускаем технические файлы
                    if lower_name in ['readme', 'info', 'notes', 'changelog']:
                        continue

                    if strategy_name not in strategies:
                        strategies.append(strategy_name)

            # Сортируем с учётом чисел в имени (ALT9 < ALT10)
            strategies.sort(key=natural_sort_key)

            print(f"  Найдено стратегий: {len(strategies)}")
            for strategy in strategies:
                print(f"    - {strategy}")

        except Exception as e:
            print(f"Ошибка чтения стратегий: {e}")
            strategies = []

        return strategies

    def generate_report(self, results: List[Dict], filename: Optional[str] = None) -> str:
        """
        Генерирует HTML отчет
        """
        if not filename:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"zapret_test_report_{timestamp}.html"

        report_path = self.reports_dir / filename

        # Порядок отчёта = порядок выбора лучшей (единый ключ).
        sorted_results = sorted(results, key=strategy_rank_key, reverse=True)

        # Генерируем HTML
        html = self._generate_html_report(sorted_results)

        # Сохраняем отчет
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(html)

        # Данные отчёта рядом с HTML — их читает окно отчёта в приложении.
        try:
            self.save_report_data(sorted_results, report_path)
        except Exception as e:
            print(f"⚠️ Не удалось сохранить данные отчёта (JSON): {e}")

        # Профиль сети: последние результаты по интерфейсу, чтобы позже
        # сравнивать сети и не терять историю.
        try:
            self._save_network_profile(sorted_results)
        except Exception as e:  # noqa: BLE001 - профиль не критичен
            print(f"⚠️ Не удалось сохранить профиль сети: {e}")

        print(f"\n📄 Отчет сохранен: {report_path}")
        return str(report_path)

    def _save_network_profile(self, results: List[Dict]) -> str:
        """Обновляет utils/tester_profiles.json записью по текущей сети."""
        path = self.utils_dir / "tester_profiles.json"
        data: Dict = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        if not isinstance(data, dict):
            data = {}
        rows = [
            {
                "name": item.get("strategy") or item.get("name") or "",
                "phase": item.get("phase", "full"),
                "success_rate": round(float(item.get("success_rate", 0) or 0), 1),
                "avg_ms": int(item.get("avg_ms", 0) or 0),
            }
            for item in results[:20]
            if item.get("phase") == "full"
        ]
        data[self._network_label()] = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "results": rows,
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)

    def save_report_data(self, results: List[Dict], report_path: Path) -> str:
        """Сохраняет машиночитаемые данные отчёта в JSON рядом с HTML.

        Окно отчёта приложения (ui/windows/report_window.py) показывает эти
        данные нативно, без браузера.
        """
        modes = {str(r.get("mode", "standard")) for r in results}
        payload = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "network": self._network_label(),
            "mode": next(iter(modes)) if len(modes) == 1 else "mixed",
            "html_file": Path(report_path).name,
            "results": [self._report_row(result) for result in results],
        }
        json_path = Path(report_path).with_suffix(".json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return str(json_path)

    @staticmethod
    def _report_row(result: Dict) -> Dict:
        """Компактная строка отчёта для JSON и таблицы в окне отчёта."""
        return {
            "name": result.get("strategy") or result.get("name") or "—",
            "mode": result.get("mode", "standard"),
            "phase": result.get("phase", "full"),
            "avg_ms": int(result.get("avg_ms", 0) or 0),
            "video_loaded": bool(result.get("video_loaded", False)),
            "quick_passed": int(result.get("quick_passed", 0) or 0),
            "quick_total": int(result.get("quick_total", 0) or 0),
            "success_rate": round(float(result.get("success_rate", 0) or 0), 1),
            "successful": int(result.get("successful", 0) or 0),
            "failed": int(result.get("failed", 0) or 0),
            "blocked": int(result.get("blocked", 0) or 0),
            "total": int(result.get("total_targets", 0) or 0),
            "youtube_passed": result.get("youtube_passed"),
            "discord_passed": result.get("discord_passed"),
            "telegram_passed": result.get("telegram_passed"),
            "critical_fail": bool(result.get("critical_fail", False)),
            "critical_fail_reason": result.get("critical_fail_reason", ""),
            "error": result.get("error", ""),
            "targets": [
                {
                    "name": t.get("target_name", "—"),
                    "success": bool(t.get("success", False)),
                    "blocked": bool(t.get("blocked", False)),
                    "reason": t.get("reason", ""),
                    "ttfb_ms": int(t.get("ttfb_ms", 0) or 0),
                    "details": t.get("details", ""),
                }
                for t in result.get("target_results", []) or []
            ],
        }

    def _generate_html_report(self, results: List[Dict]) -> str:
        """Генерирует HTML содержимое отчета"""

        # Разделяем стратегии на рабочие, частично рабочие и нерабочие
        working_strategies = []
        partially_working_strategies = []  # Частично рабочие (YouTube или Discord работает)
        non_working_strategies = []  # Не рабочие (<60% или оба сервиса не работают)

        for result in results:
            success_rate = result.get('success_rate', 0)  # Получаем здесь, чтобы переменная всегда была определена
            mode = result.get('mode', 'standard')

            if mode == "YouTube/Discord":
                # РЕЖИМ YouTube/Discord/Telegram - оценка только по критическим тестам
                youtube_passed = result.get('youtube_passed', False)
                discord_passed = result.get('discord_passed', False)
                telegram_passed = result.get('telegram_passed', False)

                services = (
                    ("YouTube", youtube_passed),
                    ("Discord", discord_passed),
                    ("Telegram", telegram_passed),
                )
                working_labels = [label for label, value in services if value is True]
                failed_labels = [label for label, value in services if value is not True]

                if not failed_labels:
                    working_strategies.append(result)
                elif working_labels:
                    partially_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = (
                        f"{', '.join(working_labels)} работает, "
                        f"{', '.join(failed_labels)} не работает"
                    )
                else:
                    non_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = "YouTube, Discord и Telegram не работают"
            elif mode == "dpi":
                # DPI-режим: критических целей YouTube/Discord нет — оцениваем по проценту.
                if success_rate >= 60:
                    working_strategies.append(result)
                else:
                    non_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = "Эффективность ниже порога (менее 60%)"
            else:
                # СТАНДАРТНЫЙ РЕЖИМ - старая логика
                youtube_passed = result.get('youtube_passed', False)
                discord_passed = result.get('discord_passed', False)
                telegram_passed = result.get('telegram_passed')

                # Если процент успеха < 60% - сразу в нерабочие
                if success_rate < 60:
                    non_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = "Эффективность ниже порога (менее 60%)"
                    continue

                # Если процент успеха ≥ 60%, проверяем критические сервисы
                service_labels = [("YouTube", youtube_passed), ("Discord", discord_passed)]
                if telegram_passed is not None:
                    # Telegram учитывается, только если цели были в списке тестов.
                    service_labels.append(("Telegram", telegram_passed))

                working_labels = [label for label, value in service_labels if value is True]
                failed_labels = [label for label, value in service_labels if value is not True]

                if not working_labels:
                    # Ни один сервис не работает при хорошем проценте - нерабочие
                    non_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = (
                        f"{', '.join(failed_labels)} не работают"
                    )
                elif failed_labels:
                    # Часть сервисов не работает - частично рабочие
                    partially_working_strategies.append(result)
                    result["critical_fail"] = True
                    result["critical_fail_reason"] = (
                        f"{', '.join(working_labels)} работает, "
                        f"{', '.join(failed_labels)} не работает"
                    )
                else:
                    # Все проверенные сервисы работают - рабочие
                    working_strategies.append(result)

        html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Отчет тестирования Zapret DPI</title>
    <style>
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: linear-gradient(135deg, #1a1a2e 0%, #16213e 100%);
            color: #e0e0e0;
            margin: 0;
            padding: 20px;
            min-height: 100vh;
        }}

        .container {{
            max-width: 1200px;
            margin: 0 auto;
            background: rgba(45, 45, 45, 0.9);
            backdrop-filter: blur(10px);
            border-radius: 15px;
            padding: 30px;
            box-shadow: 0 10px 30px rgba(0,0,0,0.5);
            border: 1px solid rgba(79, 195, 247, 0.2);
        }}

        .header {{
            text-align: center;
            margin-bottom: 40px;
            padding-bottom: 20px;
            border-bottom: 2px solid #4fc3f7;
            position: relative;
        }}

        .header::after {{
            content: '';
            position: absolute;
            bottom: -2px;
            left: 25%;
            width: 50%;
            height: 4px;
            background: linear-gradient(90deg, transparent, #4fc3f7, transparent);
        }}

        h1 {{
            color: #4fc3f7;
            font-size: 2.5em;
            margin: 0 0 10px 0;
            text-shadow: 0 2px 4px rgba(0,0,0,0.3);
        }}

        .subtitle {{
            color: #bb86fc;
            font-size: 1.2em;
            margin-bottom: 10px;
        }}

        .summary-card {{
            background: linear-gradient(135deg, #37474f 0%, #263238 100%);
            border-radius: 12px;
            padding: 25px;
            margin-bottom: 40px;
            border: 1px solid rgba(79, 195, 247, 0.3);
            box-shadow: 0 5px 15px rgba(0,0,0,0.2);
        }}

        .stats-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 20px;
            margin-top: 20px;
        }}

        .stat-item {{
            text-align: center;
            padding: 20px;
            background: rgba(0, 0, 0, 0.2);
            border-radius: 10px;
            transition: transform 0.3s ease;
        }}

        .stat-item:hover {{
            transform: translateY(-5px);
            background: rgba(79, 195, 247, 0.1);
        }}

        .stat-value {{
            font-size: 2.5em;
            font-weight: bold;
            margin: 10px 0;
        }}

        .success {{ color: #66bb6a; text-shadow: 0 0 10px rgba(102, 187, 106, 0.3); }}
        .warning {{ color: #ffb74d; text-shadow: 0 0 10px rgba(255, 183, 77, 0.3); }}
        .danger {{ color: #ff7043; text-shadow: 0 0 10px rgba(255, 112, 67, 0.3); }}
        .info {{ color: #4fc3f7; text-shadow: 0 0 10px rgba(79, 195, 247, 0.3); }}

        .strategy-card {{
            background: linear-gradient(135deg, #263238 0%, #1c262b 100%);
            border-radius: 12px;
            padding: 25px;
            margin-bottom: 25px;
            border-left: 5px solid #4fc3f7;
            transition: all 0.3s ease;
            position: relative;
            overflow: hidden;
        }}

        .strategy-card::before {{
            content: '';
            position: absolute;
            top: 0;
            left: 0;
            right: 0;
            height: 3px;
            background: linear-gradient(90deg, #4fc3f7, #bb86fc, #4fc3f7);
        }}

        .strategy-card:hover {{
            transform: translateY(-5px);
            box-shadow: 0 10px 20px rgba(0,0,0,0.3);
            border-left-color: #bb86fc;
        }}

        .strategy-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 20px;
        }}

        .strategy-name {{
            font-size: 1.4em;
            font-weight: bold;
            color: #bb86fc;
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        .strategy-badge {{
            background: rgba(187, 134, 252, 0.2);
            padding: 3px 10px;
            border-radius: 15px;
            font-size: 0.8em;
            color: #bb86fc;
        }}

        .progress-container {{
            margin: 20px 0;
        }}

        .progress-label {{
            display: flex;
            justify-content: space-between;
            margin-bottom: 8px;
        }}

        .progress-bar {{
            height: 25px;
            background: rgba(55, 71, 79, 0.5);
            border-radius: 12px;
            overflow: hidden;
            position: relative;
        }}

        .progress-fill {{
            height: 100%;
            border-radius: 12px;
            background: linear-gradient(90deg, #66bb6a, #4caf50);
            position: relative;
            transition: width 1s ease-in-out;
        }}

        .progress-fill.warning-progress {{
            background: linear-gradient(90deg, #ffb74d, #ff9800);
        }}

        .progress-fill.danger-progress {{
            background: linear-gradient(90deg, #ff7043, #f44336);
        }}

        .target-list {{
            margin-top: 25px;
            padding-top: 20px;
            border-top: 1px solid rgba(79, 195, 247, 0.2);
        }}

        .target-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
            gap: 15px;
            margin-top: 15px;
        }}

        .target-item {{
            padding: 15px;
            background: rgba(55, 71, 79, 0.3);
            border-radius: 8px;
            border-left: 4px solid #66bb6a;
            transition: all 0.3s ease;
        }}

        .target-item:hover {{
            background: rgba(55, 71, 79, 0.5);
            transform: translateX(5px);
        }}

        .target-item.blocked {{
            border-left-color: #ffb74d;
        }}

        .target-item.failed {{
            border-left-color: #ff7043;
        }}

        .target-name {{
            font-weight: bold;
            color: #e0e0e0;
            margin-bottom: 5px;
        }}

        .target-details {{
            font-size: 0.9em;
            color: #b0bec5;
        }}

        .protocol-badge {{
            display: inline-block;
            padding: 2px 8px;
            background: rgba(79, 195, 247, 0.2);
            border-radius: 10px;
            font-size: 0.8em;
            color: #4fc3f7;
            margin-right: 5px;
        }}

        .timestamp {{
            text-align: center;
            margin-top: 50px;
            padding-top: 20px;
            border-top: 1px solid rgba(79, 195, 247, 0.2);
            color: #78909c;
            font-size: 0.9em;
        }}

        .recommendation {{
            background: linear-gradient(135deg, #1b5e20 0%, #2e7d32 100%);
            border-radius: 12px;
            padding: 25px;
            margin: 30px 0;
            border: 2px solid #66bb6a;
            animation: pulse 2s infinite;
        }}

        .top-strategies {{
            background: linear-gradient(135deg, #37474f 0%, #263238 100%);
            border-radius: 12px;
            padding: 25px;
            margin: 30px 0;
            border: 1px solid rgba(79, 195, 247, 0.3);
        }}

        .top-strategies-list {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
            gap: 15px;
            margin-top: 20px;
        }}

        .top-strategy-item {{
            padding: 15px;
            background: rgba(0, 0, 0, 0.2);
            border-radius: 10px;
            border-left: 4px solid #4fc3f7;
            transition: all 0.3s ease;
        }}

        .top-strategy-item:hover {{
            transform: translateY(-3px);
            background: rgba(79, 195, 247, 0.1);
            border-left-color: #bb86fc;
        }}

        .top-strategy-item.working {{
            border-left-color: #66bb6a;
        }}

        .top-strategy-item.partial {{
            border-left-color: #ffb74d;
        }}

        .top-strategy-item.non-working {{
            border-left-color: #ff7043;
        }}

        .top-strategy-name {{
            font-weight: bold;
            color: #e0e0e0;
            margin-bottom: 5px;
            font-size: 1.1em;
        }}

        .top-strategy-percent {{
            font-size: 1.8em;
            font-weight: bold;
            margin: 10px 0;
        }}

        .top-strategy-percent.working {{
            color: #66bb6a;
        }}

        .top-strategy-percent.partial {{
            color: #ffb74d;
        }}

        .top-strategy-percent.non-working {{
            color: #ff7043;
        }}

        @keyframes pulse {{
            0% {{ box-shadow: 0 0 0 0 rgba(102, 187, 106, 0.4); }}
            70% {{ box-shadow: 0 0 0 10px rgba(102, 187, 106, 0); }}
            100% {{ box-shadow: 0 0 0 0 rgba(102, 187, 106, 0); }}
        }}

        .recommendation h3 {{
            color: #a5d6a7;
            margin-top: 0;
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        .critical-fail {{
            background: linear-gradient(135deg, #8b0000 0%, #b22222 100%);
            border-radius: 12px;
            padding: 25px;
            margin: 30px 0;
            border: 2px solid #ff4444;
            animation: critical-pulse 2s infinite;
        }}

        @keyframes critical-pulse {{
            0% {{ box-shadow: 0 0 0 0 rgba(255, 68, 68, 0.4); }}
            70% {{ box-shadow: 0 0 0 10px rgba(255, 68, 68, 0); }}
            100% {{ box-shadow: 0 0 0 0 rgba(255, 68, 68, 0); }}
        }}

        .critical-fail h3 {{
            color: #ffaaaa;
            margin-top: 0;
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        .partial-warning {{
            background: linear-gradient(135deg, #b26a00 0%, #cc7a00 100%);
            border-radius: 12px;
            padding: 25px;
            margin: 30px 0;
            border: 2px solid #ffb74d;
            animation: partial-pulse 2s infinite;
        }}

        @keyframes partial-pulse {{
            0% {{ box-shadow: 0 0 0 0 rgba(255, 183, 77, 0.4); }}
            70% {{ box-shadow: 0 0 0 10px rgba(255, 183, 77, 0); }}
            100% {{ box-shadow: 0 0 0 0 rgba(255, 183, 77, 0); }}
        }}

        .partial-warning h3 {{
            color: #ffd699;
            margin-top: 0;
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        .low-percent-warning {{
            background: linear-gradient(135deg, #8b4513 0%, #a0522d 100%);
            border-radius: 12px;
            padding: 25px;
            margin: 30px 0;
            border: 2px solid #ff7043;
            animation: low-percent-pulse 2s infinite;
        }}

        @keyframes low-percent-pulse {{
            0% {{ box-shadow: 0 0 0 0 rgba(255, 112, 67, 0.4); }}
            70% {{ box-shadow: 0 0 0 10px rgba(255, 112, 67, 0); }}
            100% {{ box-shadow: 0 0 0 0 rgba(255, 112, 67, 0); }}
        }}

        .low-percent-warning h3 {{
            color: #ffb8a3;
            margin-top: 0;
            display: flex;
            align-items: center;
            gap: 10px;
        }}

        @media (max-width: 768px) {{
            .stats-grid {{
                grid-template-columns: 1fr;
            }}

            .strategy-header {{
                flex-direction: column;
                align-items: flex-start;
                gap: 10px;
            }}

            .target-grid {{
                grid-template-columns: 1fr;
            }}

            .top-strategies-list {{
                grid-template-columns: 1fr;
            }}
        }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>📊 Отчет тестирования Zapret DPI</h1>
            <div class="subtitle">Автоматический тест стратегий обхода блокировок</div>
            <div>Дата тестирования: {datetime.now().strftime("%d.%m.%Y %H:%M:%S")}</div>
        </div>

        <div class="summary-card">
            <h2 style="color: #4fc3f7; margin-top: 0;">📈 Общая статистика</h2>
            <div style="color: #b0bec5; font-size: 0.9em; margin-bottom: 15px; font-style: italic;">
                * Частично рабочие стратегии: не работает либо YouTube, либо Discord
            </div>
            <div class="stats-grid">
                <div class="stat-item">
                    <div>Протестировано стратегий</div>
                    <div class="stat-value info">{len(results)}</div>
                </div>
                <div class="stat-item">
                    <div>Рабочих стратегий</div>
                    <div class="stat-value success">{len(working_strategies)}</div>
                </div>
                <div class="stat-item">
                    <div>Частично рабочих стратегий*</div>
                    <div class="stat-value warning">{len(partially_working_strategies)}</div>
                </div>
                <div class="stat-item">
                    <div>Не рабочих стратегий</div>
                    <div class="stat-value danger">{len(non_working_strategies)}</div>
                </div>
            </div>
        </div>
"""

        # Добавляем рекомендацию для лучшей стратегии
        if working_strategies:
            best_strategy = working_strategies[0]  # Уже отсортированы по эффективности
            html += f"""
        <div class="recommendation">
            <h3>⭐ Рекомендуемая стратегия (применена)</h3>
            <div style="font-size: 1.2em; margin-bottom: 10px;">
                <strong>{best_strategy.get('strategy', 'Неизвестная')}</strong>
                <span style="margin-left: 20px; color: #66bb6a;">
                    Эффективность: <strong>{best_strategy.get('success_rate', 0):.1f}%</strong>
                </span>
            </div>
            <div style="color: #b0bec5;">
                Успешно: {best_strategy.get('successful', 0)}/{best_strategy.get('total_targets', 0)} •
                Блокировок: {best_strategy.get('blocked', 0)} •
                Неудачно: {best_strategy.get('failed', 0)}
            </div>
        </div>
"""

        # Добавляем топ стратегий
        if working_strategies or partially_working_strategies or non_working_strategies:
            html += """
        <div class="top-strategies">
            <h2 style="color: #4fc3f7; margin-top: 0;">Краткая сводка по тесту</h2>
            <div class="top-strategies-list">
"""

            # Сначала выводим рабочие стратегии (отсортированы по убыванию эффективности)
            for strategy in working_strategies:
                strategy_name = strategy.get('strategy', 'Неизвестная')
                success_rate = strategy.get('success_rate', 0)

                html += f"""
                <div class="top-strategy-item working">
                    <div class="top-strategy-name">{strategy_name}</div>
                    <div class="top-strategy-percent working">{success_rate:.1f}%</div>
                    <div style="color: #b0bec5; font-size: 0.9em;">
                        Успешно: {strategy.get('successful', 0)}/{strategy.get('total_targets', 0)}
                    </div>
                </div>
"""

            # Затем выводим частично рабочие стратегии
            for strategy in partially_working_strategies:
                strategy_name = strategy.get('strategy', 'Неизвестная')
                success_rate = strategy.get('success_rate', 0)
                critical_reason = strategy.get('critical_fail_reason', '')

                html += f"""
                <div class="top-strategy-item partial">
                    <div class="top-strategy-name">{strategy_name}</div>
                    <div class="top-strategy-percent partial">{success_rate:.1f}%</div>
                    <div style="color: #b0bec5; font-size: 0.9em;">
                        Успешно: {strategy.get('successful', 0)}/{strategy.get('total_targets', 0)}
                        {f'<br><span style="color: #ffb74d;">⚠️ {critical_reason}</span>' if critical_reason else ''}
                    </div>
                </div>
"""

            # Затем выводим нерабочие стратегии
            for strategy in non_working_strategies:
                strategy_name = strategy.get('strategy', 'Неизвестная')
                success_rate = strategy.get('success_rate', 0)
                critical_reason = strategy.get('critical_fail_reason', '')

                html += f"""
                <div class="top-strategy-item non-working">
                    <div class="top-strategy-name">{strategy_name}</div>
                    <div class="top-strategy-percent non-working">{success_rate:.1f}%</div>
                    <div style="color: #b0bec5; font-size: 0.9em;">
                        Успешно: {strategy.get('successful', 0)}/{strategy.get('total_targets', 0)}
                        {f'<br><span style="color: #ff4444;">⚠️ {critical_reason}</span>' if critical_reason else ''}
                    </div>
                </div>
"""

            html += """
            </div>
        </div>
"""

        # Добавляем полную информацию по стратегиям
        html += """
        <h2 style="color: #4fc3f7; margin-bottom: 25px;">🎯 Детальные результаты по стратегиям</h2>
"""

        # Выводим сначала рабочие стратегии
        if working_strategies:
            html += f"""
        <h3 style="color: #66bb6a; margin-bottom: 15px;">✅ Рабочие стратегии</h3>
"""

            for i, result in enumerate(working_strategies, 1):
                html += self._generate_strategy_card(result, i)

        # Выводим частично рабочие стратегии
        if partially_working_strategies:
            html += f"""
        <h3 style="color: #ffb74d; margin-bottom: 15px; margin-top: 40px;">⚠️ Частично рабочие стратегии (работает только часть сервисов: YouTube / Discord / Telegram)*</h3>
"""

            for i, result in enumerate(partially_working_strategies, 1):
                html += self._generate_strategy_card(result, i + len(working_strategies))

        # Выводим нерабочие стратегии
        if non_working_strategies:
            # Фильтруем по типу нерабочих
            low_percent = [s for s in non_working_strategies if "Эффективность ниже порога" in s.get('critical_fail_reason', '')]
            both_broken = [s for s in non_working_strategies if "не работа" in s.get('critical_fail_reason', '')]

            if low_percent:
                html += f"""
        <h3 style="color: #ff7043; margin-bottom: 15px; margin-top: 40px;">❌ Не рабочие стратегии</h3>
"""

                for i, result in enumerate(low_percent, 1):
                    html += self._generate_strategy_card(result, i + len(working_strategies) + len(partially_working_strategies))

            if both_broken:
                html += f"""
        <h3 style="color: #ff4444; margin-bottom: 15px; margin-top: 40px;">🚫 Критические ошибки (критические сервисы не работают)</h3>
"""

                for i, result in enumerate(both_broken, 1):
                    html += self._generate_strategy_card(result, i + len(working_strategies) + len(partially_working_strategies) + len(low_percent))

        html += f"""
        <div class="timestamp">
            Сгенерировано Zapret DPI Manager • Steam Deck • {datetime.now().strftime("%d.%m.%Y %H:%M")}
        </div>
    </div>
</body>
</html>"""

        return html

    def _generate_strategy_card(self, result: Dict, index: int) -> str:
        """Генерирует HTML карточку для одной стратегии"""
        strategy_name = result.get('strategy', 'Неизвестная')
        success_rate = result.get('success_rate', 0)
        successful = result.get('successful', 0)
        total = result.get('total_targets', 1)
        failed = result.get('failed', 0)
        blocked = result.get('blocked', 0)
        mode = result.get('mode', 'standard')
        critical_fail = result.get('critical_fail', False)
        critical_reason = result.get('critical_fail_reason', '')

        # Определяем тип стратегии для цветового кодирования
        is_partial = False
        is_low_percent = False
        is_both_broken = False

        if critical_fail and critical_reason:
            if "Эффективность ниже порога" in critical_reason:
                is_low_percent = True
            elif " работает, " in critical_reason:
                is_partial = True
            elif "не работает" in critical_reason or "не работают" in critical_reason:
                is_both_broken = True  # Критические сервисы не работают

        # Определяем класс прогресс-бара
        progress_class = "progress-fill"
        if is_both_broken:
            progress_class += " danger-progress"
        elif is_low_percent:
            progress_class += " danger-progress"
        elif is_partial:
            progress_class += " warning-progress"
        elif success_rate < 50:
            progress_class += " danger-progress"
        elif success_rate < 80:
            progress_class += " warning-progress"

        # Определяем иконку для стратегии
        icon = "🔧"
        if 'http' in strategy_name.lower():
            icon = "🌐"
        elif 'tls' in strategy_name.lower():
            icon = "🔒"
        elif 'quic' in strategy_name.lower():
            icon = "⚡"
        elif 'mixed' in strategy_name.lower():
            icon = "🔄"

        # Добавляем иконку в зависимости от типа
        if is_both_broken:
            icon = "🚫"
        elif is_low_percent:
            icon = "❌"
        elif is_partial:
            icon = "⚠️"

        # Определяем цвет заголовка
        title_color = "#66bb6a"  # по умолчанию зеленый
        if is_both_broken:
            title_color = "#ff4444"  # красный для критических
        elif is_low_percent:
            title_color = "#ff7043"  # темно-оранжевый для низкого процента
        elif is_partial:
            title_color = "#ffb74d"  # оранжевый для частично рабочих

        html = f"""
        <div class="strategy-card">
            <div class="strategy-header">
                <div class="strategy-name">
                    {icon} {strategy_name}
                    <span class="strategy-badge">{mode.upper()}</span>
                    {f"<span style='color: {title_color}; margin-left: 10px; font-size: 0.9em;'>🚫 КРИТИЧЕСКАЯ ОШИБКА</span>" if is_both_broken else ""}
                    {f"<span style='color: {title_color}; margin-left: 10px; font-size: 0.9em;'>❌ НИЗКАЯ ЭФФЕКТИВНОСТЬ</span>" if is_low_percent else ""}
                    {f"<span style='color: {title_color}; margin-left: 10px; font-size: 0.9em;'>⚠️ ЧАСТИЧНО РАБОТАЕТ</span>" if is_partial else ""}
                </div>
                <div style="font-size: 1.3em; font-weight: bold; color: {title_color};">
                    {success_rate:.1f}%
                </div>
            </div>
    """

        # Добавляем блок с предупреждением в зависимости от типа
        if is_both_broken:
            html += f"""
            <div class="critical-fail" style="margin-bottom: 20px;">
                <h3>⚠️ Критическая ошибка</h3>
                <div style="color: #ffaaaa; font-size: 1.1em;">
                    {critical_reason}
                </div>
            </div>
    """
        elif is_low_percent:
            html += f"""
            <div class="low-percent-warning" style="margin-bottom: 20px;">
                <h3>⚠️ Низкая эффективность</h3>
                <div style="color: #ffb8a3; font-size: 1.1em;">
                    {critical_reason}
                </div>
            </div>
    """
        elif is_partial:
            html += f"""
            <div class="partial-warning" style="margin-bottom: 20px;">
                <h3>⚠️ Частично работает</h3>
                <div style="color: #ffd699; font-size: 1.1em;">
                    {critical_reason}
                </div>
            </div>
    """

        html += f"""
            <div class="progress-container">
                <div class="progress-label">
                    <span>Эффективность</span>
                    <span>{successful}/{total} успешно</span>
                </div>
                <div class="progress-bar">
                    <div class="{progress_class}" style="width: {success_rate}%"></div>
                </div>
            </div>

            <div style="display: flex; gap: 20px; margin: 15px 0;">
                <div style="text-align: center;">
                    <div style="font-size: 1.8em; color: #66bb6a; font-weight: bold;">{successful}</div>
                    <div style="font-size: 0.9em; color: #b0bec5;">Успешно</div>
                </div>
                <div style="text-align: center;">
                    <div style="font-size: 1.8em; color: #ff7043; font-weight: bold;">{failed}</div>
                    <div style="font-size: 0.9em; color: #b0bec5;">Неудачно</div>
                </div>
                <div style="text-align: center;">
                    <div style="font-size: 1.8em; color: #ffb74d; font-weight: bold;">{blocked}</div>
                    <div style="font-size: 0.9em; color: #b0bec5;">Блокировки</div>
                </div>
            </div>
    """

        # Добавляем детали по целям с отладочной информацией
        if result.get('target_results'):
            html += """
            <div class="target-list">
                <h3 style="color: #4fc3f7; margin-top: 0; font-size: 1.1em;">Детальные результаты:</h3>
                <div class="target-grid">
    """

            for target_result in result.get('target_results', []):
                target_name = target_result.get('target_name', 'Неизвестная цель')
                details = target_result.get('details', 'Нет данных')
                protocol = target_result.get('protocol', 'N/A')
                success = target_result.get('success', False)
                blocked = target_result.get('blocked', False)

                # Определяем класс и иконку
                item_class = "target-item"
                icon = "✅"

                if blocked:
                    item_class += " blocked"
                    icon = "🛑"
                elif not success:
                    item_class += " failed"
                    icon = "❌"

                html += f"""
                    <div class="{item_class}">
                        <div class="target-name">{icon} {target_name}</div>
                        <div class="target-details">
                            <span class="protocol-badge">{protocol}</span>
                            {details}
                        </div>
                    </div>
    """

            html += """
                </div>
            </div>
    """

        html += "</div>"
        return html

    async def run_full_test(self, mode: str = "standard",
                            strategies: Optional[List[str]] = None,
                            stop_callback: Optional[callable] = None,
                            progress_callback: Optional[callable] = None) -> List[Dict]:
        """
        Выполняет полное тестирование всех стратегий
        """
        def report_progress(phase: str, current: int, total: int, label: str = "") -> None:
            """Сообщает интерфейсу, какая фаза и какая стратегия сейчас идёт."""
            if progress_callback is None:
                return
            try:
                progress_callback(phase, int(current), int(total), str(label))
            except Exception:  # noqa: BLE001 - прогресс не должен рушить прогон
                pass

        print("🚀 Zapret DPI Strategy Tester")
        print("="*60)

        # Сбрасываем флаг остановки
        self.stop_requested = False

        # Получаем список стратегий
        if strategies is None:
            strategies = self.get_available_strategies()

        if not strategies:
            print("❌ Не найдено ни одной стратегии для тестирования")
            print(f"   Проверьте папку: {self.strategies_dir}")
            return []

        print(f"📁 Папка стратегий: {self.strategies_dir}")
        print(f"📋 Будет протестировано: {len(strategies)} стратегий")
        print(f"🎯 Режим тестирования: {mode}")
        print(f"🌐 Сеть: {self._network_label()}")
        print("="*60)

        all_results: List[Dict] = []
        quick_results: Dict[str, Dict] = {}
        final_results: Dict[str, Dict] = {}
        finalists: List[str] = []
        quick_targets = self._load_quick_targets()
        full_targets = self._load_targets(mode)
        print(
            f"🔎 Быстрых целей: {len(quick_targets)}, полный набор: {len(full_targets)}"
        )

        def stop_now() -> bool:
            return self.stop_requested or bool(stop_callback and stop_callback())

        def print_rating(result: Dict) -> None:
            if mode == "YouTube/Discord":
                youtube_passed = result.get('youtube_passed')
                discord_passed = result.get('discord_passed')
                telegram_passed = result.get('telegram_passed')

                def mark(value):
                    if value is True:
                        return "✅"
                    if value is None:
                        return "➖"
                    return "❌"

                marks = (
                    f"YouTube: {mark(youtube_passed)}, "
                    f"Discord: {mark(discord_passed)}, "
                    f"Telegram: {mark(telegram_passed)}"
                )
                checked = [v for v in (youtube_passed, discord_passed, telegram_passed) if v is not None]
                if checked and all(v is True for v in checked):
                    rating = "⭐ ОТЛИЧНО"
                elif any(v is True for v in checked):
                    rating = "⚠️  ЧАСТИЧНО"
                elif checked:
                    rating = "❌ ПЛОХО"
                else:
                    rating = "❓ НЕИЗВЕСТНО"
                print(f"   Результат: {rating} ({marks})")
                return

            success = result.get('successful', 0)
            total = result.get('total_targets', 0)
            success_rate = result.get('success_rate', 0)
            if mode == "dpi":
                if success_rate >= 80:
                    rating = "✅ ХОРОШО"
                elif success_rate >= 60:
                    rating = "⚠️  НОРМАЛЬНО"
                else:
                    rating = "❌ ПЛОХО"
                print(f"   Результат: {rating} ({success_rate:.1f}%)")
                return

            youtube_passed = result.get('youtube_passed', False)
            discord_passed = result.get('discord_passed', False)
            if success_rate >= 80 and youtube_passed and discord_passed:
                rating = "⭐ ОТЛИЧНО"
            elif success_rate >= 60 and (youtube_passed or discord_passed):
                rating = "✅ ХОРОШО"
            elif success_rate >= 60:
                rating = "⚠️  НОРМАЛЬНО"
            else:
                rating = "❌ ПЛОХО"
            yt_status = "✅" if youtube_passed else "❌"
            dc_status = "✅" if discord_passed else "❌"
            print(f"   Результат: {rating} ({success}/{total} успешно, {success_rate:.1f}%)")
            tg_passed = result.get('telegram_passed')
            if tg_passed is None:
                print(f"              YouTube: {yt_status}, Discord: {dc_status}")
            else:
                tg_status = "✅" if tg_passed else "❌"
                print(f"              YouTube: {yt_status}, Discord: {dc_status}, Telegram: {tg_status}")

        # --- Фаза 1: отсев по быстрым целям --------------------------------
        print(f"\n🔎 Фаза 1: {len(strategies)} стратегий по {len(quick_targets)} быстрым целям")
        report_progress("Фаза 1", 0, len(strategies))
        for i, strategy in enumerate(strategies, 1):
            report_progress("Фаза 1", i, len(strategies), strategy)
            if stop_now():
                print("\n⏹️  Тестирование остановлено пользователем")
                break
            print(f"\n[Фаза 1: {i}/{len(strategies)}] {strategy}")
            try:
                result = await self.test_strategy(
                    strategy, mode, targets=quick_targets, phase="quick"
                )
            except Exception as exc:  # noqa: BLE001 - одна стратегия не должна рушить прогон
                print(f"   ❌ Ошибка быстрой проверки: {exc}")
                result = {
                    "strategy": strategy,
                    "mode": mode,
                    "phase": "quick",
                    "error": str(exc),
                    "success": False,
                    "success_rate": 0,
                    "successful": 0,
                    "total_targets": len(quick_targets),
                    "target_results": [],
                }
            quick_results[strategy] = result
            passed = int(result.get("successful", 0) or 0)
            total = int(result.get("total_targets", 0) or 0)
            print(f"   Быстрый результат: {passed}/{total}")
            if result.get("error") == "Test stopped by user":
                break

        # --- Финалисты -----------------------------------------------------
        # В полную фазу идут ВСЕ стратегии с максимальным результатом быстрой
        # фазы (9/9 → все, у кого 9/9; 8/9 → все, у кого 8/9), а не top-N:
        # иначе при равенстве отбрасывалась бы часть лучших.
        if not stop_now():
            quick_success = {
                name: int(quick_results.get(name, {}).get("successful", 0) or 0)
                for name in strategies
            }
            best_quick = max(quick_success.values(), default=0)
            if best_quick > 0:
                finalists = [
                    name for name in strategies if quick_success[name] == best_quick
                ]
            print(
                f"\n🏁 Лучший быстрый результат: {best_quick}/{len(quick_targets)}, "
                f"финалистов: {len(finalists)}"
            )
        print(f"🏁 Финалисты: {', '.join(finalists) or '—'}")

        # --- Фаза 2: полный набор только для финалистов --------------------
        report_progress("Фаза 2", 0, len(finalists))
        for j, strategy in enumerate(finalists, 1):
            report_progress("Фаза 2", j, len(finalists), strategy)
            if stop_now():
                print("\n⏹️  Фаза 2 остановлена пользователем")
                break
            print(f"\n[Фаза 2: {j}/{len(finalists)}] {strategy} — {len(full_targets)} целей")
            try:
                result = await self.test_strategy(strategy, mode, phase="full")
            except Exception as exc:  # noqa: BLE001
                print(f"   ❌ Ошибка полной проверки: {exc}")
                continue
            result["quick_passed"] = int(quick_results.get(strategy, {}).get("successful", 0) or 0)
            result["quick_total"] = int(quick_results.get(strategy, {}).get("total_targets", 0) or 0)
            final_results[strategy] = result
            print_rating(result)
            if result.get("error") == "Test stopped by user":
                break

        # --- Итог: полные результаты финалистов + быстрые остальных --------
        for name in strategies:
            if name in final_results:
                continue
            quick = quick_results.get(name)
            if quick:
                all_results.append(quick)
        all_results = list(final_results.values()) + all_results

        if all_results and not self.stop_requested:
            # СОХРАНЯЕМ СПИСОК РАБОЧИХ СТРАТЕГИЙ В ЗАВИСИМОСТИ ОТ РЕЖИМА
            working_names = []
            for result in all_results:
                # Быстрый прогон не подтверждает работоспособность: в рабочие
                # попадают только стратегии, прошедшие полный набор целей.
                if result.get("phase") != "full":
                    continue
                success_rate = result.get('success_rate', 0)
                youtube_passed = result.get('youtube_passed', False)
                discord_passed = result.get('discord_passed', False)

                if mode == "YouTube/Discord":
                    # РЕЖИМ YouTube/Discord/Telegram - все проверенные сервисы должны работать
                    checked = [
                        result.get('youtube_passed'),
                        result.get('discord_passed'),
                        result.get('telegram_passed'),
                    ]
                    checked = [value for value in checked if value is not None]
                    if checked and all(value is True for value in checked):
                        working_names.append(result.get('strategy', ''))
                elif mode == "dpi":
                    # РЕЖИМ DPI - только по проценту
                    if success_rate >= 70:  # Порог для DPI режима
                        working_names.append(result.get('strategy', ''))
                else:
                    # СТАНДАРТНЫЙ РЕЖИМ - старая логика + Telegram (если проверялся)
                    checked = [youtube_passed, discord_passed]
                    if result.get('telegram_passed') is not None:
                        checked.append(result.get('telegram_passed'))
                    if success_rate >= 60 and all(value is True for value in checked):
                        working_names.append(result.get('strategy', ''))

            try:
                # Всегда перезаписываем файл: пустой список означает «рабочих нет».
                working_strategies_file = self.utils_dir / "working_strategies.txt"
                with open(working_strategies_file, 'w', encoding='utf-8') as f:
                    for name in working_names:
                        if name:  # Проверяем что имя не пустое
                            f.write(name + '\n')

                mode_label = "YouTube/Discord" if mode == "YouTube/Discord" else "DPI" if mode == "dpi" else "стандартный"
                if working_names:
                    print(f"\n💾 Сохранено {len(working_names)} рабочих стратегий для режима '{mode_label}'")
                else:
                    print(f"\n💾 Рабочих стратегий нет — working_strategies.txt очищен (режим '{mode_label}')")
            except Exception as e:
                print(f"⚠️ Не удалось сохранить список рабочих стратегий: {e}")

            # ГЕНЕРИРУЕМ ОТЧЕТ С УЧЕТОМ РЕЖИМА
            report_filename = None
            if mode == "YouTube/Discord":
                report_filename = f"youtube_discord_test_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
            elif mode == "dpi":
                report_filename = f"dpi_test_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"
            else:
                report_filename = f"standard_test_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.html"

            report_progress("Готово", len(all_results), len(all_results))
            report_path = self.generate_report(all_results, report_filename)

            if mode == "YouTube/Discord":
                print(f"\n✅ Тестирование YouTube/Discord/Telegram завершено!")
            elif mode == "dpi":
                print(f"\n✅ DPI тестирование завершено!")
            else:
                print(f"\n✅ Тестирование завершено!")

            print(f"📄 Отчет сохранен: {report_path}")
            print("   ℹ️  Отчёт открывается в отдельном окне приложения")

        elif self.stop_requested:
            print(f"\n⏹️  Тестирование остановлено")
            print(f"   Протестировано стратегий: {len(all_results)}")
            # Можно сохранить частичный отчет
            if all_results:
                report_filename = "partial_test_report.html"
                if mode == "YouTube/Discord":
                    report_filename = "partial_youtube_discord_report.html"
                elif mode == "dpi":
                    report_filename = "partial_dpi_report.html"

                report_path = self.generate_report(all_results, report_filename)
                print(f"📄 Частичный отчет сохранен: {report_path}")

        report_progress("Готово", len(all_results), len(all_results))
        return all_results

# Упрощенная функция для использования
async def test_all_strategies(project_root: str, mode: str = "standard",
                            sudo_password: Optional[str] = None,
                            stop_callback: Optional[callable] = None) -> List[Dict]:
    """
    Простая функция для тестирования всех стратегий
    """
    tester = StrategyTester(project_root, sudo_password)
    return await tester.run_full_test(mode, stop_callback=stop_callback)


if __name__ == "__main__":
    # Пример использования из командной строки
    import sys
    import getpass

    async def main():
        home_dir = os.path.expanduser("~")
        project_root = os.path.join(home_dir, "Zapret_DPI_Manager")

        if len(sys.argv) > 1:
            mode = sys.argv[1]
        else:
            print("Выберите режим тестирования:")
            print("  1. Standard (YouTube, Discord, Telegram)")
            print("  2. DPI (технический тест)")
            choice = input("Ваш выбор (1/2): ").strip()
            mode = "dpi" if choice == "2" else "standard"

        print("\n🔐 Для тестирования требуется пароль sudo")
        sudo_password = getpass.getpass("Введите пароль sudo: ")

        if not sudo_password:
            print("❌ Пароль не введен. Тестирование невозможно.")
            sys.exit(1)

        tester = StrategyTester(project_root, sudo_password)
        await tester.run_full_test(mode)

    asyncio.run(main())
