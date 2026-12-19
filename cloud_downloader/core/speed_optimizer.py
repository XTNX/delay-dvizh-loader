"""Адаптивное число соединений: «восхождение на холм» с гистерезисом.

Правила:
* стартуем со значения по размеру файла (или запомненного для провайдера);
* каждые `interval` секунд сравниваем скорость с лучшей замеченной;
* прирост больше `gain` — добавляем соединения; нет прироста дважды подряд — фиксируемся;
* падение скорости при большем числе соединений — возвращаемся к лучшему значению;
* 429/503 — делим число соединений пополам и не наращиваем `cooldown` секунд;
* высокая доля ошибок/таймаутов или загрузка CPU > 90 % — не наращиваем.

Быстрый разгон: пока каждое новое соединение приносит почти столько же, сколько
прежние (сервер режет скорость на соединение), оцениваем раз в `warm_interval`
секунд и удваиваем число соединений. Первое же «не помогло» завершает разгон,
дальше работают обычные осторожные шаги.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..app.constants import GB, MB


def initial_connections(size: int | None, mode: str = "auto") -> int:
    """Стартовые гипотезы из ТЗ; дальше значение подстраивается по измерениям."""
    if size is None:
        n = 4
    elif size < 10 * MB:
        n = 1
    elif size < 100 * MB:
        n = 4
    elif size < 1 * GB:
        n = 8
    else:
        n = 12
    if mode == "max":
        n = min(32, n * 2) if n > 1 else 2
    return n


@dataclass
class SpeedOptimizer:
    current: int
    max_conn: int = 16
    min_conn: int = 1
    interval: float = 3.0
    gain: float = 0.08
    cooldown: float = 30.0
    aggressive: bool = False
    fixed: bool = False
    warm_interval: float = 1.0
    linear_share: float = 0.6  # доля «идеального» прироста, при которой считаем рост линейным

    warmup: bool = True
    best_conn: int = 0
    best_speed: float = 0.0
    best_per_conn: float = 0.0
    plateau: int = 0
    frozen_until: float = 0.0
    settled: bool = False
    _last_eval: float = field(default_factory=time.monotonic)
    _bytes_at_last: int = 0
    _errors: int = 0
    _requests: int = 0
    history: list[tuple[float, int, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.current = max(self.min_conn, min(self.max_conn, self.current))
        self.best_conn = self.current

    def note_request(self, ok: bool) -> None:
        self._requests += 1
        if not ok:
            self._errors += 1

    def throttled(self, retry_after: float | None = None) -> int:
        """Сервер ответил 429/503."""
        if self.fixed:
            return self.current
        self.current = max(self.min_conn, self.current // 2)
        self.best_conn = min(self.best_conn, self.current)
        self.frozen_until = time.monotonic() + max(self.cooldown, retry_after or 0)
        self.settled = False
        self.warmup = False
        return self.current

    def evaluate(self, total_bytes: int, cpu_percent: float = 0.0, active: int | None = None) -> int:
        """`active` — сколько соединений реально работало (может быть меньше `current`)."""
        now = time.monotonic()
        dt = now - self._last_eval
        if dt < (self.warm_interval if self.warmup else self.interval):
            return self.current
        speed = (total_bytes - self._bytes_at_last) / dt
        self._last_eval, self._bytes_at_last = now, total_bytes
        err_rate = self._errors / self._requests if self._requests else 0.0
        self._errors = self._requests = 0
        self.history.append((now, self.current, speed))
        del self.history[:-120]
        if self.fixed:
            return self.current

        used = max(1, min(active, self.current) if active else self.current)
        per_conn = speed / used
        if speed > self.best_speed * (1 + self.gain):
            linear = per_conn >= self.best_per_conn * self.linear_share
            self.best_speed, self.best_conn, self.plateau = speed, self.current, 0
            self.best_per_conn = max(self.best_per_conn, per_conn)
            can_grow = now >= self.frozen_until and err_rate < 0.2 and cpu_percent < 90 and not self.settled
            if can_grow and self.current < self.max_conn:
                if self.warmup and linear and used >= self.current:
                    step = self.current  # каждое соединение окупается — удваиваем
                elif self.warmup and used < self.current:
                    step = 0  # прошлое увеличение ещё не вступило в силу — ждём
                else:
                    self.warmup = False
                    step = max(1, self.current // 2) if self.aggressive else max(1, self.current // 4)
                self.current = min(self.max_conn, self.current + step)
        elif self.warmup:
            # Разгон перестал давать прирост: дальше осторожный режим, без штрафа за это окно.
            self.warmup = False
        elif speed < self.best_speed * 0.75 and self.current > self.best_conn:
            # Больше соединений — хуже: возвращаемся к лучшему значению и фиксируемся.
            self.current = self.best_conn
            self.settled = True
        else:
            self.plateau += 1
            if self.plateau >= 2:
                self.settled = True  # прироста нет — перестаём наращивать (без колебаний)
            if err_rate >= 0.3 and self.current > self.min_conn:
                self.current = max(self.min_conn, self.current - max(1, self.current // 4))
            # Медленная переоценка: скорость канала со временем меняется.
            self.best_speed *= 0.97
        return self.current
