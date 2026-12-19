"""Microsoft OneDrive (личный) — общие ссылки 1drv.ms / onedrive.live.com.

Статус: ЭКСПЕРИМЕНТАЛЬНЫЙ. Документированный путь — Graph `/shares/{u!base64url}/driveItem` —
с 2024 года для анонимного доступа к личному OneDrive возвращает 401 (сообщения на Microsoft Q&A и
Tech Community). Веб-клиент OneDrive получает анонимный «badger»-токен
(POST https://api-badgerp.svc.ms/v1.0/token, appId веб-клиента) и обращается к api.onedrive.com с
заголовками `Authorization: Badger <token>` и `Prefer: autoredeem`. Этот механизм не документирован
и может перестать работать; мы пробуем его, а при неудаче — классический `download`-вариант ссылки.
Для SharePoint/OneDrive для бизнеса используется штатный параметр `download=1`.
"""

from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core.errors import AccessDenied, DownloadError
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.range_detector import probe
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

BADGER = "https://api-badgerp.svc.ms/v1.0/token"
WEB_APP_ID = "5cbed6ac-a083-4e14-b191-b4ba07653de2"  # публичный идентификатор веб-клиента OneDrive
API = "https://api.onedrive.com/v1.0"


def share_token(url: str) -> str:
    return "u!" + base64.urlsafe_b64encode(url.strip().encode()).decode().rstrip("=")


def _is_sharepoint(host: str) -> bool:
    return host.endswith(".sharepoint.com")


@register
class OneDriveProvider(Provider):
    id = "onedrive"
    title = "OneDrive"
    badge = "1D"
    color = "#0364B8"
    priority = 20

    def __init__(self, session) -> None:
        super().__init__(session)
        self._token: tuple[str, float] | None = None

    @classmethod
    def can_handle(cls, url: str) -> bool:
        host = (urlsplit(url.strip()).hostname or "").lower()
        return host in ("1drv.ms", "onedrive.live.com", "api.onedrive.com") or _is_sharepoint(host)

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, range_requests=True, checksums=("sha1",),
                            max_connections=8, notes="Экспериментально: анонимный доступ Microsoft не документирует")

    async def _badger(self) -> str:
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        d = await self.get_json(BADGER, method="POST", json_body={"appId": WEB_APP_ID})
        tok = d.get("token")
        if not tok:
            raise AccessDenied("no badger token")
        exp = time.time() + 3000
        self._token = (tok, exp)
        return tok

    async def _api(self, path: str, params: dict | None = None) -> dict:
        tok = await self._badger()
        return await self.get_json(f"{API}{path}", params=params,
                                   headers={"Authorization": f"Badger {tok}", "Prefer": "autoredeem"})

    async def _resolve_short(self, url: str) -> str:
        host = (urlsplit(url).hostname or "").lower()
        if host != "1drv.ms":
            return url
        _, final = await self.get_text(url)
        return final

    def _item_file(self, it: dict, rel: str) -> RemoteFile:
        hashes = (it.get("file") or {}).get("hashes") or {}
        checks = {}
        if hashes.get("sha256Hash"):
            checks["sha256"] = hashes["sha256Hash"]
        elif hashes.get("sha1Hash"):
            checks["sha1"] = hashes["sha1Hash"]
        return RemoteFile(
            name=sanitize_name(it.get("name") or "file"), rel_path=rel, size=it.get("size"),
            remote_id=it.get("id", ""), version=it.get("cTag") or it.get("eTag", ""), checksums=checks,
            link=DirectLink(it["@content.downloadUrl"]) if it.get("@content.downloadUrl") else None,
            extra={"drive": (it.get("parentReference") or {}).get("driveId", ""), "item": it.get("id", "")},
            max_connections=8,
        )

    async def _root_item(self, url: str) -> dict:
        return await self._api(f"/shares/{share_token(url)}/driveItem",
                               {"$expand": "children", "$select": "*"})

    async def get_metadata(self, url: str) -> ResolvedLink:
        host = (urlsplit(url).hostname or "").lower()
        if _is_sharepoint(host):
            return await self._sharepoint_meta(url)
        try:
            it = await self._root_item(url)
        except DownloadError as e:
            return await self._legacy_meta(url, e)
        name = sanitize_name(it.get("name") or "onedrive")
        if "folder" in it:
            return self._resolved(url, LinkKind.FOLDER, name, total_size=it.get("size"),
                                  file_count=(it.get("folder") or {}).get("childCount"))
        f = self._item_file(it, name)
        return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])

    async def _legacy_meta(self, url: str, cause: Exception) -> ResolvedLink:
        """Старые ссылки onedrive.live.com/redir?…&authkey=… → /download?…"""
        full = await self._resolve_short(url)
        p = urlsplit(full)
        q = dict(parse_qsl(p.query))
        if "resid" not in q:
            raise AccessDenied(str(cause), user_message="OneDrive не отдал файл анонимно. Возможно, Microsoft "
                               "требует вход для этой ссылки. Попросите владельца прислать ссылку «Для всех».")
        dl = urlunsplit((p.scheme, p.netloc, "/download", urlencode(q), ""))
        info = await probe(self.session, dl)
        name = sanitize_name(info.filename or "onedrive")
        f = RemoteFile(name=name, rel_path=name, size=info.size, link=DirectLink(dl), extra={"url": dl})
        return self._resolved(url, LinkKind.FILE, name, total_size=info.size, file_count=1, files=[f])

    async def _sharepoint_meta(self, url: str) -> ResolvedLink:
        p = urlsplit(url)
        q = [(k, v) for k, v in parse_qsl(p.query) if k != "download"] + [("download", "1")]
        dl = urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))
        info = await probe(self.session, dl)
        if "text/html" in info.content_type:
            raise AccessDenied("sharepoint html", user_message="SharePoint требует вход или это ссылка на папку — "
                               "анонимно скачать не получилось.")
        name = sanitize_name(info.filename or "sharepoint")
        f = RemoteFile(name=name, rel_path=name, size=info.size, link=DirectLink(dl), extra={"url": dl})
        return self._resolved(url, LinkKind.FILE, name, total_size=info.size, file_count=1, files=[f])

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        if meta.kind == LinkKind.FILE:
            for f in meta.files:
                yield f
            return
        root = await self._root_item(url)
        drive = (root.get("parentReference") or {}).get("driveId", "")
        stack: list[tuple[dict, str]] = [(root, "")]
        while stack:
            folder, rel = stack.pop()
            children = folder.get("children")
            next_link = folder.get("children@odata.nextLink")
            if children is None:
                d = await self._api(f"/drives/{drive}/items/{folder['id']}/children")
                children, next_link = d.get("value", []), d.get("@odata.nextLink")
            while True:
                for ch in children:
                    crel = f"{rel}{sanitize_name(ch.get('name') or '_')}"
                    if "folder" in ch:
                        stack.append((ch, crel + "/"))
                    else:
                        yield self._item_file(ch, crel)
                if not next_link:
                    break
                tok = await self._badger()
                d = await self.get_json(next_link, headers={"Authorization": f"Badger {tok}"})
                children, next_link = d.get("value", []), d.get("@odata.nextLink")

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        if "url" in file.extra:
            return DirectLink(file.extra["url"])
        it = await self._api(f"/drives/{file.extra['drive']}/items/{file.extra['item']}")
        u = it.get("@content.downloadUrl")
        if not u:
            raise AccessDenied("no downloadUrl")
        return DirectLink(u)
