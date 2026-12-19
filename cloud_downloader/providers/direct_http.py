"""Прямые HTTP/HTTPS-ссылки (в том числе S3, R2, B2 и другие подписанные публичные ссылки)."""

from __future__ import annotations

import mimetypes
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.client import validate_url
from ..network.range_detector import probe
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register


@register
class DirectHttpProvider(Provider):
    id = "http"
    title = "Прямая ссылка"
    badge = "WWW"
    color = "#454335"
    priority = 1000  # запасной вариант — после всех облаков

    @classmethod
    def can_handle(cls, url: str) -> bool:
        return urlsplit(url.strip()).scheme.lower() in ("http", "https")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, range_requests=None, notes="Range проверяется запросом")

    async def get_metadata(self, url: str) -> ResolvedLink:
        url = validate_url(url)
        info = await probe(self.session, url)
        name = sanitize_name(info.filename or urlsplit(url).hostname or "download", "download")
        if "." not in name and info.content_type:
            ext = mimetypes.guess_extension(info.content_type.split(";")[0].strip())
            if ext and ext not in (".bin", ".htm", ".html"):
                name += ext
        f = RemoteFile(name=name, rel_path=name, size=info.size, link=DirectLink(url),
                       extra={"url": url}, version=info.etag)
        return self._resolved(url, LinkKind.FILE, name, total_size=info.size, file_count=1, files=[f])

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        for f in meta.files:
            yield f

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        return DirectLink(file.extra["url"])
