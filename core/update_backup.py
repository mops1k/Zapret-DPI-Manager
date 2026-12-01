"""Резервная копия установленного менеджера перед обновлением и откат.

Зачем: обновление приложения копирует файлы поверх ~/Zapret_DPI_Manager.
Если архив битый или копирование прервалось, приложение остаётся в
полусостоянии (часть файлов новых, часть старых). Здесь — снимок перед
заменой и восстановление при сбое.

Не копируем ``vendor/`` (prebuilt PySide6, ~80 МБ) и кэши: они не меняются
обновлением и восстановление их не требует.
"""

from __future__ import annotations

import os
import shutil
import tarfile
import tempfile
from pathlib import Path

EXCLUDED_PREFIXES = (
    "vendor/",
    "__pycache__/",
    ".git/",
    "dist/",
)


def _skip(rel: str) -> bool:
    return any(rel.startswith(prefix) or f"/{prefix}" in rel for prefix in EXCLUDED_PREFIXES)


def backup_manager(manager_dir: Path, cache_dir: Path) -> Path | None:
    """Снимок менеджера в tar.gz; None, если снимать нечего/не удалось."""
    manager_dir = Path(manager_dir)
    if not manager_dir.is_dir():
        return None
    try:
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        stamp = __import__("time").strftime("%Y%m%d-%H%M%S")
        archive = cache_dir / f"manager_backup_{stamp}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for root, dirs, files in os.walk(manager_dir):
                rel_root = os.path.relpath(root, manager_dir).replace(os.sep, "/")
                if rel_root == ".":
                    rel_root = ""
                dirs[:] = [name for name in dirs
                           if not _skip(f"{rel_root}/{name}".lstrip("/") + "/")]
                for name in files:
                    path = Path(root) / name
                    rel = f"{rel_root}/{name}".lstrip("/")
                    if _skip(rel) or path.is_symlink():
                        continue
                    try:
                        tar.add(path, arcname=rel)
                    except OSError:
                        continue
        return archive
    except (OSError, tarfile.TarError) as exc:
        print(f"Не удалось создать резервную копию менеджера: {exc}")
        return None


def restore_manager(manager_dir: Path, archive: Path) -> bool:
    """Восстанавливает файлы из снимка (vendor и кэши не трогаются)."""
    manager_dir = Path(manager_dir)
    archive = Path(archive)
    if not archive.is_file():
        return False
    try:
        with tarfile.open(archive, "r:gz") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(path=manager_dir, filter="data")
            else:
                tar.extractall(path=manager_dir)
        return True
    except (OSError, tarfile.TarError) as exc:
        print(f"Не удалось восстановить менеджер: {exc}")
        return False


def cleanup_backup(archive: Path | None, keep: bool = True) -> None:
    """Удаляет снимок при успехе (по умолчанию оставляет для диагностики)."""
    if archive is None or keep:
        return
    try:
        Path(archive).unlink()
    except OSError:
        pass
