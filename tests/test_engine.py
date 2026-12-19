from __future__ import annotations

import asyncio
import hashlib

import pytest

from cloud_downloader.core.errors import Paused, RemoteChanged
from cloud_downloader.devtools.local_server import Scenario, random_bytes
from cloud_downloader.engines.async_engine import AsyncEngine

MB = 1024 * 1024


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


async def test_segmented_download_matches(server, harness, tmp_path):
    data = random_bytes(24 * MB)
    url = server.add_bytes("big.bin", data)
    part = tmp_path / "big.bin.part"
    res = await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert res.size == len(data)
    assert res.missing == []
    assert sha(part.read_bytes()) == sha(data)
    assert server.peak_active >= 2  # действительно параллельно


async def test_no_range_falls_back_to_single_stream(server, harness, tmp_path):
    data = random_bytes(5 * MB, seed=2)
    url = server.add_bytes("nr.bin", data, Scenario(no_range=True))
    part = tmp_path / "nr.bin.part"
    await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert part.read_bytes() == data
    assert any("один поток" in m for m in harness.logs)


async def test_recovers_from_dropped_connections(server, harness, tmp_path):
    data = random_bytes(12 * MB, seed=3)
    url = server.add_bytes("drop.bin", data, Scenario(drop_every=3 * MB))
    part = tmp_path / "drop.bin.part"
    harness.ctx.settings.retries = 20
    await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert sha(part.read_bytes()) == sha(data)
    assert harness.stats.retries > 0


async def test_handles_429(server, harness, tmp_path):
    data = random_bytes(3 * MB, seed=4)
    url = server.add_bytes("rl.bin", data, Scenario(fail_429=2))
    part = tmp_path / "rl.bin.part"
    await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert part.read_bytes() == data


async def test_refreshes_expired_link(server, harness, tmp_path):
    data = random_bytes(16 * MB, seed=5)
    server.add_bytes("exp.bin", data, Scenario(expire_after=2))
    part = tmp_path / "exp.bin.part"
    first = server.new_token("exp.bin")
    t = harness.target(first, part, refresh=lambda: server.new_token("exp.bin"))
    harness.ctx.settings.mode = "manual"
    harness.ctx.settings.connections = 4
    harness.ctx.settings.segment_mb = 2
    await AsyncEngine().download(t, harness.ctx)
    assert sha(part.read_bytes()) == sha(data)
    assert any("новая прямая ссылка" in m for m in harness.logs)


async def test_pause_and_resume_without_redownload(server, harness, tmp_path):
    data = random_bytes(20 * MB, seed=6)
    url = server.add_bytes("pr.bin", data, Scenario(rate=MB // 2))
    part = tmp_path / "pr.bin.part"
    t = harness.target(url, part)
    task = asyncio.create_task(AsyncEngine().download(t, harness.ctx))
    await asyncio.sleep(1.5)
    harness.control.pause()
    with pytest.raises(Paused):
        await task
    state = harness.saved[-1]
    assert 0 < state["downloaded"] < len(data)
    sent_before = server.bytes_sent

    # «Перезапуск приложения»: новый движок, состояние из базы.
    server.scenarios["pr.bin"].rate = 0
    harness.control.resume()
    t2 = harness.target(url, part, state=state)
    await AsyncEngine().download(t2, harness.ctx)
    assert sha(part.read_bytes()) == sha(data)
    resent = server.bytes_sent - sent_before
    assert resent <= len(data) - state["downloaded"] + 2 * MB


async def test_resume_detects_changed_remote(server, harness, tmp_path):
    data = random_bytes(8 * MB, seed=7)
    url = server.add_bytes("ch.bin", data, Scenario(rate=2 * MB))
    part = tmp_path / "ch.bin.part"
    task = asyncio.create_task(AsyncEngine().download(harness.target(url, part), harness.ctx))
    await asyncio.sleep(1.2)
    harness.control.pause()
    with pytest.raises(Paused):
        await task
    state = harness.saved[-1]
    server.replace("ch.bin", random_bytes(8 * MB, seed=8))  # новая версия файла
    harness.control.resume()
    with pytest.raises(RemoteChanged):
        await AsyncEngine().download(harness.target(url, part, state=state), harness.ctx)


async def test_unknown_length(server, harness, tmp_path):
    data = random_bytes(MB + 123, seed=9)
    url = server.add_bytes("nl.bin", data, Scenario(no_range=True, send_length=False))
    part = tmp_path / "nl.bin.part"
    res = await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert part.read_bytes() == data
    assert res.size == len(data)


async def test_empty_file(server, harness, tmp_path):
    url = server.add_bytes("empty.bin", b"")
    part = tmp_path / "empty.bin.part"
    res = await AsyncEngine().download(harness.target(url, part), harness.ctx)
    assert res.size == 0 and part.read_bytes() == b""

