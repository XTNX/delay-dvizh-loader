"""Общий интерфейс движков загрузки и разделяемые объекты управления."""

from __future__ import annotations

import abc
import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.errors import Cancelled
from ..core.models import DirectLink, RemoteFile
from ..network.rate_limiter import ConnectionBudget, RateLimiter


class TransferControl:
    """Пауза / отмена задачи. Общий для всех файлов задачи."""

    def __init__(self) -> None:
        self._running = asyncio.Event()
        self._running.set()
        self.cancelled = False
        self.paused = False

    def pause(self) -> None:
        self.paused = True
        self._running.clear()

    def resume(self) -> None:
        self.paused = False
        self._running.set()

    def cancel(self) -> None:
        self.cancelled = True
        self._running.set()

    def check(self) -> None:
        if self.cancelled:
            raise Cancelled()

    @property
    def stop_requested(self) -> bool:
        return self.cancelled or self.paused

    async def wait_running(self) -> None:
        await self._running.wait()
        self.check()


@dataclass
class TransferStats:
    """Счётчики задачи для интерфейса и адаптации скорости."""

    bytes_total: int = 0  # получено из сети за всё время задачи (включая повторы)
    connections: int = 0
    segments: int = 0
    retries: int = 0
    requests: int = 0
    redownloaded: int = 0
    peak_speed: float = 0.0
    started: float = field(default_factory=time.monotonic)
    _samples: deque[tuple[float, int]] = field(default_factory=lambda: deque(maxlen=64))
    log: Callable[[str], None] = print

    def add(self, n: int) -> None:
        self.bytes_total += n

    def sample(self) -> float:
        now = time.monotonic()
        self._samples.append((now, self.bytes_total))
        while len(self._samples) > 2 and now - self._samples[0][0] > 5.0:
            self._samples.popleft()
        if len(self._samples) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self._samples[0], self._samples[-1]
        speed = (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0
        if now - self.started > 2:
            self.peak_speed = max(self.peak_speed, speed)
        return speed


@dataclass
class EngineContext:
    session: Any  # aiohttp.ClientSession
    control: TransferControl
    stats: TransferStats
    limiter: RateLimiter
    budget: ConnectionBudget
    settings: Any
    provider: str
    remembered_connections: int | None = None
    save_state: Callable[[dict], None] = lambda _s: None
    on_progress: Callable[[int], None] = lambda _n: None


@dataclass
class FileTarget:
    file_id: int
    remote: RemoteFile
    part_path: Path
    refresh: Callable[[RemoteFile], Awaitable[DirectLink]]
    state: dict  # segments / etag / last_modified / size из базы


@dataclass
class EngineResult:
    size: int
    etag: str
    last_modified: str
    missing: list[tuple[int, int]]
    connections_used: int
    avg_speed: float


class DownloadEngine(abc.ABC):
    name = "base"

    @abc.abstractmethod
    async def download(self, target: FileTarget, ctx: EngineContext) -> EngineResult:
        """Скачивает файл в target.part_path. Должен уважать паузу/отмену и сохранять прогресс."""

    def supports(self, target: FileTarget) -> bool:
        return True

    async def close(self) -> None:  # noqa: B027
        pass
