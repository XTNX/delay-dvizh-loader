"""iCloud Drive — общие ссылки https://www.icloud.com/iclouddrive/<shortGUID>#имя.

Механизм веб-клиента iCloud: CloudKit Web Services `records/resolve` (документирован Apple для
CloudKit JS, публичная база) — POST
https://ckdatabasews.icloud.com/database/1/com.apple.cloudkit/production/public/records/resolve
с телом {"shortGUIDs":[{"value": "<id>"}]}. В ответе `rootRecord.fields.fileContent.value.downloadURL`
(временная ссылка, `${f}` заменяется на имя файла) и `size`.

Статус: ЧАСТИЧНО (только отдельные файлы). Анонимная выдача содержимого общих ПАПОК через этот
механизм не подтверждена — для папок показываем понятное сообщение. Механизм неофициальный.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from urllib.parse import quote, unquote, urlsplit

from ..core.errors import AccessDenied, NotFound, ProviderFormatChanged
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

RESOLVE = ("https://ckdatabasews.icloud.com/database/1/com.apple.cloudkit/production/public/records/resolve")


def short_guid(url: str) -> tuple[str, str]:
    p = urlsplit(url.strip())
    m = re.match(r"^/iclouddrive/([0-9A-Za-z_-]{10,})", p.path)
    if not m:
        raise ValueError("not iCloud Drive link")
    return m.group(1), unquote(p.fragment or "")


@register
class ICloudDriveProvider(Provider):
    id = "icloud"
    title = "iCloud Drive"
    badge = "iC"
    color = "#3693F3"
    priority = 10

    @classmethod
    def can_handle(cls, url: str) -> bool:
        p = urlsplit(url.strip())
        return (p.hostname or "").lower() in ("www.icloud.com", "icloud.com") and p.path.startswith("/iclouddrive/")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=False, range_requests=True, max_connections=8,
                            notes="Только файлы; общие папки анонимно не подтверждены")

    async def _resolve(self, guid: str) -> dict:
        d = await self.get_json(RESOLVE, method="POST", json_body={"shortGUIDs": [{"value": guid}]},
                                headers={"Content-Type": "text/plain", "Origin": "https://www.icloud.com"})
        results = d.get("results") or []
        if not results:
            raise ProviderFormatChanged("icloud: no results")
        r = results[0]
        if r.get("serverErrorCode") or r.get("reason"):
            code = r.get("serverErrorCode", "")
            if code in ("NOT_FOUND", "UNKNOWN_ITEM"):
                raise NotFound(code)
            raise AccessDenied(code or r.get("reason", ""))
        return r

    async def get_metadata(self, url: str) -> ResolvedLink:
        guid, frag_name = short_guid(url)
        r = await self._resolve(guid)
        root = r.get("rootRecord") or {}
        fields = root.get("fields") or {}
        content = (fields.get("fileContent") or {}).get("value") or {}
        if not content.get("downloadURL"):
            raise AccessDenied("icloud folder", user_message="Это общая папка iCloud Drive. Анонимное скачивание "
                               "папок iCloud пока не поддерживается — попросите прислать ссылки на файлы или архив.")
        ext = ((fields.get("extension") or {}).get("value")) or ""
        name = frag_name or r.get("shareTitle") or guid
        if ext and not name.lower().endswith("." + ext.lower()):
            name = f"{name}.{ext}"
        name = sanitize_name(name)
        f = RemoteFile(name=name, rel_path=name, size=content.get("size"), remote_id=root.get("recordName", ""),
                       version=root.get("recordChangeTag", ""), extra={"guid": guid, "name": name},
                       link=DirectLink(content["downloadURL"].replace("${f}", quote(name))), max_connections=8)
        return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        for f in meta.files:
            yield f

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        r = await self._resolve(file.extra["guid"])
        content = (((r.get("rootRecord") or {}).get("fields") or {}).get("fileContent") or {}).get("value") or {}
        if not content.get("downloadURL"):
            raise ProviderFormatChanged("icloud: no downloadURL")
        return DirectLink(content["downloadURL"].replace("${f}", quote(file.extra["name"])))
