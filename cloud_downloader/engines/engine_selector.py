"""Выбор движка для файла."""

from __future__ import annotations

from .aria2_engine import Aria2Engine
from .async_engine import AsyncEngine
from .base import DownloadEngine, FileTarget


class EngineSelector:
    def __init__(self) -> None:
        self.async_engine = AsyncEngine()
        self._aria2: Aria2Engine | None = None

    def aria2(self) -> Aria2Engine:
        if self._aria2 is None:
            self._aria2 = Aria2Engine()
        return self._aria2

    def choose(self, target: FileTarget, preference: str) -> DownloadEngine:
        """auto → собственный движок (полный контроль докачки, проверка версий, MEGA).
        aria2 → только если aria2c найден и источник не требует расшифровки."""
        if preference == "aria2":
            a = self.aria2()
            if a.supports(target):
                return a
        return self.async_engine

    async def close(self) -> None:
        if self._aria2:
            await self._aria2.close()
