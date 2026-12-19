"""Безопасная распаковка ZIP: защита от Zip Slip, архивных бомб, проверка CRC."""

from __future__ import annotations

import os
import shutil
import stat
import zipfile
from collections.abc import Callable
from pathlib import Path

from ..core.errors import DiskFull, IntegrityError
from ..storage.file_manager import free_space, safe_join, sanitize_rel_path

MAX_ENTRIES = 1_000_000
MAX_RATIO = 1000  # во сколько раз файл может быть больше сжатого
MAX_TOTAL_RATIO = 250


def check_zip(path: Path) -> tuple[int, int]:
    """Проверяет структуру архива без распаковки. → (число файлов, суммарный размер)."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as e:
        raise IntegrityError(f"bad zip: {e}") from e
    if len(infos) > MAX_ENTRIES:
        raise IntegrityError("too many entries")
    total = sum(i.file_size for i in infos)
    compressed = max(1, sum(i.compress_size for i in infos))
    if total > 2 * 1024**3 and total / compressed > MAX_TOTAL_RATIO:
        raise IntegrityError("zip bomb suspected (total ratio)")
    for i in infos:
        if i.compress_size and i.file_size / i.compress_size > MAX_RATIO and i.file_size > 100 * 1024**2:
            raise IntegrityError(f"zip bomb suspected: {i.filename}")
    return len(infos), total


def extract_zip(path: Path, dest: Path, progress: Callable[[int], None] | None = None) -> list[Path]:
    """Распаковывает в dest. Пути очищаются и не выходят за dest; CRC проверяется при чтении."""
    count, total = check_zip(path)
    if free_space(dest) < total + 64 * 1024**2:
        raise DiskFull("not enough space to extract")
    dest.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            # Символические ссылки (unix-режим в external_attr) не распаковываем.
            if stat.S_ISLNK(info.external_attr >> 16):
                continue
            rel = sanitize_rel_path(name)
            target = safe_join(dest, rel)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            tmp = target.with_name(target.name + ".part")
            with zf.open(info) as src, open(tmp, "wb") as dst:
                while True:
                    buf = src.read(1024 * 1024)
                    if not buf:
                        break
                    written += len(buf)
                    if written > info.file_size:  # заголовок врёт о размере
                        raise IntegrityError(f"entry larger than declared: {name}")
                    dst.write(buf)
                    if progress:
                        progress(len(buf))
            os.replace(tmp, target)
            out.append(target)
    return out


def move_tree_contents(src: Path, dest: Path) -> None:
    for p in src.iterdir():
        shutil.move(str(p), str(dest / p.name))
