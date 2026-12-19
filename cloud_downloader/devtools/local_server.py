"""Локальный тестовый HTTP-сервер для тестов и бенчмарков (не используется в рабочем приложении).

Отдаёт файлы из памяти/диска с поддержкой Range, ETag и сценариями сбоев:
* `no_range`      — игнорировать Range (всегда 200);
* `drop_every`    — рвать соединение после N байт каждого ответа;
* `fail_429`      — первые N запросов отвечать 429 с Retry-After;
* `expire_token`  — ссылка требует ?token=… и токен «истекает» после N запросов (403);
* `rate`          — ограничение скорости на соединение (байт/с);
* `max_conn`      — максимум одновременных соединений (лишние — 503).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import web


@dataclass
class Scenario:
    no_range: bool = False
    drop_every: int = 0
    fail_429: int = 0
    expire_after: int = 0
    rate: int = 0
    max_conn: int = 0
    send_length: bool = True


@dataclass
class Blob:
    data: bytes | None = None
    path: Path | None = None
    etag: str = ""
    size: int = 0

    def read(self, start: int, end: int) -> bytes:
        if self.data is not None:
            return self.data[start : end + 1]
        assert self.path is not None
        with open(self.path, "rb") as f:
            f.seek(start)
            return f.read(end - start + 1)


@dataclass
class LocalServer:
    host: str = "127.0.0.1"
    port: int = 0
    blobs: dict[str, Blob] = field(default_factory=dict)
    scenarios: dict[str, Scenario] = field(default_factory=dict)
    requests: int = 0
    bytes_sent: int = 0
    active: int = 0
    peak_active: int = 0
    tokens: dict[str, int] = field(default_factory=dict)
    _runner: web.AppRunner | None = None

    def add_bytes(self, name: str, data: bytes, scenario: Scenario | None = None) -> str:
        self.blobs[name] = Blob(data=data, etag='"' + hashlib.md5(data).hexdigest() + '"', size=len(data))  # noqa: S324
        self.scenarios[name] = scenario or Scenario()
        return self.url(name)

    def add_file(self, name: str, path: Path, scenario: Scenario | None = None) -> str:
        st = path.stat()
        self.blobs[name] = Blob(path=path, etag=f'"{st.st_size:x}-{int(st.st_mtime):x}"', size=st.st_size)
        self.scenarios[name] = scenario or Scenario()
        return self.url(name)

    def replace(self, name: str, data: bytes) -> None:
        sc = self.scenarios.get(name)
        self.add_bytes(name, data, sc)

    def url(self, name: str) -> str:
        return f"http://{self.host}:{self.port}/f/{name}"

    def new_token(self, name: str) -> str:
        tok = os.urandom(6).hex()
        self.tokens[tok] = 0
        return f"{self.url(name)}?token={tok}"

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/f/{name}", self.handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        sockets = site._server.sockets  # type: ignore[union-attr]
        self.port = sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        blob = self.blobs.get(name)
        if blob is None:
            raise web.HTTPNotFound()
        sc = self.scenarios[name]
        self.requests += 1
        if sc.fail_429 > 0:
            sc.fail_429 -= 1
            return web.Response(status=429, headers={"Retry-After": "1"})
        if sc.expire_after:
            tok = request.query.get("token", "")
            if tok not in self.tokens:
                return web.Response(status=403)
            self.tokens[tok] += 1
            if self.tokens[tok] > sc.expire_after:
                return web.Response(status=403)
        if sc.max_conn and self.active >= sc.max_conn:
            return web.Response(status=503, headers={"Retry-After": "1"})

        start, end, status = 0, blob.size - 1, 200
        rng = request.headers.get("Range")
        if rng and not sc.no_range and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            if_range = request.headers.get("If-Range")
            if not if_range or if_range == blob.etag:
                start = int(a) if a else 0
                end = min(int(b), blob.size - 1) if b else blob.size - 1
                if start >= blob.size:
                    return web.Response(status=416, headers={"Content-Range": f"bytes */{blob.size}"})
                status = 206
        headers = {"ETag": blob.etag, "Accept-Ranges": "none" if sc.no_range else "bytes",
                   "Content-Type": "application/octet-stream",
                   "Content-Disposition": f"attachment; filename=\"{name}\""}
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{blob.size}"
        resp = web.StreamResponse(status=status, headers=headers)
        if sc.send_length:
            resp.content_length = end - start + 1
        await resp.prepare(request)
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            pos, sent = start, 0
            step = 256 * 1024
            while pos <= end:
                n = min(step, end - pos + 1)
                if sc.drop_every and sent + n > sc.drop_every:
                    n = max(1, sc.drop_every - sent)
                    await resp.write(blob.read(pos, pos + n - 1))
                    self.bytes_sent += n
                    request.transport.close()  # type: ignore[union-attr]
                    return resp
                await resp.write(blob.read(pos, pos + n - 1))
                pos += n
                sent += n
                self.bytes_sent += n
                if sc.rate:
                    await asyncio.sleep(n / sc.rate)
            await resp.write_eof()
        finally:
            self.active -= 1
        return resp


def random_bytes(n: int, seed: int = 1) -> bytes:
    rnd = random.Random(seed)
    return rnd.randbytes(n)
