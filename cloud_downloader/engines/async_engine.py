"""Собственный асинхронный движок на aiohttp: сегменты, адаптивный параллелизм, возобновление.

Почему он основной (см. ARCHITECTURE.md): полный контроль над состоянием сегментов в SQLite,
проверкой версии файла (ETag/Last-Modified/размер), обновлением истёкших ссылок через провайдера и
потоковыми преобразованиями (расшифровка MEGA) — aria2c этого не умеет.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp

from ..core.errors import (
    AccessDenied,
    Cancelled,
    DownloadError,
    LinkExpired,
    NoInternet,
    NotFound,
    Paused,
    QuotaExceeded,
    RateLimited,
    RemoteChanged,
    TransientNetworkError,
)
from ..core.models import DirectLink
from ..core.retry_manager import RetryPolicy
from ..core.speed_optimizer import SpeedOptimizer, initial_connections
from ..network.client import map_network_error, raise_for_status
from ..network.range_detector import parse_content_range
from ..storage.file_manager import ensure_space, preallocate
from .base import DownloadEngine, EngineContext, EngineResult, FileTarget
from .segment_manager import Segment, SegmentManager

CHUNK = 256 * 1024
FLUSH_AT = 1024 * 1024  # буфер соединения перед записью: память не зависит от размера файла
SAVE_EVERY = 2.0
UNKNOWN_END = 2**62

_IO_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="disk-io")


def _write_at(fh, offset: int, data: bytes) -> None:
    fh.seek(offset)
    fh.write(data)


def _fsync(path: Path) -> None:
    with open(path, "rb+") as f:
        os.fsync(f.fileno())


def _strong_etag(etag: str) -> str:
    return etag if etag and not etag.startswith("W/") else ""


class _StopWorker(Exception):
    pass


class _FileDownload:
    def __init__(self, t: FileTarget, ctx: EngineContext) -> None:
        self.t = t
        self.ctx = ctx
        self.s = ctx.settings
        self.retry = RetryPolicy(max_attempts=max(1, int(getattr(self.s, "retries", 8))))
        self.size: int | None = t.remote.size or t.state.get("size")
        self.etag: str = t.state.get("etag", "")
        self.lm: str = t.state.get("last_modified", "")
        self.sm: SegmentManager | None = None
        self.sequential = False
        self.workers: dict[asyncio.Task, Segment] = {}
        self.excess = 0
        self.refreshes = 0
        self._refreshing: asyncio.Future | None = None
        self.opt: SpeedOptimizer | None = None
        self.fatal: BaseException | None = None
        self.started = time.monotonic()
        self.bytes_start = ctx.stats.bytes_total
        self.max_used = 1
        mode = getattr(self.s, "mode", "auto")
        self.mode = mode
        seg_mb = int(getattr(self.s, "segment_mb", 16)) if mode == "manual" else 4
        self.min_split = max(1, seg_mb) * 1024 * 1024 // 2

    def _adapt_split(self, size: int) -> None:
        """В «авто»/«макс.» мелкий файл режем мельче, чтобы его можно было раздать
        всем соединениям; но не мельче 512 КБ — иначе запросы съедят выигрыш."""
        if self.mode == "manual":
            return
        conns = 32 if self.mode == "max" else 16
        self.min_split = max(512 * 1024, min(self.min_split, size // (conns * 2)))

    # ------------------------------------------------------------------ ссылки
    @property
    def link(self) -> DirectLink:
        assert self.t.remote.link is not None
        return self.t.remote.link

    async def refresh_link(self) -> None:
        if self._refreshing is not None:
            await asyncio.shield(self._refreshing)
            return
        self.refreshes += 1
        if self.refreshes > 6:
            raise AccessDenied("too many link refreshes")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._refreshing = fut
        try:
            self.t.remote.link = await self.t.refresh(self.t.remote)
            self.ctx.stats.log("Получена новая прямая ссылка")
            fut.set_result(None)
        except BaseException as e:
            fut.set_exception(e)
            fut.exception()  # помечаем как обработанное
            raise
        finally:
            self._refreshing = None

    # ------------------------------------------------------------------ сохранение прогресса
    def state(self) -> dict:
        return {
            "segments": self.sm.to_state() if self.sm and not self.sequential else [],
            "size": self.size,
            "etag": self.etag,
            "last_modified": self.lm,
            "downloaded": self.written(),
        }

    def written(self) -> int:
        if self.sm:
            return self.sm.written
        return 0

    async def persist(self) -> None:
        st = self.state()  # снимок до fsync: всё записанное к этому моменту окажется на диске
        loop = asyncio.get_running_loop()
        if self.t.part_path.exists():
            with contextlib.suppress(OSError):
                await loop.run_in_executor(_IO_POOL, _fsync, self.t.part_path)
        self.ctx.save_state(st)

    # ------------------------------------------------------------------ запросы
    def _headers(self, seg: Segment, open_end: bool = False) -> dict[str, str]:
        h = dict(self.link.headers)
        h["Accept-Encoding"] = "identity"
        if not self.sequential:
            end = "" if open_end or seg.end >= UNKNOWN_END - 1 else str(seg.end)
            h["Range"] = f"bytes={seg.fetch}-{end}"
            validator = _strong_etag(self.etag) or self.lm
            if validator and seg.fetch > 0:
                h["If-Range"] = validator
        return h

    async def _open(self, seg: Segment, *, first: bool = False) -> aiohttp.ClientResponse:
        self.ctx.stats.requests += 1
        try:
            resp = await self.ctx.session.get(self.link.url, headers=self._headers(seg, open_end=first),
                                              allow_redirects=True, max_redirects=10)
        except (aiohttp.ClientError, TimeoutError) as e:
            raise map_network_error(e) from e
        try:
            if first and resp.status == 416 and resp.headers.get("Content-Range", "").replace(" ", "").endswith("*/0"):
                self.size = 0  # пустой файл: диапазон 0- недопустим
                return resp
            raise_for_status(resp.status, resp.headers, self.link.url)
            self._check_response(resp, seg, first)
        except BaseException:
            resp.close()
            raise
        return resp

    def _check_response(self, resp: aiohttp.ClientResponse, seg: Segment, first: bool) -> None:
        etag = resp.headers.get("ETag", "")
        lm = resp.headers.get("Last-Modified", "")
        if resp.status == 206:
            cr = parse_content_range(resp.headers.get("Content-Range"))
            if not cr or cr[0] != seg.fetch:
                raise RemoteChanged(f"bad Content-Range {resp.headers.get('Content-Range')!r}")
            total = cr[2]
            if self.size is not None and total is not None and total != self.size:
                raise RemoteChanged(f"size {total} != {self.size}")
            if self.etag and etag and _strong_etag(self.etag) and etag != self.etag:
                raise RemoteChanged("etag changed")
            if self.lm and lm and lm != self.lm and not self.etag:
                raise RemoteChanged("last-modified changed")
            if first:
                self.size = total if total is not None else self.size
                self.etag, self.lm = etag or self.etag, lm or self.lm
            return
        if resp.status == 200:
            if self.sequential or (first and seg.fetch == 0):
                if first:
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit() and not resp.headers.get("Content-Encoding"):
                        new = int(cl)
                        if self.size is not None and new != self.size:
                            self.ctx.stats.log("Размер файла в ответе отличается от метаданных — беру из ответа")
                        self.size = new
                    self.etag, self.lm = etag, lm
                return
            # Ждали часть файла, а пришёл весь: либо файл изменился (If-Range), либо Range не работает.
            if (self.etag and etag and etag != self.etag) or (self.lm and lm and lm != self.lm):
                raise RemoteChanged("remote changed (If-Range)")
            raise RemoteChanged("server ignored Range")
        if resp.status == 416:
            raise RemoteChanged("416 Range Not Satisfiable")
        raise TransientNetworkError(f"unexpected HTTP {resp.status}")

    # ------------------------------------------------------------------ соединение
    async def worker(self, seg: Segment, resp: aiohttp.ClientResponse | None) -> None:
        stats, ctrl = self.ctx.stats, self.ctx.control
        fh = open(self.t.part_path, "r+b", buffering=0)  # noqa: SIM115
        buf = bytearray()
        loop = asyncio.get_running_loop()
        attempt = 0
        transform = None

        async def flush() -> None:
            if buf:
                data = bytes(buf)
                buf.clear()
                await loop.run_in_executor(_IO_POOL, _write_at, fh, seg.pos, data)
                seg.pos += len(data)

        try:
            while seg.fetch <= seg.end:
                try:
                    if resp is None:
                        await ctrl.wait_running()
                        resp = await self._open(seg)
                    factory = self.t.remote.transform_factory
                    transform = factory(seg.fetch) if factory else None
                    stats.connections += 1
                    try:
                        reached_eof = True
                        async for chunk in resp.content.iter_chunked(CHUNK):
                            allowed = seg.end - seg.fetch + 1
                            if allowed <= 0:
                                reached_eof = False
                                break
                            if len(chunk) > allowed:
                                chunk = chunk[:allowed]
                            await self.ctx.limiter.consume(len(chunk))
                            if transform is not None:
                                chunk = transform.update(chunk)
                            buf.extend(chunk)
                            seg.fetch += len(chunk)
                            stats.add(len(chunk))
                            self.ctx.on_progress(len(chunk))
                            if len(buf) >= FLUSH_AT:
                                await flush()
                            if ctrl.stop_requested or self.excess > 0:
                                reached_eof = False
                                break
                        await flush()
                    finally:
                        stats.connections -= 1
                        resp.close()
                        resp = None
                    if self.opt:
                        self.opt.note_request(True)
                    attempt = 0
                    if seg.end >= UNKNOWN_END - 1 and reached_eof:
                        # Размер неизвестен: конец потока — конец файла.
                        seg.end = seg.fetch - 1
                        self.size = seg.fetch
                        break
                    if ctrl.stop_requested:
                        raise _StopWorker()
                    if self.excess > 0 and seg.fetch <= seg.end:
                        self.excess -= 1
                        raise _StopWorker()
                    if seg.fetch <= seg.end and reached_eof:
                        raise TransientNetworkError("connection closed early")
                except (_StopWorker, asyncio.CancelledError):
                    raise
                except Exception as raw:
                    exc = raw if isinstance(raw, DownloadError) else map_network_error(raw)
                    if resp is not None:
                        resp.close()
                        resp = None
                    await flush()
                    if isinstance(exc, RemoteChanged | QuotaExceeded | NotFound | AccessDenied | Cancelled):
                        raise exc from raw
                    if self.opt:
                        self.opt.note_request(False)
                    attempt += 1
                    stats.retries += 1
                    if isinstance(exc, LinkExpired):
                        if attempt > 3:
                            raise AccessDenied("link refresh did not help") from raw
                        await self.refresh_link()
                        continue
                    if isinstance(exc, RateLimited):
                        if self.opt:
                            n = self.opt.throttled(exc.retry_after)
                            stats.log(f"Сервер ограничил частоту (HTTP 429/503) — снижаю до {n} соединений")
                    if not self.retry.allowed(attempt, exc):
                        raise exc from raw
                    if self.sequential and seg.pos > 0:
                        # Без Range продолжить нельзя: начинаем файл заново.
                        stats.redownloaded += seg.pos
                        seg.pos = seg.fetch = 0
                        await loop.run_in_executor(_IO_POOL, fh.truncate, 0)
                    seg.fetch = seg.pos
                    stats.log(f"Повтор {attempt}: {exc.detail or type(exc).__name__}")
                    await self.retry.sleep(attempt, exc)
                    if isinstance(exc, NoInternet):
                        stats.log("Нет связи — жду восстановления интернета")
        except _StopWorker:
            pass
        finally:
            if buf:  # дописываем уже полученное (при отмене задачи в том числе)
                with contextlib.suppress(OSError):
                    _write_at(fh, seg.pos, bytes(buf))
                    seg.pos += len(buf)
                    buf.clear()
            fh.close()
            if resp is not None:
                resp.close()
            if self.sm:
                self.sm.release(seg)

    # ------------------------------------------------------------------ управление
    async def run(self) -> EngineResult:
        t, ctx = self.t, self.ctx
        if t.remote.link is None:
            await self.refresh_link()

        part = t.part_path
        part.parent.mkdir(parents=True, exist_ok=True)
        first_resp: aiohttp.ClientResponse | None = None
        resumable = bool(
            t.state.get("segments") and self.size and part.exists() and part.stat().st_size == self.size
        )
        if resumable and self.size:
            self._adapt_split(self.size)
            self.sm = SegmentManager(self.size, self.min_split, t.state["segments"])
            if self.sm.written == 0 and len(self.sm.segments) == 1:
                resumable = False
            else:
                ctx.stats.log(f"Продолжаю с {self.sm.written} байт из {self.size}")
        if not resumable:
            self.etag = self.lm = ""
            self.size = None  # размер берём из ответа сервера, метаданные провайдера — только подсказка
            probe_seg = Segment(0, UNKNOWN_END, 0)
            first_resp = await self._open_with_retry(probe_seg)
            if first_resp.status == 200:
                self.sequential = True
                ctx.stats.log("Сервер не поддерживает докачку по диапазонам — качаю в один поток")
            if self.size == 0:
                first_resp.close()
                part.write_bytes(b"")
                return EngineResult(0, self.etag, self.lm, [], 1, 0.0)
            with contextlib.suppress(FileNotFoundError):
                part.unlink()
            if self.size:
                ensure_space(part.parent, self.size)
                if getattr(self.s, "preallocate", True) and not self.sequential:
                    preallocate(part, self.size)
                else:
                    part.touch()
            else:
                part.touch()
            end = (self.size - 1) if self.size else UNKNOWN_END
            if self.sequential or not self.size:
                self.sequential = True
                self.sm = SegmentManager(1, self.min_split)  # фиктивный, реальный сегмент ниже
                self.sm.segments = [Segment(0, end, 0)]
            else:
                self._adapt_split(self.size)
                self.sm = SegmentManager(self.size, self.min_split)
            self.sm.segments[0].active = True
            await self.persist()

        assert self.sm is not None
        provider_max = t.remote.max_connections or 32
        if self.mode == "manual":
            start_n = max(1, int(getattr(self.s, "connections", 8)))
            max_n, fixed = start_n, True
        else:
            start_n = ctx.remembered_connections or initial_connections(self.size, self.mode)
            max_n = 32 if self.mode == "max" else 16
            fixed = False
        max_n = min(max_n, provider_max)
        if self.sequential:
            start_n = max_n = 1
        self.opt = SpeedOptimizer(current=min(start_n, max_n), max_conn=max_n, fixed=fixed,
                                  aggressive=self.mode == "max")

        if first_resp is not None:
            seg0 = self.sm.segments[0]
            self.workers[asyncio.create_task(self.worker(seg0, first_resp))] = seg0

        last_save = time.monotonic()
        cpu = 0.0
        try:
            while True:
                if ctx.control.cancelled:
                    raise Cancelled()
                if ctx.control.paused:
                    raise Paused()
                target = min(self.opt.current, ctx.budget.allowance()) if not fixed else self.opt.current
                if not self.sequential:
                    # Лишние соединения закрываются сами после текущего блока.
                    self.excess = max(0, len(self.workers) - target)
                    while len(self.workers) < target:
                        seg = self.sm.acquire()
                        if seg is None:
                            break
                        self.workers[asyncio.create_task(self.worker(seg, None))] = seg
                    self.max_used = max(self.max_used, len(self.workers))
                elif not self.workers and not self.sm.complete:
                    seg = self.sm.segments[0]
                    seg.active = True
                    self.workers[asyncio.create_task(self.worker(seg, None))] = seg
                ctx.stats.segments = len(self.sm.segments)

                if not self.workers:
                    if self.sm.complete:
                        break
                    await asyncio.sleep(0.05)
                    continue

                done, _ = await asyncio.wait(self.workers.keys(), timeout=0.5,
                                             return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    self.workers.pop(task)
                    exc = task.exception()
                    if exc is not None:
                        raise exc
                now = time.monotonic()
                if now - last_save >= SAVE_EVERY:
                    last_save = now
                    await self.persist()
                    try:
                        import psutil

                        cpu = psutil.cpu_percent(interval=None)
                    except Exception:  # noqa: BLE001
                        cpu = 0.0
                self.opt.evaluate(ctx.stats.bytes_total, cpu, active=len(self.workers))
                if self.sm.complete and not self.workers:
                    break
        finally:
            for task in list(self.workers):
                task.cancel()
            if self.workers:
                await asyncio.gather(*self.workers, return_exceptions=True)
            self.workers.clear()
            with contextlib.suppress(Exception):
                await self.persist()

        elapsed = max(1e-6, time.monotonic() - self.started)
        avg = (ctx.stats.bytes_total - self.bytes_start) / elapsed
        size = self.size if self.size is not None else os.path.getsize(part)
        return EngineResult(size, self.etag, self.lm, self.sm.missing_ranges() if not self.sequential else [],
                            self.max_used, avg)

    async def _open_with_retry(self, seg: Segment) -> aiohttp.ClientResponse:
        attempt = 0
        while True:
            await self.ctx.control.wait_running()
            try:
                return await self._open(seg, first=True)
            except DownloadError as exc:
                attempt += 1
                if isinstance(exc, LinkExpired) and attempt <= 3:
                    await self.refresh_link()
                    continue
                if not exc.retryable or not self.retry.allowed(attempt, exc):
                    raise
                self.ctx.stats.retries += 1
                self.ctx.stats.log(f"Повтор первого запроса {attempt}: {exc.detail}")
                await self.retry.sleep(attempt, exc)


class AsyncEngine(DownloadEngine):
    name = "async"

    async def download(self, target: FileTarget, ctx: EngineContext) -> EngineResult:
        return await _FileDownload(target, ctx).run()
