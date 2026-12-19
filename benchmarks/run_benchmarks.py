"""Воспроизводимые замеры движка на локальном сервере.

    .venv\\Scripts\\python benchmarks\\run_benchmarks.py [--quick] [--out BENCHMARKS_RAW.json]

Сравнивает: 1 поток (последовательно), сегментированную загрузку с 2/4/8/16 соединениями,
адаптивный режим, а также сценарии: без Range, обрывы, HTTP 429, истекающие ссылки, 1000 мелких файлов.
Скорость на петлевом интерфейсе (127.0.0.1) ограничена диском и CPU, а не сетью — поэтому основной
показатель «сети» снимается с ограничением на соединение (`rate`), имитирующим сервер, который
отдаёт ~N МБ/с на одно соединение (типично для облаков).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloud_downloader.app.config import Settings  # noqa: E402
from cloud_downloader.core.models import DirectLink, RemoteFile  # noqa: E402
from cloud_downloader.devtools.local_server import LocalServer, Scenario  # noqa: E402
from cloud_downloader.engines.async_engine import AsyncEngine  # noqa: E402
from cloud_downloader.engines.base import EngineContext, FileTarget, TransferControl, TransferStats  # noqa: E402
from cloud_downloader.network.client import make_session  # noqa: E402
from cloud_downloader.network.rate_limiter import ConnectionBudget, RateLimiter  # noqa: E402

MB = 1024 * 1024


def make_file(path: Path, size: int) -> str:
    h = hashlib.sha256()
    chunk = os.urandom(MB)
    with open(path, "wb") as f:
        left = size
        while left > 0:
            n = min(left, MB)
            f.write(chunk[:n])
            h.update(chunk[:n])
            left -= n
    return h.hexdigest()


async def run_one(session, url: str, part: Path, settings: Settings, refresh=None) -> dict:
    stats = TransferStats(log=lambda _m: None)
    ctx = EngineContext(session=session, control=TransferControl(), stats=stats, limiter=RateLimiter(0),
                        budget=ConnectionBudget(64), settings=settings, provider="bench")

    async def _refresh(_r):
        return DirectLink(refresh() if refresh else url)

    target = FileTarget(1, RemoteFile(name=part.name, rel_path=part.name, link=DirectLink(url)), part, _refresh, {})
    proc = psutil.Process()
    proc.cpu_percent(None)
    rss0 = proc.memory_info().rss
    peak_rss = rss0
    t0 = time.perf_counter()
    first_byte: list[float] = []

    def on_progress(n: int) -> None:
        if not first_byte:
            first_byte.append(time.perf_counter() - t0)

    ctx.on_progress = on_progress
    task = asyncio.create_task(AsyncEngine().download(target, ctx))
    speeds = []
    while not task.done():
        await asyncio.sleep(0.25)
        peak_rss = max(peak_rss, proc.memory_info().rss)
        speeds.append(stats.sample())
    res = task.result()
    dt = time.perf_counter() - t0
    return {
        "seconds": round(dt, 3), "avg_MBps": round(res.size / dt / MB, 2),
        "peak_MBps": round(max(speeds or [0]) / MB, 2), "ttfb_s": round(first_byte[0], 3) if first_byte else None,
        "cpu_percent": round(proc.cpu_percent(None), 1), "rss_growth_MB": round((peak_rss - rss0) / MB, 1),
        "requests": stats.requests, "retries": stats.retries, "redownloaded_MB": round(stats.redownloaded / MB, 2),
        "max_connections": res.connections_used, "size_MB": round(res.size / MB, 1),
    }


async def main(quick: bool, out: Path, auto_only: bool = False) -> None:
    work = Path(tempfile.mkdtemp(prefix="cdl-bench-"))
    server = LocalServer()
    await server.start()
    session = make_session(timeout_s=20, limit_per_host=64)
    results: dict = {"env": {
        "cpu": os.cpu_count(), "python": sys.version.split()[0], "platform": sys.platform,
        "note": "localhost; rate = ограничение скорости на одно соединение на стороне сервера",
    }, "runs": []}
    try:
        sizes = [10 * MB, 100 * MB] if quick else [10 * MB, 100 * MB, 1024 * MB]
        for size in sizes:
            name = f"f{size // MB}.bin"
            sha = make_file(work / name, size)
            for rate in (None, 4 * MB):
                sc = Scenario(rate=rate or 0)
                url = server.add_file(name, work / name, sc)
                for conns in (() if auto_only else (1, 2, 4, 8, 16)):
                    if rate and size > 100 * MB and conns < 4:
                        continue  # слишком долго и неинформативно
                    s = Settings(mode="manual", connections=conns, segment_mb=max(1, size // MB // (conns * 4) or 1))
                    part = work / f"out-{name}.part"
                    r = await run_one(session, url, part, s)
                    ok = hashlib.sha256(part.read_bytes()).hexdigest() == sha if size <= 200 * MB else None
                    part.unlink()
                    r.update({"case": f"{size // MB} МБ", "server_rate_MBps": rate and rate / MB,
                              "mode": f"ручной, {conns} соед.", "ok": ok})
                    results["runs"].append(r)
                    print(json.dumps(r, ensure_ascii=False))
                for mode in ("auto", "max"):
                    part = work / f"out-{name}.part"
                    r = await run_one(session, url, part, Settings(mode=mode))
                    ok = hashlib.sha256(part.read_bytes()).hexdigest() == sha
                    part.unlink()
                    r.update({"case": f"{size // MB} МБ", "server_rate_MBps": rate and rate / MB,
                              "mode": "авто" if mode == "auto" else "макс.", "ok": ok})
                    results["runs"].append(r)
                    print(json.dumps(r, ensure_ascii=False))

        # Сценарии отказов (64 МБ, 4 МБ/с на соединение)
        name = "fail.bin"
        sha = make_file(work / name, 64 * MB)
        failures = [] if auto_only else [("без Range", Scenario(no_range=True, rate=16 * MB)),
                          ("обрыв каждые 8 МБ", Scenario(drop_every=8 * MB, rate=4 * MB)),
                          ("HTTP 429 ×3", Scenario(fail_429=3, rate=4 * MB)),
                          ("ссылка истекает каждые 3 запроса", Scenario(expire_after=3, rate=4 * MB))]
        for label, sc in failures:
            server.add_file(name, work / name, sc)
            url = server.new_token(name) if sc.expire_after else server.url(name)
            part = work / "out-fail.part"
            s = Settings(retries=30)
            r = await run_one(session, url, part, s, refresh=(lambda: server.new_token(name)) if sc.expire_after else None)
            r.update({"case": f"64 МБ: {label}", "mode": "авто",
                      "ok": hashlib.sha256(part.read_bytes()).hexdigest() == sha})
            part.unlink()
            results["runs"].append(r)
            print(json.dumps(r, ensure_ascii=False))

        # 1000 мелких файлов (по 64 КБ), 16 параллельно — через один пул соединений
        small = os.urandom(64 * 1024)
        urls = [] if auto_only else [server.add_bytes(f"s{i}.bin", small) for i in range(1000)]
        t0 = time.perf_counter()
        sem = asyncio.Semaphore(16)

        async def one(i: int, u: str) -> None:
            async with sem:
                await run_one(session, u, work / f"s{i}.part", Settings(mode="auto"))

        await asyncio.gather(*(one(i, u) for i, u in enumerate(urls)))
        dt = time.perf_counter() - t0
        if urls:
            r = {"case": "1000 файлов × 64 КБ", "mode": "16 файлов параллельно", "seconds": round(dt, 2),
                 "files_per_s": round(1000 / dt, 1), "avg_MBps": round(1000 * 64 / 1024 / dt, 2)}
            results["runs"].append(r)
            print(json.dumps(r, ensure_ascii=False))
    finally:
        await session.close()
        await server.stop()
        shutil.rmtree(work, ignore_errors=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--auto-only", action="store_true", help="только режимы «авто» и «макс.»")
    ap.add_argument("--out", default=str(Path(__file__).with_name("results.json")))
    a = ap.parse_args()
    asyncio.run(main(a.quick, Path(a.out), a.auto_only))
