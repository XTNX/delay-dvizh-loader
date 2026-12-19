"""Облако Mail.ru — публичные ссылки cloud.mail.ru/public/<id>.

Официальной документации нет. Используется механизм веб-клиента (подтверждено открытым кодом
cmrudl.py и обсуждениями на Habr Q&A; статус — НЕПРОВЕРЕН вживую в этой сборке):
* адрес сервера выдачи `weblink_get` — из `GET /api/v2/dispatcher` (или из JSON в HTML страницы);
* прямая ссылка на файл: `{weblink_get}/{weblink}`, Range поддерживается сервером выдачи;
* содержимое папки: `GET /api/v4/public/list?weblink=…&limit=…&offset=…` (запасной вариант — v2 folder).
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from urllib.parse import quote, unquote, urlsplit

from ..core.errors import DownloadError, ListingFailed, NotFound, ProviderFormatChanged
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

BASE = "https://cloud.mail.ru"
PAGE = 500


def weblink_of(url: str) -> str:
    path = unquote(urlsplit(url.strip()).path)
    m = re.match(r"^/public/(.+?)/?$", path)
    if not m:
        raise ValueError("not a public link")
    return m.group(1)


@register
class MailRuProvider(Provider):
    id = "mailru"
    title = "Облако Mail.ru"
    badge = "@"
    color = "#005FF9"
    priority = 10

    def __init__(self, session) -> None:
        super().__init__(session)
        self._weblink_get: str | None = None

    @classmethod
    def can_handle(cls, url: str) -> bool:
        p = urlsplit(url.strip())
        return (p.hostname or "").lower() == "cloud.mail.ru" and p.path.startswith("/public/")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, range_requests=True, max_connections=8,
                            notes="Неофициальный механизм веб-клиента")

    async def _dispatcher(self, page_url: str | None = None) -> str:
        if self._weblink_get:
            return self._weblink_get
        try:
            d = await self.get_json(f"{BASE}/api/v2/dispatcher", headers={"Referer": BASE + "/"})
            items = ((d.get("body") or {}).get("weblink_get") or [])
            if items and items[0].get("url"):
                self._weblink_get = items[0]["url"].rstrip("/")
                return self._weblink_get
        except DownloadError:
            pass
        if page_url:  # запасной вариант: настройки в HTML страницы
            page, _ = await self.get_text(page_url)
            m = re.search(r'"weblink_get"\s*:\s*\[\s*\{[^}]*?"url"\s*:\s*"([^"]+)"', page)
            if m:
                self._weblink_get = m.group(1).replace("\\/", "/").rstrip("/")
                return self._weblink_get
        raise ProviderFormatChanged("mail.ru dispatcher")

    async def _list(self, weblink: str, offset: int) -> dict:
        params = {"weblink": weblink, "offset": offset, "limit": PAGE}
        try:
            d = await self.get_json(f"{BASE}/api/v4/public/list", params=params, headers={"Referer": BASE + "/"},
                                    ok_statuses=(404,))
            if d.get("error") or d.get("status") == 404:
                raise NotFound("mail.ru 404")
            return d
        except (ProviderFormatChanged, NotFound):
            raise
        except DownloadError:
            d = await self.get_json(f"{BASE}/api/v2/folder", params=params, headers={"Referer": BASE + "/"})
            return d.get("body") or d

    def _file(self, it: dict, rel: str) -> RemoteFile:
        return RemoteFile(name=sanitize_name(it.get("name") or "file"), rel_path=rel, size=it.get("size"),
                          remote_id=it.get("weblink", ""), version=it.get("hash", ""), mtime=it.get("mtime"),
                          extra={"weblink": it.get("weblink", "")}, max_connections=8)

    async def get_metadata(self, url: str) -> ResolvedLink:
        wl = weblink_of(url)
        await self._dispatcher(url)
        d = await self._list(wl, 0)
        kind = d.get("type") or d.get("kind")
        name = sanitize_name(d.get("name") or wl.rsplit("/", 1)[-1])
        if kind == "file":
            it = dict(d)
            it.setdefault("weblink", wl)
            f = self._file(it, name)
            return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])
        count = d.get("count") or {}
        files = count.get("files") if isinstance(count, dict) else None
        return self._resolved(url, LinkKind.FOLDER, name, total_size=d.get("size"), file_count=files)

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        wl = weblink_of(url)
        await self._dispatcher(url)
        stack = [(wl, "")]
        while stack:
            link, rel = stack.pop()
            offset = 0
            while True:
                try:
                    d = await self._list(link, offset)
                except (json.JSONDecodeError, KeyError) as e:
                    raise ListingFailed(str(e)) from e
                if d.get("type") == "file" and not d.get("list"):
                    it = dict(d)
                    it.setdefault("weblink", link)
                    yield self._file(it, sanitize_name(d.get("name") or "file"))
                    break
                items = d.get("list") or []
                for it in items:
                    crel = f"{rel}{sanitize_name(it.get('name') or '_')}"
                    if it.get("type") == "folder" or it.get("kind") == "folder":
                        stack.append((it["weblink"], crel + "/"))
                    else:
                        yield self._file(it, crel)
                offset += len(items)
                total = (d.get("count") or {})
                total_n = (total.get("files", 0) + total.get("folders", 0)) if isinstance(total, dict) else 0
                if not items or offset >= total_n:
                    break

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        base = await self._dispatcher()
        return DirectLink(f"{base}/{quote(file.extra['weblink'])}", headers={"Referer": BASE + "/"})

    async def refresh_download_url(self, file: RemoteFile) -> DirectLink:
        self._weblink_get = None  # сервер выдачи мог смениться
        return await self.get_download_url(file)
