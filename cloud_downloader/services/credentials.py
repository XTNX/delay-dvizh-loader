"""Защита чувствительных данных.

* `protect` / `unprotect` — шифрование строк ключом учётной записи Windows (DPAPI). Используется для
  исходных ссылок в базе: в публичной ссылке MEGA ключ расшифровки лежит прямо в адресе.
* `mask_url` — маскирование подписей, токенов и ключей в журналах.
* Токены (если сервис всё же требует вход) хранятся в системном хранилище через keyring.
"""

from __future__ import annotations

import base64
import re
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SENSITIVE_KEYS = re.compile(
    r"(sig|signature|token|key|auth|secret|session|expires|x-amz-|x-goog-|tempauth|password|pwd|"
    r"credential|policy|hash|rlkey|authkey|uuid|at|cookie)",
    re.I,
)

_PREFIX = "dpapi:"


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32")
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise OSError(ctypes.get_last_error(), "DPAPI failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def protect(text: str) -> str:
    raw = text.encode("utf-8")
    if sys.platform == "win32":
        try:
            return _PREFIX + base64.b64encode(_dpapi(raw, True)).decode()
        except OSError:
            pass
    return "b64:" + base64.b64encode(raw).decode()


def unprotect(stored: str) -> str:
    if stored.startswith(_PREFIX):
        return _dpapi(base64.b64decode(stored[len(_PREFIX):]), False).decode("utf-8")
    if stored.startswith("b64:"):
        return base64.b64decode(stored[4:]).decode("utf-8")
    return stored


def mask_url(url: str) -> str:
    """https://host/path?sig=abc#key → https://host/path?sig=***#***"""
    try:
        p = urlsplit(url)
    except ValueError:
        return "<url>"
    q = [(k, "***" if _SENSITIVE_KEYS.search(k) else v) for k, v in parse_qsl(p.query, keep_blank_values=True)]
    netloc = p.netloc.rsplit("@", 1)[-1]
    path = p.path
    if len(path) > 80:
        path = path[:60] + "…"
    return urlunsplit((p.scheme, netloc, path, urlencode(q, safe="*"), "***" if p.fragment else ""))


def mask_text(text: str) -> str:
    return re.sub(r"https?://[^\s'\"<>]+", lambda m: mask_url(m.group(0)), text)


SERVICE = "DelayDvizhLoader"


def save_token(provider: str, token: str) -> None:
    import keyring

    keyring.set_password(SERVICE, provider, token)


def load_token(provider: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(SERVICE, provider)
    except Exception:  # noqa: BLE001
        return None
