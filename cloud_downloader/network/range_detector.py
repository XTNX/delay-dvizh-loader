"""Проверка поддержки Range реальным запросом и разбор заголовков ответа."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import aiohttp

from .client import map_network_error, raise_for_status

_CR = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)


@dataclass(slots=True)
class ProbeResult:
    final_url: str
    status: int
    size: int | None
    range_ok: bool
    etag: str
    last_modified: str
    filename: str
    content_type: str


def parse_content_range(value: str | None) -> tuple[int, int, int | None] | None:
    if not value:
        return None
    m = _CR.match(value.strip())
    if not m:
        return None
    total = None if m.group(3) == "*" else int(m.group(3))
    return int(m.group(1)), int(m.group(2)), total


def filename_from_disposition(value: str | None) -> str:
    if not value:
        return ""
    m = re.search(r"filename\*\s*=\s*([^']*)'[^']*'([^;]+)", value, re.I)
    if m:
        try:
            return unquote(m.group(2).strip().strip('"'), encoding=m.group(1) or "utf-8")
        except LookupError:
            return unquote(m.group(2).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"((?:[^"\\]|\\.)*)"', value, re.I) or re.search(r"filename\s*=\s*([^;]+)", value, re.I)
    if m:
        raw = m.group(1).strip()
        try:  # серверы часто отдают UTF-8 байты как latin-1
            return raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return raw
    return ""


def filename_from_url(url: str) -> str:
    path = urlsplit(url).path
    return unquote(path.rsplit("/", 1)[-1]) if path else ""


def headers_info(resp: aiohttp.ClientResponse) -> ProbeResult:
    cr = parse_content_range(resp.headers.get("Content-Range"))
    size: int | None
    range_ok = False
    if resp.status == 206 and cr:
        size = cr[2]
        range_ok = cr[0] == 0 and size is not None
    else:
        cl = resp.headers.get("Content-Length")
        size = int(cl) if cl and cl.isdigit() and not resp.headers.get("Content-Encoding") else None
    etag = resp.headers.get("ETag", "")
    return ProbeResult(
        final_url=str(resp.url),
        status=resp.status,
        size=size,
        range_ok=range_ok,
        etag=etag,
        last_modified=resp.headers.get("Last-Modified", ""),
        filename=filename_from_disposition(resp.headers.get("Content-Disposition")) or filename_from_url(str(resp.url)),
        content_type=resp.headers.get("Content-Type", ""),
    )


async def probe(session: aiohttp.ClientSession, url: str, headers: dict[str, str] | None = None) -> ProbeResult:
    """GET с Range: bytes=0-0. Поддержка подтверждается только ответом 206 с валидным Content-Range."""
    h = dict(headers or {})
    h["Range"] = "bytes=0-0"
    h.setdefault("Accept-Encoding", "identity")
    try:
        async with session.get(url, headers=h, allow_redirects=True, max_redirects=10) as resp:
            raise_for_status(resp.status, resp.headers, url)
            info = headers_info(resp)
            if resp.status == 206:
                cr = parse_content_range(resp.headers.get("Content-Range"))
                info.range_ok = bool(cr and cr[0] == 0 and cr[1] == 0 and cr[2] is not None)
            return info
    except aiohttp.ClientError as e:
        raise map_network_error(e) from e
    except TimeoutError as e:
        raise map_network_error(e) from e
