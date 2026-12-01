"""Постоянные объединённые списки IPSet для nfqws (применение без перезапуска).

Почему не временный каталог: starter.sh копирует списки в $TEMP_DIR и удаляет
его после запуска. nfqws в этой схеме не может перечитать новые диапазоны —
изменение списка требовало перезапуска службы. Здесь merged-файлы лежат в
постоянном каталоге (/run/zapret-ipset/<uid-hash>), nfqws замечает их
изменение сам, а UI пересобирает файлы через sudo без рестарта.

Модуль работает и как CLI (``python3 -I``) под root из starter.sh, и из
приложения: ``prepare(manager_dir)`` печатает путь каталога.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
from pathlib import Path

MERGED_LISTS = {
    "ipset-all_merged.txt": ("ipset-all.txt", "ipset-all_user.txt"),
    "ipset-exclude_merged.txt": ("ipset-exclude.txt", "ipset-exclude_user.txt"),
}
RUNTIME_BASE = Path("/run/zapret-ipset")


def manager_root(manager_dir: str | Path | None = None) -> Path:
    if manager_dir is not None:
        return Path(manager_dir)
    return Path.home() / "Zapret_DPI_Manager"


def runtime_key(manager_dir: str | Path | None = None) -> str:
    root = manager_root(manager_dir).resolve()
    try:
        uid = root.stat().st_uid
    except OSError:
        uid = os.getuid()
    digest = hashlib.sha256(os.fsencode(str(root))).hexdigest()[:16]
    return f"{uid}-{digest}"


def runtime_directory(manager_dir: str | Path | None = None) -> Path:
    """Постоянный каталог merged-списков.

    /run предпочтителен (переживает очистку /tmp, читается nfqws с
    пониженными capabilities), но до первого запуска службы root мог ещё не
    создать каталог. В этом случае UI пока работает с /tmp-копией, а
    starter.sh пересоберёт списки в /run при старте.
    """
    key = runtime_key(manager_dir)
    provisioned = RUNTIME_BASE / key
    if provisioned.is_dir() and not provisioned.is_symlink():
        return provisioned
    return Path("/tmp") / ("zapret-ipset-" + key)


def _read_lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def merged_lines(manager_dir: str | Path, target: str) -> list[str]:
    base, user = MERGED_LISTS[target]
    root = manager_root(manager_dir) / "files" / "lists"
    seen: set[str] = set()
    result: list[str] = []
    for name in (base, user):
        for line in _read_lines(root / name):
            if line not in seen:
                seen.add(line)
                result.append(line)
    return result


def _write_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(manager_dir: str | Path | None = None) -> Path:
    """Создаёт каталог и пересобирает merged-списки; возвращает путь каталога."""
    root = manager_root(manager_dir)
    key = runtime_key(root)
    target = RUNTIME_BASE / key
    try:
        RUNTIME_BASE.mkdir(mode=0o755, parents=True, exist_ok=True)
        if target.is_symlink():
            raise ValueError("символическая ссылка каталога IPSet не поддерживается")
        target.mkdir(mode=0o755, exist_ok=True)
        os.chmod(target, 0o755)
    except OSError:
        # Без root /run недоступен: работаем в /tmp (каталог существует, пока
        # не удалён; starter.sh пересоберёт его в /run при следующем старте).
        target = Path("/tmp") / ("zapret-ipset-" + key)
        target.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(target, 0o755)

    for name in MERGED_LISTS:
        lines = merged_lines(root, name)
        _write_atomic(target / name, "\n".join(lines) + ("\n" if lines else ""))
    return target


def rebuild(manager_dir: str | Path | None = None) -> Path:
    """Повторная сборка merged-списков (hot apply из интерфейса)."""
    return prepare(manager_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подготовка постоянных IPSet-списков")
    parser.add_argument("manager_dir")
    parser.add_argument("--rebuild", action="store_true", help="пересобрать существующие списки")
    args = parser.parse_args(argv)
    root = Path(args.manager_dir)
    if not (root / "files" / "lists").is_dir():
        print(f"Error: нет {root / 'files' / 'lists'}", file=sys.stderr)
        return 2
    try:
        print(prepare(root))
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
