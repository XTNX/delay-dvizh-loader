"""Служебные ответы облаков (API, HTML) часто приходят сжатыми — адаптеры должны их распаковывать,
хотя байты самих файлов движок получает без распаковки."""

from __future__ import annotations

import gzip
import json

from aiohttp import web

from cloud_downloader.network.client import make_session
from cloud_downloader.providers.yandex_disk import YandexDiskProvider


async def _gzip_server():
    payload = {"name": "Подкаст", "type": "dir"}

    async def api(_request: web.Request) -> web.Response:
        body = gzip.compress(json.dumps(payload, ensure_ascii=False).encode())
        return web.Response(body=body, headers={"Content-Encoding": "gzip", "Content-Type": "application/json"})

    async def page(_request: web.Request) -> web.Response:
        body = gzip.compress("<html>привет</html>".encode())
        return web.Response(body=body, headers={"Content-Encoding": "gzip", "Content-Type": "text/html"})

    app = web.Application()
    app.router.add_get("/api", api)
    app.router.add_get("/page", page)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return runner, f"http://127.0.0.1:{port}", payload


async def test_gzip_json_and_html_are_decoded():
    runner, base, payload = await _gzip_server()
    session = make_session()
    try:
        p = YandexDiskProvider(session)
        assert await p.get_json(f"{base}/api") == payload
        text, _ = await p.get_text(f"{base}/page")
        assert "привет" in text
    finally:
        await session.close()
        await runner.cleanup()
