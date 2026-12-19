"""Менеджер загрузок: очередь задач, выбор стратегии, пофайловое скачивание, архивы, восстановление.

Работает в отдельном потоке с собственным циклом asyncio; интерфейс обращается к нему через
`AsyncRunner` (thread-safe) и читает `snapshots()`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..app.config import MODE_MAX, Settings
from ..app.constants import PART_SUFFIX
from ..engines.base import EngineContext, FileTarget, TransferControl, TransferStats
from ..engines.engine_selector import EngineSelector
from ..network.client import make_session
from ..network.rate_limiter import ConnectionBudget, RateLimiter
from ..providers.base import Provider
from ..providers.registry import find_provider, load_all
from ..services.archive_manager import extract_zip
from ..services.credentials import mask_text, mask_url, protect, unprotect
from ..storage.database import Database, FileRepo, JobRepo, StatsRepo
from ..storage.file_manager import atomic_finalize, check_writable, safe_join, sanitize_name, unique_path
from .errors import (
    Cancelled,
    DownloadError,
    IntegrityError,
    ListingFailed,
    Paused,
    ProviderFormatChanged,
    RemoteChanged,
    user_text,
)
from .integrity_checker import verify_file
from .models import JobStatus, LinkKind, ProgressSnapshot, RemoteFile, ResolvedLink

log = logging.getLogger("cloud_downloader")

ARCHIVE_SMALL_FILES = 300  # от скольки файлов папку выгоднее брать архивом
ARCHIVE_AVG_SIZE = 512 * 1024


@dataclass
class JobRuntime:
    id: str
    url: str
    save_dir: Path
    control: TransferControl = field(default_factory=TransferControl)
    stats: TransferStats = field(default_factory=TransferStats)
    status: JobStatus = JobStatus.QUEUED
    title: str = ""
    provider: str = ""
    provider_title: str = ""
    kind: str = "file"
    total: int | None = None
    downloaded_base: int = 0  # байты, записанные до текущего запуска (из базы)
    session_bytes: int = 0
    files_total: int | None = None
    files_done: int = 0
    current_file: str = ""
    message: str = ""
    engine: str = "async"
    task: asyncio.Task | None = None
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    output: Path | None = None
    logs: list[str] = field(default_factory=list)
    speed: float = 0.0
    attempts: int = 0
    verified: str = ""

    def log(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + mask_text(msg)
        self.logs.append(line)
        del self.logs[:-500]
        log.info("[%s] %s", self.id[:8], mask_text(msg))


class DownloadManager:
    def __init__(self, settings: Settings, db: Database,
                 on_event: Callable[[str, str, dict], None] | None = None) -> None:
        self.settings = settings
        self.db = db
        self.jobs_repo = JobRepo(db)
        self.files_repo = FileRepo(db)
        self.stats_repo = StatsRepo(db)
        self.on_event = on_event or (lambda *_: None)
        self.jobs: dict[str, JobRuntime] = {}
        self.session = None
        self.limiter = RateLimiter(settings.speed_limit_kbps * 1024)
        self.budget = ConnectionBudget(64 if settings.mode == MODE_MAX else 32)
        self.engines = EngineSelector()
        self._analysis: dict[str, tuple[float, ResolvedLink]] = {}
        self._job_slots: asyncio.Semaphore | None = None
        self._providers: dict[str, Provider] = {}

    # ------------------------------------------------------------------ жизненный цикл
    async def start(self) -> None:
        load_all()
        self.session = make_session(timeout_s=self.settings.timeout_s, proxy=self.settings.proxy,
                                    limit=256, limit_per_host=64 if self.settings.mode == MODE_MAX else 32)
        self._job_slots = asyncio.Semaphore(3)
        for row in self.jobs_repo.unfinished():
            try:
                url = unprotect(row["source_enc"])
            except Exception:  # noqa: BLE001, S112 — ссылку зашифровал другой пользователь Windows
                continue
            rt = JobRuntime(id=row["id"], url=url, save_dir=Path(row["save_dir"]))
            rt.title, rt.provider, rt.total = row["title"], row["provider"], row["total_size"]
            rt.downloaded_base = row["downloaded"]
            rt.files_total, rt.files_done = row["files_total"], row["files_done"]
            self.jobs[rt.id] = rt
            if row["status"] == JobStatus.PAUSED:
                rt.status = JobStatus.PAUSED
                rt.control.pause()
                rt.log("Задача восстановлена на паузе")
            else:
                rt.log("Продолжаю задачу после перезапуска приложения")
            self._spawn(rt)

    async def close(self) -> None:
        for rt in self.jobs.values():
            if rt.task and not rt.task.done():
                rt.control.pause()
        tasks = [rt.task for rt in self.jobs.values() if rt.task and not rt.task.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=5)
        await self.engines.close()
        if self.session:
            await self.session.close()

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings
        self.limiter.set_rate(settings.speed_limit_kbps * 1024)
        self.budget.total = 64 if settings.mode == MODE_MAX else 32

    # ------------------------------------------------------------------ анализ ссылки
    def provider_for(self, url: str) -> Provider:
        cls = find_provider(url)
        if cls.id not in self._providers:
            self._providers[cls.id] = cls(self.session)
        return self._providers[cls.id]

    async def analyze(self, url: str) -> ResolvedLink:
        cached = self._analysis.get(url)
        if cached and time.monotonic() - cached[0] < 300:
            return cached[1]
        prov = self.provider_for(url)
        res = await prov.get_metadata(url)
        self._analysis[url] = (time.monotonic(), res)
        return res

    # ------------------------------------------------------------------ команды
    def add(self, url: str, save_dir: Path) -> str:
        job_id = uuid.uuid4().hex
        self.jobs_repo.create(job_id, protect(url), mask_url(url), str(save_dir))
        rt = JobRuntime(id=job_id, url=url, save_dir=save_dir)
        with contextlib.suppress(DownloadError):
            rt.provider_title = self.provider_for(url).title
        rt.title = mask_url(url)
        self.jobs[job_id] = rt
        self._spawn(rt)
        return job_id

    def pause(self, job_id: str) -> None:
        rt = self.jobs.get(job_id)
        if rt and rt.status not in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED):
            rt.control.pause()
            rt.status = JobStatus.PAUSED
            self.jobs_repo.update(job_id, status=JobStatus.PAUSED)
            rt.log("Пауза")

    def resume(self, job_id: str) -> None:
        rt = self.jobs.get(job_id)
        if not rt:
            return
        rt.control.resume()
        if rt.task is None or rt.task.done():
            rt.status = JobStatus.QUEUED
            self._spawn(rt)
        else:
            rt.status = JobStatus.DOWNLOADING
        self.jobs_repo.update(job_id, status=rt.status)
        rt.log("Продолжение")

    def cancel(self, job_id: str) -> None:
        rt = self.jobs.get(job_id)
        if not rt:
            return
        rt.control.cancel()
        if rt.task is None or rt.task.done():
            self._cleanup_parts(job_id)
            rt.status = JobStatus.CANCELLED
            self.jobs_repo.update(job_id, status=JobStatus.CANCELLED)

    def retry(self, job_id: str) -> None:
        rt = self.jobs.get(job_id)
        if rt and (rt.task is None or rt.task.done()):
            rt.control = TransferControl()
            rt.attempts = 0
            rt.message = ""
            self._spawn(rt)

    def remove(self, job_id: str) -> None:
        rt = self.jobs.pop(job_id, None)
        if rt and rt.task and not rt.task.done():
            rt.control.cancel()

    # ------------------------------------------------------------------ снимки для интерфейса
    def snapshots(self) -> list[ProgressSnapshot]:
        out = []
        for rt in list(self.jobs.values()):
            speed = rt.stats.sample() if rt.status == JobStatus.DOWNLOADING else 0.0
            rt.speed = speed
            downloaded = rt.downloaded_base + rt.session_bytes
            elapsed = max(1e-6, (rt.finished or time.monotonic()) - rt.started)
            avg = rt.session_bytes / elapsed
            eta = None
            if rt.total and speed > 1:
                eta = max(0.0, (rt.total - downloaded) / speed)
            out.append(ProgressSnapshot(
                job_id=rt.id, title=rt.title, status=rt.status, downloaded=downloaded, total=rt.total,
                speed=speed, avg_speed=avg, peak_speed=rt.stats.peak_speed, eta=eta, files_done=rt.files_done,
                files_total=rt.files_total, connections=rt.stats.connections, segments=rt.stats.segments,
                engine=rt.engine, provider=rt.provider_title or rt.provider, retries=rt.stats.retries,
                current_file=rt.current_file, message=rt.message,
            ))
        return out

    def job_logs(self, job_id: str) -> list[str]:
        rt = self.jobs.get(job_id)
        return list(rt.logs) if rt else []

    # ------------------------------------------------------------------ выполнение
    def _spawn(self, rt: JobRuntime) -> None:
        rt.stats.log = rt.log
        rt.task = asyncio.get_running_loop().create_task(self._run_job(rt))

    async def _run_job(self, rt: JobRuntime) -> None:
        assert self._job_slots is not None
        while True:
            await rt.control._running.wait()  # на паузе слот очереди не занимаем
            if rt.control.cancelled:
                self._finish_cancel(rt)
                return
            async with self._job_slots:
                outcome, delay = await self._attempt(rt)
            if outcome == "paused":
                continue
            if outcome == "retry":
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wait_cancel(rt), timeout=delay)
                continue
            return

    def _finish_cancel(self, rt: JobRuntime) -> None:
        self._cleanup_parts(rt.id)
        rt.status = JobStatus.CANCELLED
        rt.finished = time.monotonic()
        self.jobs_repo.update(rt.id, status=JobStatus.CANCELLED)
        rt.log("Отменено")

    async def _attempt(self, rt: JobRuntime) -> tuple[str, float]:
        try:
            await self._execute(rt)
        except Paused:
            rt.status = JobStatus.PAUSED
            self.jobs_repo.update(rt.id, status=JobStatus.PAUSED,
                                  downloaded=rt.downloaded_base + rt.session_bytes)
            return "paused", 0.0
        except Cancelled:
            self._finish_cancel(rt)
            return "cancelled", 0.0
        except Exception as e:  # noqa: BLE001 — пользователю показываем понятный текст
            rt.attempts += 1
            msg = user_text(e)
            rt.log(f"Ошибка: {type(e).__name__}: {getattr(e, 'detail', '') or e}")
            if isinstance(e, DownloadError) and e.retryable and rt.attempts < 5 and not rt.control.cancelled:
                delay = float(min(300, 15 * 2 ** (rt.attempts - 1)))
                rt.message = f"{msg} Повтор через {int(delay)} с."
                rt.status = JobStatus.QUEUED
                self.jobs_repo.update(rt.id, attempts=rt.attempts, last_error=msg)
                return "retry", delay
            rt.status = JobStatus.FAILED
            rt.message = msg
            rt.finished = time.monotonic()
            self.jobs_repo.update(rt.id, status=JobStatus.FAILED, attempts=rt.attempts, last_error=msg)
            self.on_event("failed", rt.id, {"title": rt.title, "message": msg})
            return "failed", 0.0
        rt.status = JobStatus.DONE
        rt.finished = time.monotonic()
        rt.message = ""
        elapsed = rt.finished - rt.started
        self.jobs_repo.update(rt.id, status=JobStatus.DONE, finished_at=time.time(),
                              downloaded=rt.downloaded_base + rt.session_bytes,
                              avg_speed=rt.session_bytes / max(1e-6, elapsed), last_error="")
        rt.log("Готово")
        self.on_event("done", rt.id, {"title": rt.title, "path": str(rt.output or rt.save_dir)})
        return "done", 0.0

    async def _wait_cancel(self, rt: JobRuntime) -> None:
        while not rt.control.cancelled:
            await asyncio.sleep(0.5)

    async def _execute(self, rt: JobRuntime) -> None:
        rt.status = JobStatus.RESOLVING
        rt.files_done = 0
        rt.message = "Получаю сведения о ссылке…"
        self.jobs_repo.update(rt.id, status=JobStatus.RESOLVING)
        prov = self.provider_for(rt.url)
        rt.provider, rt.provider_title = prov.id, prov.title
        cached = self._analysis.pop(rt.url, None)
        if cached and time.monotonic() - cached[0] < 120 and (cached[1].files or cached[1].kind == LinkKind.FOLDER):
            res = cached[1]
            if res.kind == LinkKind.FOLDER and not res.files and not res.archive_only:
                res.file_stream = lambda: prov.list_files(rt.url)
        else:
            res = await prov.resolve(rt.url)
        rt.title = res.title
        rt.kind = res.kind
        rt.total = res.total_size if res.total_size else rt.total
        rt.files_total = res.file_count if res.file_count is not None else (len(res.files) or rt.files_total)
        self.jobs_repo.update(rt.id, provider=prov.id, title=res.title, kind=res.kind, total_size=rt.total,
                              files_total=rt.files_total)
        check_writable(rt.save_dir)
        rt.status = JobStatus.DOWNLOADING
        rt.message = ""
        self.jobs_repo.update(rt.id, status=JobStatus.DOWNLOADING)
        for w in res.warnings:
            rt.log(w)

        if res.kind == LinkKind.FILE:
            f = res.files[0]
            rt.files_total = 1
            await self._download_file(rt, prov, f, rt.save_dir, single=True)
            return

        root = rt.save_dir / sanitize_name(res.title, "folder")
        rt.output = root
        strategy = self._choose_strategy(res)
        self.jobs_repo.update(rt.id, strategy=strategy)
        rt.log(f"Стратегия: {'архив целиком' if strategy == 'archive' else 'по файлам'}")
        if strategy == "archive":
            await self._download_archive(rt, prov, res, root)
            return
        try:
            await self._download_folder(rt, prov, res, root)
        except (ListingFailed, ProviderFormatChanged) as e:
            if res.archive is None:
                raise
            rt.log(f"Список файлов получить не удалось ({e.detail}) — переключаюсь на архив")
            await self._download_archive(rt, prov, res, root)

    def _choose_strategy(self, res: ResolvedLink) -> str:
        if res.archive_only:
            return "archive"
        if res.archive is None:
            return "files"
        n = res.file_count
        if n and res.total_size is not None and n >= ARCHIVE_SMALL_FILES and res.total_size / n < ARCHIVE_AVG_SIZE:
            return "archive"
        return "files"

    async def _download_folder(self, rt: JobRuntime, prov: Provider, res: ResolvedLink, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        parallel = self._parallel_files(res)
        sem = asyncio.Semaphore(parallel)
        tasks: list[asyncio.Task] = []
        errors: list[BaseException] = []
        seen = 0

        async def one(f: RemoteFile) -> None:
            async with sem:
                if rt.control.stop_requested:
                    rt.control.check()
                    raise Paused()
                try:
                    await self._download_file(rt, prov, f, root, single=False)
                except (Paused, Cancelled):
                    raise
                except Exception as e:  # noqa: BLE001 — ошибка одного файла не валит остальные
                    errors.append(e)
                    rt.log(f"Файл «{f.rel_path}» не скачан: {user_text(e)}")

        source = res.files if res.files else None
        if source is not None:
            for f in source:
                tasks.append(asyncio.create_task(one(f)))
            seen = len(source)
        else:
            assert res.file_stream is not None
            # Скачивание начинается, не дожидаясь полного обхода большой папки.
            async for f in res.file_stream():
                seen += 1
                if rt.files_total is None or seen > (rt.files_total or 0):
                    rt.files_total = seen
                tasks.append(asyncio.create_task(one(f)))
                rt.control.check()
        rt.files_total = seen
        self.jobs_repo.update(rt.id, files_total=seen)
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, Paused | Cancelled):
                raise r
        if errors:
            first = errors[0]
            if len(errors) == seen:
                raise first
            raise DownloadError(f"{len(errors)} files failed",
                                user_message=f"Не скачано файлов: {len(errors)} из {seen}. "
                                f"Первая причина: {user_text(first)} Нажмите «Повторить» — скачанные пропустятся.")

    def _parallel_files(self, res: ResolvedLink) -> int:
        s = self.settings
        if s.mode == "manual":
            return max(1, s.max_parallel_files)
        avg = (res.total_size / res.file_count) if res.total_size and res.file_count else None
        small = avg is not None and avg < 8 * 1024 * 1024
        if s.mode == MODE_MAX:
            return 16 if small else 6
        return 8 if small else 3

    async def _download_archive(self, rt: JobRuntime, prov: Provider, res: ResolvedLink, root: Path) -> None:
        assert res.archive is not None
        arch = res.archive.file
        rt.files_total = None
        zip_target_dir = rt.save_dir
        final_zip = await self._download_file(rt, prov, arch, zip_target_dir, single=True, count=False)
        if final_zip is None:
            return
        if not self.settings.auto_extract and not res.archive_only:
            rt.output = final_zip
            return
        rt.status = JobStatus.EXTRACTING
        rt.message = "Распаковываю архив…"
        dest = unique_path(root) if root.exists() else root
        loop = asyncio.get_running_loop()
        files = await loop.run_in_executor(None, extract_zip, final_zip, dest)
        rt.files_total = rt.files_done = len(files)
        rt.output = dest
        rt.log(f"Распаковано файлов: {len(files)} — проверка CRC пройдена")
        final_zip.unlink()  # временный архив удаляем только после успешной распаковки и проверки
        rt.message = ""

    async def _download_file(self, rt: JobRuntime, prov: Provider, f: RemoteFile, base: Path, *,
                             single: bool, count: bool = True) -> Path | None:
        rel = f.rel_path if not single else f.name
        file_id = self.files_repo.upsert(rt.id, rel, f.name, f.size, f.remote_id, f.version,
                                         {k: v for k, v in f.checksums.items()}, {})
        row = self.files_repo.get(file_id)
        assert row is not None
        if row["status"] == "done" and row["final_path"] and Path(row["final_path"]).exists():
            if count:
                rt.files_done += 1
            return Path(row["final_path"])

        final = Path(row["final_path"]) if row["final_path"] else safe_join(base, rel)
        if not row["final_path"]:
            if final.exists():
                policy = self.settings.on_conflict
                if f.size is not None and final.stat().st_size == f.size and policy != "overwrite":
                    rt.log(f"Пропускаю уже скачанный файл: {rel}")
                    self.files_repo.update(file_id, status="skipped", final_path=str(final))
                    if count:
                        rt.files_done += 1
                    return final
                if policy == "skip":
                    self.files_repo.update(file_id, status="skipped", final_path=str(final))
                    if count:
                        rt.files_done += 1
                    return final
                if policy == "rename":
                    final = unique_path(final)
            self.files_repo.update(file_id, final_path=str(final))
        if single:
            rt.output = final
        part = final.with_name(final.name + PART_SUFFIX)
        state = {}
        if row["segments"] and row["segments"] != "[]":
            import json

            state = {"segments": json.loads(row["segments"]), "size": row["size"], "etag": row["etag"],
                     "last_modified": row["last_modified"], "downloaded": row["downloaded"]}
            if row["version"] and f.version and row["version"] != f.version:
                rt.log(f"Версия файла в облаке изменилась — качаю заново: {rel}")
                state = {}

        async def refresh(remote: RemoteFile):
            return await prov.refresh_download_url(remote)

        def save_state(st: dict) -> None:
            self.files_repo.update(file_id, segments=st["segments"], size=st["size"], etag=st["etag"],
                                   last_modified=st["last_modified"], downloaded=st["downloaded"],
                                   status="downloading")
            self.jobs_repo.update(rt.id, downloaded=rt.downloaded_base + rt.session_bytes)

        def on_progress(n: int) -> None:
            rt.session_bytes += n

        rt.current_file = rel
        remembered = self.stats_repo.get(prov.id)
        for attempt in range(3):
            target = FileTarget(file_id=file_id, remote=f, part_path=part, refresh=refresh, state=state)
            engine = self.engines.choose(target, self.settings.engine)
            rt.engine = engine.name
            ctx = EngineContext(session=self.session, control=rt.control, stats=rt.stats, limiter=self.limiter,
                                budget=self.budget, settings=self.settings, provider=prov.id,
                                remembered_connections=remembered[0] if remembered else None,
                                save_state=save_state, on_progress=on_progress)
            self.budget.register(file_id)
            try:
                if f.link is None:
                    f.link = await prov.get_download_url(f)
                result = await engine.download(target, ctx)
            except RemoteChanged as e:
                rt.log(f"Файл изменился в облаке ({e.detail}) — начинаю заново: {rel}")
                rt.stats.redownloaded += int(state.get("downloaded") or 0)
                state = {}
                self.files_repo.update(file_id, segments="[]", downloaded=0, etag="", last_modified="")
                f.link = None
                continue
            finally:
                self.budget.release(file_id)

            rt.status = JobStatus.VERIFYING if single else rt.status
            self.files_repo.update(file_id, status="verifying")
            loop = asyncio.get_running_loop()
            expected = result.size if f.size is None else f.size
            if f.size is not None and result.size != f.size:
                rt.log(f"Размер по метаданным {f.size}, по серверу {result.size} — сверяю по серверу")
                expected = result.size
            try:
                level = await loop.run_in_executor(
                    None, lambda exp=expected, miss=result.missing: verify_file(
                        part, exp, f.checksums, check_content=self.settings.verify_checksums,
                        missing_ranges=miss, custom=f.content_verifier))
            except IntegrityError as e:
                rt.log(f"Проверка не пройдена ({e.detail}) — скачиваю файл заново: {rel}")
                with contextlib.suppress(OSError):
                    part.unlink()
                state = {}
                self.files_repo.update(file_id, segments="[]", downloaded=0)
                f.link = None
                if attempt == 2:
                    e.retryable = False  # три раза подряд не сошлось — повторять задачу бессмысленно
                    raise
                continue
            atomic_finalize(part, final)
            if f.mtime:
                with contextlib.suppress(OSError):
                    os.utime(final, (f.mtime, f.mtime))
            self.files_repo.update(file_id, status="done", verified=level, downloaded=result.size)
            if result.avg_speed > 0 and result.size > 32 * 1024 * 1024 and self.settings.mode != "manual":
                self.stats_repo.record(prov.id, result.connections_used, result.avg_speed)
            rt.verified = level
            rt.log(("Проверено по контрольной сумме: " if level == "content" else "Проверена полнота: ") + rel)
            if count:
                rt.files_done += 1
            if single:
                rt.status = JobStatus.DOWNLOADING
            return final
        raise RemoteChanged("file keeps changing")

    def _cleanup_parts(self, job_id: str) -> None:
        for row in self.files_repo.by_job(job_id):
            if row["status"] not in ("done", "skipped") and row["final_path"]:
                with contextlib.suppress(OSError):
                    Path(row["final_path"] + PART_SUFFIX).unlink()
