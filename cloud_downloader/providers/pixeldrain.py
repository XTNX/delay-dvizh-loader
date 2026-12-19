"""Pixeldrain — официальный публичный API без ключа (https://pixeldrain.com/api).

* GET /api/file/{id}/info — имя, размер, hash_sha256;
* GET /api/file/{id} — содержимое (поддерживает Range);
* GET /api/list/{id} — списки (альбомы) файлов.
У бесплатной выдачи есть суточный лимит трафика (сервис отвечает ошибкой) — показываем сообщение.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

API = "https://pixeldrain.com/api"


def parse(url: str) -> tuple[str, str]:
    m = re.match(r"^/(u|l|api/file|api/list)/([A-Za-z0-9]+)", urlsplit(url.strip()).path)
    if not m:
        raise ValueError("pixeldrain id")
    return ("list" if m.group(1) in ("l", "api/list") else "file"), m.group(2)


@register
class PixeldrainProvider(Provider):
    id = "pixeldrain"
    title = "Pixeldrain"
    badge = "Px"
    color = "#5C6BC0"
    priority = 30

    @classmethod
    def can_handle(cls, url: str) -> bool:
        if (urlsplit(url.strip()).hostname or "").lower() not in ("pixeldrain.com", "www.pixeldrain.com"):
            return False
        try:
            parse(url)
            return True
        except ValueError:
            return False

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, range_requests=True, checksums=("sha256",),
                            max_connections=4, notes="Официальный API; суточный лимит бесплатного трафика")

    def _file(self, d: dict, rel: str | None = None) -> RemoteFile:
        name = sanitize_name(d.get("name") or d["id"])
        checks = {"sha256": d["hash_sha256"]} if d.get("hash_sha256") else {}
        return RemoteFile(name=name, rel_path=rel or name, size=d.get("size"), remote_id=d["id"], checksums=checks,
                          link=DirectLink(f"{API}/file/{d['id']}?download"), extra={"id": d["id"]},
                          max_connections=4)

    async def get_metadata(self, url: str) -> ResolvedLink:
        kind, pid = parse(url)
        if kind == "file":
            d = await self.get_json(f"{API}/file/{pid}/info")
            f = self._file(d)
            return self._resolved(url, LinkKind.FILE, f.name, total_size=f.size, file_count=1, files=[f])
        d = await self.get_json(f"{API}/list/{pid}")
        files = [self._file(x) for x in d.get("files", [])]
        return self._resolved(url, LinkKind.FOLDER, sanitize_name(d.get("title") or pid),
                              total_size=sum(f.size or 0 for f in files), file_count=len(files), files=files)

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        for f in meta.files:
            yield f

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        return DirectLink(f"{API}/file/{file.extra['id']}?download")
