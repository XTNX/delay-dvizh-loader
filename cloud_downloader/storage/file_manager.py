"""Безопасная работа с файлами: имена Windows, защита от выхода за папку, место на диске, sparse-файлы."""

from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path, PurePosixPath

from ..core.errors import DiskFull, NoWritePermission

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)),
    "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³",
}
MAX_NAME = 200  # с запасом под «.part» и « (2)»


def sanitize_name(name: str, fallback: str = "file") -> str:
    """Делает имя файла допустимым для Windows, сохраняя смысл и расширение."""
    name = unicodedata.normalize("NFC", name or "")
    name = _INVALID.sub("_", name)
    name = name.strip().rstrip(". ")
    if not name or name in {".", ".."}:
        name = fallback
    stem, dot, ext = name.rpartition(".")
    base = stem if dot else name
    if base.upper() in _RESERVED or name.upper() in _RESERVED:
        name = "_" + name
    if len(name) > MAX_NAME:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 16:
            name = stem[: MAX_NAME - len(ext) - 1].rstrip(". ") + "." + ext
        else:
            name = name[:MAX_NAME].rstrip(". ")
    return name


def sanitize_rel_path(rel: str) -> str:
    """Очищает относительный путь из облака: без '..', абсолютных путей и запрещённых символов."""
    parts = []
    for part in PurePosixPath(rel.replace("\\", "/")).parts:
        if part in ("", ".", "..", "/"):
            continue
        parts.append(sanitize_name(part, "_"))
    return "/".join(parts) or "file"


def safe_join(root: Path, rel: str) -> Path:
    """Путь внутри root; поднимает ошибку при попытке выйти за пределы (Path Traversal)."""
    root_r = root.resolve()
    target = (root_r / sanitize_rel_path(rel)).resolve()
    if target != root_r and root_r not in target.parents:
        raise NoWritePermission(f"path escapes root: {rel!r}")
    return target


def unique_path(path: Path) -> Path:
    """Файл.ext → Файл (2).ext, если занято (учитывая и .part)."""
    if not path.exists() and not path.with_name(path.name + ".part").exists():
        return path
    stem, suffix = path.stem, path.suffix
    for i in range(2, 10_000):
        cand = path.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists() and not cand.with_name(cand.name + ".part").exists():
            return cand
    raise NoWritePermission("too many duplicates")


def free_space(path: Path) -> int:
    p = path
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def ensure_space(path: Path, need: int, reserve: int = 64 * 1024 * 1024) -> None:
    if need <= 0:
        return
    free = free_space(path)
    if free < need + reserve:
        raise DiskFull(f"need {need}, free {free}")


def check_writable(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".cdl-write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        raise NoWritePermission(str(e)) from e


def make_sparse(path: Path) -> bool:
    """Помечает файл как sparse на NTFS: запись в конец большого файла не вызывает заполнения нулями."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes

        FSCTL_SET_SPARSE = 0x000900C4
        GENERIC_WRITE = 0x40000000
        OPEN_EXISTING = 3
        FILE_SHARE_ALL = 0x7
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        h = k32.CreateFileW(str(path), GENERIC_WRITE, FILE_SHARE_ALL, None, OPEN_EXISTING, 0, None)
        if h in (None, wintypes.HANDLE(-1).value):
            return False
        try:
            returned = wintypes.DWORD()
            ok = k32.DeviceIoControl(wintypes.HANDLE(h), FSCTL_SET_SPARSE, None, 0, None, 0,
                                     ctypes.byref(returned), None)
            return bool(ok)
        finally:
            k32.CloseHandle(wintypes.HANDLE(h))
    except Exception:  # noqa: BLE001 — оптимизация необязательна
        return False


def preallocate(path: Path, size: int) -> None:
    """Создаёт .part нужного размера (sparse), чтобы сегменты писались по своим смещениям."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch()
    make_sparse(path)
    with open(path, "r+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() < size:
            f.truncate(size)


def atomic_finalize(part: Path, final: Path) -> None:
    """Атомарно переименовывает .part в итоговое имя (в пределах одного тома)."""
    with open(part, "rb+") as f:
        os.fsync(f.fileno())
    os.replace(part, final)
