"""Мост между Qt и asyncio: менеджер загрузок живёт в отдельном потоке со своим циклом событий,
поэтому интерфейс никогда не подвисает во время скачивания."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from typing import Any

from PySide6.QtCore import QObject, Signal

from ..app.config import Settings
from ..core.download_manager import DownloadManager
from ..storage.database import Database


class Bridge(QObject):
    analysis_ready = Signal(str, object)
    analysis_failed = Signal(str, str)
    event = Signal(str, str, object)


class AsyncRunner:
    def __init__(self, settings: Settings, db: Database) -> None:
        self.bridge = Bridge()
        self.loop = asyncio.new_event_loop()
        self.manager = DownloadManager(settings, db, on_event=self._on_event)
        self._ready = threading.Event()
        self.thread = threading.Thread(target=self._main, name="download-loop", daemon=True)

    def _on_event(self, kind: str, job_id: str, data: dict) -> None:
        self.bridge.event.emit(kind, job_id, data)

    def _main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.manager.start())
        self._ready.set()
        self.loop.run_forever()

    def start(self) -> None:
        self.thread.start()
        self._ready.wait(15)

    def submit(self, coro: Coroutine[Any, Any, Any]) -> Future:
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def call(self, fn: Callable[..., Any], *args: Any) -> None:
        self.loop.call_soon_threadsafe(fn, *args)

    def analyze(self, url: str) -> None:
        async def run() -> None:
            try:
                res = await self.manager.analyze(url)
                self.bridge.analysis_ready.emit(url, res)
            except Exception as e:  # noqa: BLE001
                from ..core.errors import user_text

                self.bridge.analysis_failed.emit(url, user_text(e))

        self.submit(run())

    def stop(self) -> None:
        fut = self.submit(self.manager.close())
        try:
            fut.result(timeout=8)
        except Exception:  # noqa: BLE001, S110
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)
