"""Живая проверка адаптеров на реальных публичных ссылках (запускается вручную, с интернетом).

    .venv\\Scripts\\python scripts\\live_check.py links.txt [--download ПАПКА] [--limit-mb 50]

links.txt — по одной публичной ссылке на строку (свои тестовые файлы в каждом облаке).
Для каждой ссылки: распознаёт сервис, получает метаданные, список файлов и прямую ссылку,
проверяет Range-запросом; с --download скачивает первый файл (до --limit-mb) и проверяет целостность.
Ссылки никуда, кроме самих облачных сервисов, не отправляются; в выводе они маскируются.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloud_downloader.app.config import Settings  # noqa: E402
from cloud_downloader.core.integrity_checker import verify_file  # noqa: E402
from cloud_downloader.core.models import LinkKind  # noqa: E402
from cloud_downloader.engines.async_engine import AsyncEngine  # noqa: E402
from cloud_downloader.engines.base import EngineContext, FileTarget, TransferControl, TransferStats  # noqa: E402
from cloud_downloader.network.client import make_session  # noqa: E402
from cloud_downloader.network.range_detector import probe  # noqa: E402
from cloud_downloader.network.rate_limiter import ConnectionBudget, RateLimiter  # noqa: E402
from cloud_downloader.providers.registry import find_provider, load_all  # noqa: E402
from cloud_downloader.services.credentials import mask_url  # noqa: E402


async def check(url: str, session, download: Path | None, limit: int) -> dict:
    cls = find_provider(url)
    prov = cls(session)
    row = {"link": mask_url(url), "provider": cls.id}
    try:
        meta = await prov.get_metadata(url)
        row.update(kind=meta.kind, title=meta.title, size=meta.total_size, files=meta.file_count)
        files = meta.files or ([f async for f in prov.list_files(url)] if meta.kind == LinkKind.FOLDER and not meta.archive_only else [])
        row["listed"] = len(files)
        # Для проверки берём самый маленький файл с известным размером — так она проходит быстрее.
        sized = [f for f in files if f.size]
        target = (min(sized, key=lambda f: f.size) if sized else files[0]) if files else (
            meta.archive.file if meta.archive else None)
        if target is None:
            row["result"] = "нет файлов"
            return row
        link = target.link or await prov.get_download_url(target)
        target.link = link
        info = await probe(session, link.url, link.headers)
        row.update(range_ok=info.range_ok, probe_size=info.size)
        if download and (target.size or info.size or 0) <= limit * 1024 * 1024:
            part = download / (target.name + ".part")
            stats = TransferStats(log=lambda m: None)
            ctx = EngineContext(session=session, control=TransferControl(), stats=stats, limiter=RateLimiter(0),
                                budget=ConnectionBudget(32), settings=Settings(), provider=cls.id)

            async def refresh(r):
                return await prov.refresh_download_url(r)

            res = await AsyncEngine().download(FileTarget(1, target, part, refresh, {}), ctx)
            level = verify_file(part, res.size, target.checksums, missing_ranges=res.missing,
                                custom=target.content_verifier)
            row.update(downloaded=res.size, verified=level, avg_MBps=round(res.avg_speed / 1024 / 1024, 2),
                       connections=res.connections_used, requests=stats.requests, retries=stats.retries)
            part.unlink(missing_ok=True)  # проверка — не хранилище: место на диске не занимаем
        row["result"] = "OK"
    except Exception as e:  # noqa: BLE001
        row["result"] = f"{type(e).__name__}: {getattr(e, 'user_message', '')} {getattr(e, 'detail', e)}"
    return row


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("links")
    ap.add_argument("--download")
    ap.add_argument("--limit-mb", type=int, default=50)
    a = ap.parse_args()
    load_all()
    urls = [u.strip() for u in Path(a.links).read_text(encoding="utf-8").splitlines() if u.strip() and not u.startswith("#")]
    dl = Path(a.download) if a.download else None
    if dl:
        dl.mkdir(parents=True, exist_ok=True)
    session = make_session()
    try:
        for u in urls:
            print(await check(u, session, dl, a.limit_mb))
    finally:
        await session.close()


if __name__ == "__main__":
    tempfile.tempdir = None
    asyncio.run(main())
