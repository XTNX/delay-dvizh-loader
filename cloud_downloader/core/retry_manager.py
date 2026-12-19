"""Повторы: экспоненциальная задержка с jitter и ограничением числа попыток."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass

from .errors import NoInternet, RateLimited


@dataclass
class RetryPolicy:
    max_attempts: int = 8
    base: float = 1.0
    cap: float = 60.0
    no_internet_cap: float = 30.0
    no_internet_attempts: int = 120  # ≈ час ожидания связи, затем задача встаёт на паузу

    def delay(self, attempt: int, exc: BaseException | None = None) -> float:
        if isinstance(exc, RateLimited) and exc.retry_after:
            return min(max(exc.retry_after, 1.0), 600.0) + random.uniform(0, 1)
        cap = self.no_internet_cap if isinstance(exc, NoInternet) else self.cap
        raw = min(cap, self.base * (2 ** max(0, attempt - 1)))
        return raw / 2 + random.uniform(0, raw / 2)  # «equal jitter»

    def allowed(self, attempt: int, exc: BaseException | None = None) -> bool:
        limit = self.no_internet_attempts if isinstance(exc, NoInternet) else self.max_attempts
        return attempt < limit

    async def sleep(self, attempt: int, exc: BaseException | None = None) -> None:
        await asyncio.sleep(self.delay(attempt, exc))
