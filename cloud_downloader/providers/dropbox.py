"""Dropbox — общие ссылки, анонимно.

Официальный механизм (help.dropbox.com «force download»): параметр `dl=1` у общей ссылки.
* Файл: перенаправление на dl.dropboxusercontent.com, Range поддерживается (проверяется запросом).
* Папка: `dl=1` отдаёт ZIP всей папки, собираемый на лету: размер заранее неизвестен, докачка
  архива не гарантируется; по справке Dropbox у такой выдачи есть ограничения размера/числа файлов.
  Пофайлового списка папки без API-токена нет, поэтому для папок — только стратегия «архив».
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core.models import ArchiveOption, Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.range_detector import probe
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register


def with_dl1(url: str) -> str:
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k not in ("dl", "raw")]
    q.append(("dl", "1"))
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))


def is_folder(url: str) -> bool:
    path = urlsplit(url).path
    return path.startswith(("/scl/fo/", "/sh/"))


@register
class DropboxProvider(Provider):
    id = "dropbox"
    title = "Dropbox"
    badge = "Db"
    color = "#0061FE"
    priority = 10

    @classmethod
    def can_handle(cls, url: str) -> bool:
        host = (urlsplit(url.strip()).hostname or "").lower()
        return host in ("www.dropbox.com", "dropbox.com", "dl.dropboxusercontent.com", "db.tt")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, archive_folders=True, range_requests=None,
                            max_connections=8, notes="Папки — только ZIP-архивом (без API-токена нет списка)")

    async def get_metadata(self, url: str) -> ResolvedLink:
        dl = with_dl1(url)
        info = await probe(self.session, dl)
        name = sanitize_name(info.filename or "dropbox")
        if is_folder(url):
            zname = name if name.lower().endswith(".zip") else name + ".zip"
            arch = RemoteFile(name=zname, rel_path=zname, size=info.size, link=DirectLink(dl),
                              extra={"url": dl}, max_connections=1 if not info.range_ok else 8)
            title = zname[:-4]
            return self._resolved(url, LinkKind.FOLDER, title, total_size=info.size,
                                  archive=ArchiveOption(arch, resumable=info.range_ok), archive_only=True)
        f = RemoteFile(name=name, rel_path=name, size=info.size, link=DirectLink(dl), version=info.etag,
                       extra={"url": dl}, max_connections=8)
        return self._resolved(url, LinkKind.FILE, name, total_size=info.size, file_count=1, files=[f])

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        for f in meta.files:
            yield f

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        return DirectLink(file.extra["url"])
