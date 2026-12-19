"""Модели данных, общие для провайдеров, движков и интерфейса."""

from __future__ import annotations

import enum
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


class LinkKind(enum.StrEnum):
    FILE = "file"
    FOLDER = "folder"


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    RESOLVING = "resolving"
    DOWNLOADING = "downloading"
    PAUSED = "paused"
    VERIFYING = "verifying"
    EXTRACTING = "extracting"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class FileStatus(enum.StrEnum):
    PENDING = "pending"
    DOWNLOADING = "downloading"
    VERIFYING = "verifying"
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"


class StreamTransform(Protocol):
    """Преобразование потока байтов (например, расшифровка MEGA). Создаётся на смещение."""

    def update(self, data: bytes) -> bytes: ...


@dataclass(slots=True)
class Capabilities:
    anonymous: bool = True
    folders: bool = False
    archive_folders: bool = False
    range_requests: bool | None = None  # None — проверяется запросом
    checksums: tuple[str, ...] = ()
    max_connections: int = 16
    notes: str = ""


@dataclass(slots=True)
class DirectLink:
    """Прямая ссылка на байты файла. Не сохраняется в базу (может быть подписанной)."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    expires_at: float | None = None


@dataclass(slots=True)
class RemoteFile:
    name: str
    rel_path: str  # путь внутри загрузки, с '/' как разделителем; включает имя
    size: int | None = None
    remote_id: str = ""
    version: str = ""  # версия/ревизия, если сервис её даёт
    checksums: dict[str, str] = field(default_factory=dict)  # 'md5' / 'sha1' / 'sha256' / 'mega-mac'
    mtime: float | None = None
    link: DirectLink | None = None
    # Данные провайдера, нужные для обновления ссылки (без секретов-подписей).
    extra: dict[str, Any] = field(default_factory=dict)
    # Фабрика преобразования для зашифрованных источников: offset -> transform.
    transform_factory: Callable[[int], StreamTransform] | None = None
    # Специализированная проверка содержимого провайдера (например, MAC MEGA).
    content_verifier: Callable[[Any], bool] | None = None
    max_connections: int | None = None


@dataclass(slots=True)
class ArchiveOption:
    """Штатная возможность получить папку одним архивом."""

    file: RemoteFile
    resumable: bool = False
    prepare_seconds: float | None = None


@dataclass(slots=True)
class ResolvedLink:
    source_url: str
    provider: str
    provider_title: str
    kind: LinkKind
    title: str
    total_size: int | None = None
    file_count: int | None = None
    files: list[RemoteFile] = field(default_factory=list)
    # Для больших папок список можно получать постепенно.
    file_stream: Callable[[], AsyncIterator[RemoteFile]] | None = None
    archive: ArchiveOption | None = None
    archive_only: bool = False
    warnings: list[str] = field(default_factory=list)


RefreshFn = Callable[[RemoteFile], Awaitable[DirectLink]]


@dataclass(slots=True)
class ProgressSnapshot:
    job_id: str
    title: str
    status: JobStatus
    downloaded: int
    total: int | None
    speed: float  # байт/с, сглаженная
    avg_speed: float
    peak_speed: float
    eta: float | None
    files_done: int
    files_total: int | None
    connections: int
    segments: int
    engine: str
    provider: str
    retries: int
    current_file: str = ""
    message: str = ""
