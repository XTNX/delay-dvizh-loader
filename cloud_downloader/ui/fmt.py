"""Человекочитаемые размеры, скорость и время."""

from __future__ import annotations


def size(n: float | None) -> str:
    if n is None:
        return "—"
    units = ["Б", "КБ", "МБ", "ГБ", "ТБ"]
    v = float(n)
    for u in units:
        if abs(v) < 1024 or u == units[-1]:
            return f"{v:.0f} {u}" if u == "Б" else f"{v:.1f} {u}".replace(".", ",")
        v /= 1024
    return f"{v:.1f} ТБ"


def speed(bps: float) -> str:
    return f"{bps / 1024 / 1024:.1f} МБ/с".replace(".", ",")


def duration(sec: float | None) -> str:
    if sec is None:
        return "—"
    sec = int(sec)
    if sec < 60:
        return f"{sec} с"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} мин {s:02d} с"
    h, m = divmod(m, 60)
    return f"{h} ч {m:02d} мин"


def plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many
