"""Яндекс Диск — официальный публичный REST API, без авторизации и ключей.

Документация: https://yandex.ru/dev/disk-api/doc/ru/reference/public
* GET /v1/disk/public/resources?public_key=…&path=…&limit=…&offset=… — метаданные и содержимое папки
  (поля name, path, type, size, md5, sha256, modified, _embedded.items/total);
* GET /v1/disk/public/resources/download?public_key=…&path=… — временная ссылка `href`.
  Для папки без `path` сервис отдаёт ссылку на ZIP-архив всей папки.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import datetime
from urllib.parse import unquote, urlsplit

from ..core.errors import AccessDenied, DownloadError, NotFound, PasswordRequired, QuotaExceeded
from ..core.models import ArchiveOption, Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

API = "https://cloud-api.yandex.net/v1/disk/public/resources"
_HOSTS = re.compile(r"^(disk\.yandex\.[a-z.]+|yadi\.sk|disk\.360\.yandex\.[a-z.]+)$", re.I)
PAGE = 1000


def _ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@register
class YandexDiskProvider(Provider):
    id = "yandex"
    title = "Яндекс Диск"
    badge = "Я"
    color = "#FC3F1D"
    priority = 10

    @classmethod
    def can_handle(cls, url: str) -> bool:
        p = urlsplit(url.strip())
        return bool(p.hostname and _HOSTS.match(p.hostname)) and (
            p.path.startswith(("/d/", "/i/", "/public")) or p.hostname.lower() == "yadi.sk"
        )

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, archive_folders=True, range_requests=True,
                            checksums=("sha256", "md5"), max_connections=16,
                            notes="Публичный API; у файлов есть md5 и sha256; папка целиком — ZIP")

    @staticmethod
    def _public_key(url: str) -> tuple[str, str]:
        """Ссылка вида https://disk.yandex.ru/d/KEY/вложенный/путь → (ключ, путь внутри)."""
        p = urlsplit(url.strip())
        parts = [unquote(x) for x in p.path.split("/") if x]  # из браузера путь приходит с %20
        if len(parts) >= 2 and parts[0] in ("d", "i"):
            base = f"{p.scheme}://{p.hostname}/{parts[0]}/{parts[1]}"
            inner = "/" + "/".join(parts[2:]) if len(parts) > 2 else ""
            return base, inner
        return url.strip(), ""

    async def _get(self, url: str, params: dict) -> dict:
        try:
            data = await self.get_json(url, params=params, ok_statuses=(400, 403, 404, 410, 423, 429))
        except DownloadError:
            raise
        err = data.get("error") if isinstance(data, dict) else None
        if err:
            if err in ("DiskNotFoundError", "DiskResourceNotFoundError"):
                raise NotFound(err)
            if err in ("DiskPublicResourceDownloadLimitExceededError", "DiskResourceDownloadLimitExceededError"):
                raise QuotaExceeded(err, user_message="Яндекс Диск временно ограничил скачивание этого файла "
                                    "(превышен лимит). Попробуйте позже.")
            if "Password" in err:
                raise PasswordRequired(err)
            raise AccessDenied(f"{err}: {data.get('description', '')}")
        return data

    async def get_metadata(self, url: str) -> ResolvedLink:
        key, inner = self._public_key(url)
        params = {"public_key": key, "limit": 0}
        if inner:
            params["path"] = inner
        d = await self._get(API, params)
        name = sanitize_name(d.get("name") or "yandex-disk")
        if d.get("type") == "file":
            f = self._file(d, key, "", name)
            return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])
        total = (d.get("_embedded") or {}).get("total")
        archive = RemoteFile(name=name + ".zip", rel_path=name + ".zip", size=None,
                             extra={"key": key, "path": inner, "archive": True})
        res = self._resolved(url, LinkKind.FOLDER, name, archive=ArchiveOption(archive, resumable=False))
        if total is not None:
            res.warnings.append(f"элементов в корне папки: {total}")
        return res

    def _file(self, d: dict, key: str, base: str, rel: str) -> RemoteFile:
        checks = {k: d[k] for k in ("sha256", "md5") if d.get(k)}
        return RemoteFile(
            name=sanitize_name(d.get("name") or "file"), rel_path=rel, size=d.get("size"),
            remote_id=d.get("resource_id", ""), version=d.get("revision") and str(d["revision"]) or d.get("md5", ""),
            checksums=checks, mtime=_ts(d.get("modified")),
            extra={"key": key, "path": d.get("path", "")}, max_connections=16,
        )

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        key, inner = self._public_key(url)
        root = await self._get(API, {"public_key": key, "path": inner or "/", "limit": 0} if inner
                               else {"public_key": key, "limit": 0})
        if root.get("type") == "file":
            yield self._file(root, key, "", sanitize_name(root.get("name") or "file"))
            return
        stack: list[tuple[str, str]] = [(inner or "/", "")]
        while stack:
            path, rel_dir = stack.pop()
            offset = 0
            while True:
                d = await self._get(API, {"public_key": key, "path": path, "limit": PAGE, "offset": offset,
                                          "sort": "name"})
                emb = d.get("_embedded") or {}
                items = emb.get("items") or []
                for it in items:
                    rel = f"{rel_dir}{it.get('name', '_')}"
                    if it.get("type") == "dir":
                        stack.append((it["path"], rel + "/"))
                    else:
                        yield self._file(it, key, rel_dir, rel)
                offset += len(items)
                if not items or offset >= int(emb.get("total") or 0):
                    break

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        params = {"public_key": file.extra["key"]}
        path = file.extra.get("path")
        if path and path != "/":
            params["path"] = path
        d = await self._get(API + "/download", params)
        href = d.get("href")
        if not href:
            raise AccessDenied("no href")
        return DirectLink(href)
