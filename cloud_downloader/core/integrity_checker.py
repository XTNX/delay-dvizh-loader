"""Проверка целостности.

Различаем два уровня:
* `complete` — размер совпал и все диапазоны записаны (проверка полноты);
* `content` — совпала контрольная сумма, которую дал источник (подтверждённое содержимое).
ETag контрольной суммой не считается.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

from .errors import IntegrityError

SUPPORTED = ("sha256", "sha1", "md5")
VERIFIED_CONTENT = "content"
VERIFIED_COMPLETE = "complete"


def hash_file(path: Path, algos: list[str], chunk: int = 4 * 1024 * 1024,
              progress: Callable[[int], None] | None = None) -> dict[str, str]:
    hashers = {a: hashlib.new(a) for a in algos}
    with open(path, "rb", buffering=0) as f:
        buf = bytearray(chunk)
        view = memoryview(buf)
        while True:
            n = f.readinto(buf)
            if not n:
                break
            for h in hashers.values():
                h.update(view[:n])
            if progress:
                progress(n)
    return {a: h.hexdigest() for a, h in hashers.items()}


def verify_file(path: Path, expected_size: int | None, checksums: dict[str, str], *,
                check_content: bool = True, missing_ranges: list[tuple[int, int]] | None = None,
                custom: Callable[[Path], bool] | None = None) -> str:
    """Возвращает уровень проверки или поднимает IntegrityError."""
    if missing_ranges:
        raise IntegrityError(f"missing ranges: {missing_ranges[:3]}")
    actual = os.path.getsize(path)
    if expected_size is not None and actual != expected_size:
        raise IntegrityError(f"size {actual} != {expected_size}")
    if not check_content:
        return VERIFIED_COMPLETE
    algos = [a for a in SUPPORTED if checksums.get(a)]
    if algos:
        got = hash_file(path, algos[:1])  # самый сильный доступный алгоритм
        a = algos[0]
        if got[a].lower() != checksums[a].lower():
            raise IntegrityError(f"{a} mismatch")
        return VERIFIED_CONTENT
    if custom is not None:
        if not custom(path):
            raise IntegrityError("provider checksum mismatch")
        return VERIFIED_CONTENT
    return VERIFIED_COMPLETE
