"""Альтернативный движок: aria2c через JSON-RPC (только localhost, случайный секрет).

Используется по выбору пользователя (Настройки → Сетевой движок → aria2), если рядом с программой
лежит `aria2c.exe` (папка `vendor/aria2/` или PATH). Не подходит для зашифрованных источников (MEGA) и
не умеет обновлять истёкшие ссылки через провайдера — в таких случаях выбирается собственный движок.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import aiohttp

from ..core.errors import Cancelled, DownloadError, LinkExpired, Paused, TransientNetworkError
from .base import DownloadEngine, EngineContext, EngineResult, FileTarget


def find_aria2() -> Path | None:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    for cand in (base / "vendor" / "aria2" / "aria2c.exe", Path(sys.executable).parent / "aria2c.exe"):
        if cand.is_file():
            return cand
    found = shutil.which("aria2c")
    return Path(found) if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Aria2Process:
    def __init__(self, exe: Path) -> None:
        self.exe = exe
        self.secret = secrets.token_hex(24)
        self.port = _free_port()
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        args = [
            str(self.exe), "--enable-rpc=true", "--rpc-listen-all=false", f"--rpc-listen-port={self.port}",
            f"--rpc-secret={self.secret}", "--rpc-allow-origin-all=false", "--check-certificate=true",
            "--continue=true", "--auto-file-renaming=false", "--allow-overwrite=true", "--file-allocation=falloc",
            "--disable-ipv6=false", "--console-log-level=warn", "--summary-interval=0", "--quiet=true",
            "--max-tries=5", "--retry-wait=2", "--connect-timeout=20", "--timeout=30", "--stop-with-process",
            str(os.getpid()),
        ]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,  # noqa: S603
                                     stderr=subprocess.DEVNULL, creationflags=flags, shell=False)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(5)
            if self.proc.poll() is None:
                self.proc.kill()


class Aria2Engine(DownloadEngine):
    name = "aria2"

    def __init__(self) -> None:
        exe = find_aria2()
        self.available = exe is not None
        self._proc = Aria2Process(exe) if exe else None
        self._started = False

    def supports(self, target: FileTarget) -> bool:
        return self.available and target.remote.transform_factory is None

    async def _rpc(self, session: aiohttp.ClientSession, method: str, *params):
        assert self._proc is not None
        body = {"jsonrpc": "2.0", "id": secrets.token_hex(4), "method": method,
                "params": [f"token:{self._proc.secret}", *params]}
        async with session.post(f"http://127.0.0.1:{self._proc.port}/jsonrpc", json=body) as r:
            d = await r.json(content_type=None)
        if "error" in d:
            raise TransientNetworkError(f"aria2: {d['error'].get('message')}")
        return d["result"]

    async def _ensure(self, session: aiohttp.ClientSession) -> None:
        if self._started:
            return
        assert self._proc is not None
        self._proc.start()
        for _ in range(50):
            try:
                await self._rpc(session, "aria2.getVersion")
                self._started = True
                return
            except (aiohttp.ClientError, TransientNetworkError):
                await asyncio.sleep(0.1)
        raise TransientNetworkError("aria2 did not start")

    async def download(self, target: FileTarget, ctx: EngineContext) -> EngineResult:
        if not self._proc:
            raise DownloadError("aria2c not found")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as rpc:
            await self._ensure(rpc)
            if target.remote.link is None:
                target.remote.link = await target.refresh(target.remote)
            link = target.remote.link
            n = int(getattr(ctx.settings, "connections", 8)) if getattr(ctx.settings, "mode", "") == "manual" else 16
            opts = {
                "dir": str(target.part_path.parent), "out": target.part_path.name,
                "split": str(n), "max-connection-per-server": str(min(16, n)), "min-split-size": "4M",
                "header": [f"{k}: {v}" for k, v in link.headers.items()],
            }
            limit = getattr(ctx.limiter, "rate", 0)
            if limit:
                opts["max-download-limit"] = str(limit)
            gid = await self._rpc(rpc, "aria2.addUri", [link.url], opts)
            started = time.monotonic()
            last = 0
            refreshed = 0
            try:
                while True:
                    if ctx.control.cancelled:
                        raise Cancelled()
                    if ctx.control.paused:
                        raise Paused()
                    st = await self._rpc(rpc, "aria2.tellStatus", gid,
                                         ["status", "totalLength", "completedLength", "connections", "errorCode"])
                    done = int(st["completedLength"])
                    ctx.stats.add(done - last)
                    ctx.on_progress(done - last)
                    last = done
                    ctx.stats.connections = int(st.get("connections", 0))
                    if st["status"] == "complete":
                        total = int(st["totalLength"])
                        return EngineResult(total, "", "", [], n, total / max(1e-6, time.monotonic() - started))
                    if st["status"] == "error":
                        code = st.get("errorCode", "")
                        if code in ("22", "24") and refreshed < 3:  # HTTP 4xx/авторизация — ссылка истекла
                            refreshed += 1
                            await self._rpc(rpc, "aria2.removeDownloadResult", gid)
                            target.remote.link = await target.refresh(target.remote)
                            gid = await self._rpc(rpc, "aria2.addUri", [target.remote.link.url], opts)
                            continue
                        raise LinkExpired(f"aria2 error {code}") if code in ("22", "24") else TransientNetworkError(
                            f"aria2 error {code}")
                    await asyncio.sleep(0.5)
            finally:
                with contextlib.suppress(Exception):
                    await self._rpc(rpc, "aria2.remove", gid)

    async def close(self) -> None:
        if self._proc:
            self._proc.stop()
