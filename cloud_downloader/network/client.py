"""HTTP-клиент: пул соединений, keep-alive, кэш DNS, проверка TLS, безопасные редиректы."""

from __future__ import annotations

import asyncio
import email.utils
import ssl
import time
from urllib.parse import urlsplit

import aiohttp

from ..app.constants import USER_AGENT
from ..core.errors import (
    AccessDenied,
    InvalidLink,
    LinkExpired,
    NoInternet,
    NotFound,
    QuotaExceeded,
    RateLimited,
    TransientNetworkError,
)

ALLOWED_SCHEMES = {"http", "https"}


def validate_url(url: str) -> str:
    url = url.strip()
    try:
        p = urlsplit(url)
    except ValueError as e:
        raise InvalidLink(str(e)) from e
    if p.scheme.lower() not in ALLOWED_SCHEMES or not p.hostname:
        raise InvalidLink(f"bad scheme/host: {p.scheme}")
    if any(c in url for c in "\r\n\t"):
        raise InvalidLink("control characters in url")
    return url


def make_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    try:  # системное хранилище Windows, если доступно (корпоративные сертификаты)
        import truststore  # type: ignore[import-not-found]

        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001, S110 — truststore необязателен
        pass
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def make_session(*, limit: int = 128, limit_per_host: int = 32, timeout_s: float = 30,
                 proxy: str = "", cookies: bool = True) -> aiohttp.ClientSession:
    """Одна сессия на приложение: переиспользование TCP/TLS-соединений и DNS-кэш (TTL 5 минут)."""
    connector = aiohttp.TCPConnector(
        limit=limit,
        limit_per_host=limit_per_host,
        ttl_dns_cache=300,
        ssl=make_ssl_context(),
        keepalive_timeout=60,
    )
    timeout = aiohttp.ClientTimeout(total=None, connect=timeout_s, sock_connect=timeout_s, sock_read=timeout_s)
    return aiohttp.ClientSession(
        connector=connector,
        timeout=timeout,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ru,en;q=0.8"},
        cookie_jar=aiohttp.CookieJar() if cookies else aiohttp.DummyCookieJar(),
        trust_env=not proxy,
        auto_decompress=False,  # байты файла должны совпадать с источником
        read_bufsize=2 * 1024 * 1024,
        max_line_size=16384,
        max_field_size=16384,
    )


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def raise_for_status(status: int, headers: object, url: str = "") -> None:
    """Превращает HTTP-статус в понятную ошибку загрузчика."""
    if status < 400:
        return
    retry_after = parse_retry_after(getattr(headers, "get", lambda *_: None)("Retry-After"))
    if status in (429, 503):
        raise RateLimited(f"HTTP {status}", retry_after=retry_after)
    if status == 509:
        raise QuotaExceeded(f"HTTP {status}")
    if status in (401, 403, 410):
        raise LinkExpired(f"HTTP {status}")
    if status == 404:
        raise NotFound(f"HTTP {status}")
    if status == 451:
        raise AccessDenied(f"HTTP {status}")
    if status >= 500:
        raise TransientNetworkError(f"HTTP {status}")
    raise AccessDenied(f"HTTP {status}")


def map_network_error(exc: BaseException) -> Exception:
    """aiohttp/OS-ошибки → ошибки загрузчика."""
    if isinstance(exc, aiohttp.ClientConnectorDNSError | aiohttp.ClientConnectorError):
        os_err = getattr(exc, "os_error", None)
        if isinstance(exc, aiohttp.ClientConnectorDNSError) or (os_err and getattr(os_err, "errno", 0) in (11001, 11002, -2, -3)):
            return NoInternet(str(exc))
        return TransientNetworkError(str(exc))
    if isinstance(exc, aiohttp.ClientConnectorCertificateError | aiohttp.ClientSSLError):
        return AccessDenied("TLS certificate verification failed", user_message="Не удалось проверить сертификат сервера (TLS). Загрузка остановлена ради безопасности.")
    if isinstance(exc, asyncio.TimeoutError | aiohttp.ServerTimeoutError):
        return TransientNetworkError("timeout")
    if isinstance(exc, aiohttp.ClientPayloadError | aiohttp.ServerDisconnectedError | aiohttp.ClientOSError
                  | ConnectionResetError | aiohttp.ClientConnectionError):
        return TransientNetworkError(str(exc) or type(exc).__name__)
    return exc if isinstance(exc, Exception) else TransientNetworkError(repr(exc))

