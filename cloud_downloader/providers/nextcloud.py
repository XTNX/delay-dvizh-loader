"""Nextcloud / ownCloud — публичные ссылки https://сервер/s/<token> (и /index.php/s/<token>).

Документированный публичный WebDAV: https://сервер/public.php/webdav/ с Basic-авторизацией
`<token>:` (пароль пустой, либо пароль ссылки). PROPFIND (Depth: 1) даёт список с размерами и ETag;
файлы отдаются GET с поддержкой Range. Папку целиком сервер отдаёт ZIP: /s/<token>/download.
Определение сервера: ответ /status.php с полем `productname` (Nextcloud/ownCloud).
"""

from __future__ import annotations

import base64
import re
import xml.etree.ElementTree as ET  # noqa: S405 — разбор ответа сервера, без внешних сущностей
from collections.abc import AsyncIterator
from urllib.parse import quote, unquote, urlsplit

import aiohttp

from ..core.errors import AccessDenied, DownloadError, NotFound, PasswordRequired
from ..core.models import ArchiveOption, Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.client import map_network_error, raise_for_status
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

_PATH = re.compile(r"^(.*?)/(?:index\.php/)?s/([A-Za-z0-9]{5,})/?$")
DAV = "{DAV:}"


def parse(url: str) -> tuple[str, str]:
    p = urlsplit(url.strip())
    m = _PATH.match(p.path)
    if not m:
        raise ValueError("not a share link")
    return f"{p.scheme}://{p.netloc}{m.group(1)}", m.group(2)


@register
class NextcloudProvider(Provider):
    id = "nextcloud"
    title = "Nextcloud / ownCloud"
    badge = "NC"
    color = "#0082C9"
    priority = 500  # перед прямыми ссылками, после крупных облаков

    @classmethod
    def can_handle(cls, url: str) -> bool:
        try:
            parse(url)
        except ValueError:
            return False
        return urlsplit(url).scheme in ("http", "https")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, archive_folders=True, range_requests=True,
                            max_connections=8, notes="Публичный WebDAV")

    def _auth(self, token: str) -> dict[str, str]:
        return {"Authorization": "Basic " + base64.b64encode(f"{token}:".encode()).decode(),
                "X-Requested-With": "XMLHttpRequest"}

    async def _propfind(self, base: str, token: str, path: str) -> list[dict]:
        url = f"{base}/public.php/webdav{quote(path)}"
        body = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/>'
                "<d:resourcetype/><d:getetag/><d:getlastmodified/></d:prop></d:propfind>")
        try:
            async with self.session.request("PROPFIND", url, data=body, headers={**self._auth(token), "Depth": "1",
                                            "Content-Type": "application/xml"},
                                            auto_decompress=True) as resp:
                if resp.status == 401:
                    raise PasswordRequired("nextcloud 401")
                if resp.status == 404:
                    raise NotFound("nextcloud 404")
                raise_for_status(resp.status, resp.headers, url)
                text = await resp.text()
        except DownloadError:
            raise
        except (aiohttp.ClientError, TimeoutError) as e:
            raise map_network_error(e) from e
        if "<!DOCTYPE" in text[:200] or "<!ENTITY" in text:
            raise AccessDenied("unexpected DTD in WebDAV response")
        root = ET.fromstring(text)  # noqa: S314 — DTD/сущности отвергнуты выше
        items = []
        prefix = urlsplit(url).path.rstrip("/")
        for r in root.findall(f"{DAV}response"):
            href = unquote(r.findtext(f"{DAV}href") or "")
            prop = r.find(f"{DAV}propstat/{DAV}prop")
            if prop is None:
                continue
            is_dir = prop.find(f"{DAV}resourcetype/{DAV}collection") is not None
            length = prop.findtext(f"{DAV}getcontentlength")
            rel_href = href.rstrip("/")
            items.append({"href": rel_href, "self": rel_href == unquote(prefix), "dir": is_dir,
                          "size": int(length) if length and length.isdigit() else None,
                          "etag": (prop.findtext(f"{DAV}getetag") or "").strip('"'),
                          "name": rel_href.rsplit("/", 1)[-1]})
        return items

    async def get_metadata(self, url: str) -> ResolvedLink:
        base, token = parse(url)
        items = await self._propfind(base, token, "/")
        me = next((i for i in items if i["self"]), None)
        children = [i for i in items if not i["self"]]
        if me is not None and not me["dir"] or (me is None and len(items) == 1 and not items[0]["dir"]):
            it = me or items[0]
            name = sanitize_name(it["name"] or token)
            f = RemoteFile(name=name, rel_path=name, size=it["size"], version=it["etag"],
                           extra={"base": base, "token": token, "path": "/"}, max_connections=8)
            return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])
        archive = RemoteFile(name=f"{token}.zip", rel_path=f"{token}.zip",
                             link=DirectLink(f"{base}/s/{token}/download"),
                             extra={"base": base, "token": token, "zip": True}, max_connections=1)
        return self._resolved(url, LinkKind.FOLDER, token, file_count=None,
                              archive=ArchiveOption(archive, resumable=False),
                              warnings=[f"элементов в корне: {len(children)}"])

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        base, token = parse(url)
        stack = ["/"]
        while stack:
            path = stack.pop()
            for it in await self._propfind(base, token, path):
                if it["self"]:
                    if not it["dir"]:
                        name = sanitize_name(it["name"] or token)
                        yield RemoteFile(name=name, rel_path=name, size=it["size"], version=it["etag"],
                                         extra={"base": base, "token": token, "path": "/"})
                    continue
                child = path.rstrip("/") + "/" + it["name"]
                if it["dir"]:
                    stack.append(child)
                else:
                    yield RemoteFile(name=sanitize_name(it["name"]), rel_path=child.lstrip("/"), size=it["size"],
                                     version=it["etag"], extra={"base": base, "token": token, "path": child},
                                     max_connections=8)

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        e = file.extra
        if e.get("zip"):
            return DirectLink(f"{e['base']}/s/{e['token']}/download")
        return DirectLink(f"{e['base']}/public.php/webdav{quote(e['path'])}", headers=self._auth(e["token"]))
