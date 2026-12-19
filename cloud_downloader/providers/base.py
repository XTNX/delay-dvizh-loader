"""Единый интерфейс адаптера облачного хранилища.

Ядро ничего не знает о конкретных сервисах: оно получает от адаптера `ResolvedLink` со списком
`RemoteFile` и умеет обновлять прямую ссылку через `refresh_download_url`.
"""

from __future__ import annotations

import abc
import json
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import aiohttp

from ..core.errors import DownloadError, ProviderFormatChanged
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.client import map_network_error, raise_for_status


class Provider(abc.ABC):
    id: ClassVar[str] = "base"
    title: ClassVar[str] = "Сервис"
    badge: ClassVar[str] = "⇣"  # короткая метка для иконки сервиса
    color: ClassVar[str] = "#454335"
    priority: ClassVar[int] = 100  # меньше — проверяется раньше

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.session = session

    # ---------------------------------------------------------------- обязательный интерфейс
    @classmethod
    @abc.abstractmethod
    def can_handle(cls, url: str) -> bool: ...

    @abc.abstractmethod
    async def get_metadata(self, url: str) -> ResolvedLink:
        """Быстрые метаданные: тип ссылки, название, размер, число файлов (если известны)."""

    @abc.abstractmethod
    def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        """Все файлы (рекурсивно для папок). Можно отдавать постепенно."""

    @abc.abstractmethod
    async def get_download_url(self, file: RemoteFile) -> DirectLink: ...

    async def refresh_download_url(self, file: RemoteFile) -> DirectLink:
        return await self.get_download_url(file)

    def get_capabilities(self) -> Capabilities:
        return Capabilities()

    async def validate_access(self, url: str) -> None:
        await self.get_metadata(url)

    async def resolve(self, url: str) -> ResolvedLink:
        meta = await self.get_metadata(url)
        if meta.kind == LinkKind.FILE and not meta.files:
            meta.files = [f async for f in self.list_files(url)]
        elif meta.kind == LinkKind.FOLDER and not meta.files and not meta.archive_only:
            meta.file_stream = lambda: self.list_files(url)
        return meta

    # ---------------------------------------------------------------- помощники
    def _resolved(self, url: str, kind: LinkKind, title: str, **kw: Any) -> ResolvedLink:
        return ResolvedLink(source_url=url, provider=self.id, provider_title=self.title, kind=kind,
                            title=title, **kw)

    async def get_json(self, url: str, *, method: str = "GET", params: dict | None = None,
                       json_body: Any = None, data: Any = None, headers: dict | None = None,
                       ok_statuses: tuple[int, ...] = ()) -> Any:
        try:
            async with self.session.request(method, url, params=params, json=json_body, data=data,
                                            headers=headers, allow_redirects=True,
                                            auto_decompress=True) as resp:  # ответы API бывают в gzip
                text = await resp.text(errors="replace")
                if resp.status not in ok_statuses:
                    raise_for_status(resp.status, resp.headers, url)
                try:
                    return json.loads(text)
                except ValueError as e:
                    raise ProviderFormatChanged(f"not json from {resp.url.host}: {text[:120]!r}") from e
        except DownloadError:
            raise
        except (aiohttp.ClientError, TimeoutError) as e:
            raise map_network_error(e) from e

    async def get_text(self, url: str, *, params: dict | None = None, headers: dict | None = None) -> tuple[str, str]:
        try:
            async with self.session.get(url, params=params, headers=headers, allow_redirects=True,
                                        auto_decompress=True) as resp:
                raise_for_status(resp.status, resp.headers, url)
                return await resp.text(errors="replace"), str(resp.url)
        except DownloadError:
            raise
        except (aiohttp.ClientError, TimeoutError) as e:
            raise map_network_error(e) from e
