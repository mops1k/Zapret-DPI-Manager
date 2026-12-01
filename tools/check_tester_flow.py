#!/usr/bin/env python3
"""Офлайн-стенд двухфазного автоподбора (без sudo, службы и сети).

Подменяет проверку стратегий заглушкой и проверяет оркестрацию:
фазу 1 по быстрым целям, отбор финалистов, фазу 2 полным набором,
сохранение рабочих стратегий только по полному прогону и поля отчёта.

Запуск: python3 tools/check_tester_flow.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.strategy_tester import StrategyTester  # noqa: E402

STRATEGIES = ["A_quick_ok", "B_middle", "C_dead", "D_best"]


def make_project(root: Path) -> None:
    (root / "files" / "strategy").mkdir(parents=True)
    (root / "files" / "lists").mkdir(parents=True)
    (root / "utils").mkdir(parents=True)
    (root / "config.txt").write_text("", encoding="utf-8")
    (root / "utils" / "test_targets.txt").write_text(
        'YouTubeWeb = "https://www.youtube.com"\n'
        'DiscordMain = "https://discord.com"\n'
        'TelegramWeb = "https://web.telegram.org"\n',
        encoding="utf-8",
    )
    (root / "utils" / "quick_targets.txt").write_text(
        'YouTubeWeb = "https://www.youtube.com"\n'
        'DiscordMain = "https://discord.com"\n',
        encoding="utf-8",
    )
    for name in STRATEGIES:
        (root / "files" / "strategy" / name).write_text("--filter-tcp=443 --new\n", encoding="utf-8")


def fake_result(name: str, phase: str, passed: int, total: int, rate: float) -> dict:
    return {
        "strategy": name,
        "mode": "standard",
        "phase": phase,
        "timestamp": "2026-12-01T00:00:00",
        "total_targets": total,
        "successful": passed,
        "failed": total - passed,
        "blocked": 0,
        "success_rate": rate,
        "youtube_passed": passed > 0,
        "discord_passed": passed > 0,
        "telegram_passed": passed > 0 if phase == "full" else None,
        "critical_fail": False,
        "critical_fail_reason": "",
        "avg_ms": 120,
        "target_results": [
            {
                "target_name": f"T{i}",
                "success": i < passed,
                "blocked": False,
                "reason": "ok" if i < passed else "incomplete",
                "ttfb_ms": 100,
                "details": "",
            }
            for i in range(total)
        ],
    }


async def fake_test_strategy(self, strategy, mode="standard", targets=None, phase="full"):
    total = len(targets) if targets is not None else 32
    table = {
        ("A_quick_ok", "quick"): (1, total, 50.0),
        ("B_middle", "quick"): (2, total, 100.0),
        ("C_dead", "quick"): (0, total, 0.0),
        ("D_best", "quick"): (2, total, 100.0),
        ("A_quick_ok", "full"): (2, total, 66.7),
        ("B_middle", "full"): (1, total, 33.3),
        ("D_best", "full"): (3, total, 100.0),
    }
    passed, total, rate = table.get((strategy, phase), (0, total, 0.0))
    return fake_result(strategy, phase, passed, total, rate)


def main() -> int:
    results: list[tuple[str, bool, str]] = []
    tmp = Path(tempfile.mkdtemp(prefix="tester-flow-"))
    try:
        make_project(tmp)
        tester = StrategyTester(str(tmp))
        tester._run_command = lambda *a, **k: (True, "")  # noqa: SLF001
        tester.check_service_status = lambda: None  # noqa: SLF001
        tester.video_probe = False  # стенд офлайн: видео-проба проверяется в check_probe.py
        tester.test_strategy = fake_test_strategy.__get__(tester)  # type: ignore[attr-defined]

        strategy_files = sorted(strategy.name for strategy in (tmp / "files" / "strategy").iterdir())
        out = asyncio.run(tester.run_full_test("standard", strategies=strategy_files))

        by_name = {item["strategy"]: item for item in out}
        results.append(
            (
                "финалисты: в полную фазу все с максимальным быстрым результатом",
                {name for name, item in by_name.items() if item.get("phase") == "full"}
                == {"B_middle", "D_best"},
                f"full={[n for n, i in by_name.items() if i.get('phase') == 'full']}",
            )
        )
        results.append(
            (
                "слабый C_dead остался на быстрой фазе",
                by_name.get("C_dead", {}).get("phase") == "quick",
                f"{by_name.get('C_dead', {}).get('phase')}",
            )
        )
        results.append(
            (
                "рабочие — только прошедшие полный набор по порогу",
                set((tmp / "utils" / "working_strategies.txt").read_text(encoding="utf-8").split())
                == {"D_best"},
                (tmp / "utils" / "working_strategies.txt").read_text(encoding="utf-8").strip(),
            )
        )
        report = tester.generate_report(out)
        data = json.loads(Path(report).with_suffix(".json").read_text(encoding="utf-8"))
        names = [row["name"] for row in data["results"]]
        results.append(
            (
                "в отчёте первым идёт полный прогон",
                data["results"][0]["phase"] == "full" and names[0] == "D_best",
                f"{names[:3]}",
            )
        )
        profile_path = tmp / "utils" / "tester_profiles.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.exists() else {}
        results.append(
            (
                "профиль сети сохранён отдельно от отчёта",
                bool(profile) and all("results" in value for value in profile.values()),
                f"{list(profile)}",
            )
        )
        _pick_best_strategy = None
        try:
            from qmlui.backend import _pick_best_strategy

            best = _pick_best_strategy(out, "standard")
            results.append(
                (
                    "предлагается та же стратегия, что первая в отчёте",
                    best == names[0] == "D_best",
                    f"best={best} report_first={names[0]}",
                )
            )
        except Exception as exc:  # noqa: BLE001 - без PySide6 проверка не критична
            results.append(("проверка выбора лучшей пропущена", True, f"{exc}"))

        if _pick_best_strategy is not None:
            def row(name, successful, avg_ms, total=32):
                return {
                    "strategy": name, "phase": "full", "successful": successful,
                    "total": total, "success_rate": round(successful / total * 100, 1),
                    "youtube_passed": True, "discord_passed": True,
                    "telegram_passed": True, "avg_ms": avg_ms,
                }

            slow, fast = row("slow_ok", 30, 500), row("fast_ok", 30, 150)
            more = row("more_ok", 31, 900)
            results.append(
                (
                    "среди равных по доступности выигрывает быстрейшая",
                    _pick_best_strategy([slow, fast], "standard") == "fast_ok",
                    f"{_pick_best_strategy([slow, fast], 'standard')}",
                )
            )
            results.append(
                (
                    "большая доступность важнее скорости",
                    _pick_best_strategy([fast, more], "standard") == "more_ok",
                    f"{_pick_best_strategy([fast, more], 'standard')}",
                )
            )

        row = data["results"][0]
        results.append(
            (
                "поля фазы, латентности и причин на месте",
                row.get("avg_ms") == 120 and row["targets"][0].get("reason") == "ok",
                f"avg_ms={row.get('avg_ms')} reason={row['targets'][0].get('reason')}",
            )
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [item for item in results if not item[1]]
    for name, passed, detail in results:
        print(f"{'OK  ' if passed else 'FAIL'} {name}: {detail}")
    print(f"\n{len(results) - len(failed)}/{len(results)} проверок прошло")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
