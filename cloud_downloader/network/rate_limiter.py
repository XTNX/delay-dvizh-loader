"""Глобальное ограничение скорости (token bucket) и бюджет соединений."""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """Ограничение скорости по желанию пользователя. 0 — без ограничения (ничего не тормозит)."""

    def __init__(self, bytes_per_sec: int = 0) -> None:
        self.rate = bytes_per_sec
        self._tokens = float(bytes_per_sec)
        self._last = time.monotonic()
        self._lock = asyncio.Lock()

    def set_rate(self, bytes_per_sec: int) -> None:
        self.rate = max(0, int(bytes_per_sec))
        self._tokens = min(self._tokens, float(self.rate))

    async def consume(self, n: int) -> None:
        if self.rate <= 0:
            return
        async with self._lock:
            while True:
                now = time.monotonic()
                self._tokens = min(float(self.rate), self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= n or self._tokens >= self.rate:
                    self._tokens -= n
                    return
                await asyncio.sleep(max(0.005, (n - self._tokens) / self.rate))


class ConnectionBudget:
    """Общий лимит соединений, который делится между одновременно скачиваемыми файлами."""

    def __init__(self, total: int) -> None:
        self.total = total
        self._active: set[int] = set()

    def register(self, key: int) -> None:
        self._active.add(key)

    def release(self, key: int) -> None:
        self._active.discard(key)

    def allowance(self) -> int:
        return max(1, self.total // max(1, len(self._active)))
