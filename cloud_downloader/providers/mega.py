"""MEGA — публичные ссылки с ключом в адресе. Данные зашифрованы (AES-128-CTR), расшифровка — локально.

Протокол описан в открытом SDK MEGA (github.com/meganz/sdk) и в открытых клиентах (megatools, rclone):
* POST https://g.api.mega.co.nz/cs  [{"a":"g","g":1,"p":<handle>}] → {"s": размер, "at": атрибуты, "g": URL};
* папка: [{"a":"f","c":1,"ca":1,"r":1}] с параметром `n=<handle папки>` → список узлов;
  файл из папки: [{"a":"g","g":1,"n":<узел>}] с тем же `n`;
* ключ файла (8 слов): ключ AES = k[0..3] xor k[4..7], nonce = k[4..5], meta-MAC = k[6..7].
Скачанный поток расшифровывается на лету по смещению сегмента (CTR допускает произвольное смещение),
поэтому многопоточная загрузка и докачка работают. После загрузки проверяется MAC MEGA (CBC-MAC
по чанкам) — это настоящая проверка содержимого.

Ограничение: анонимная квота трафика MEGA (HTTP 509 / ошибка -17) — сообщаем понятно и ставим паузу.
"""

from __future__ import annotations

import base64
import json
import re
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..core.errors import (
    AccessDenied,
    InvalidLink,
    NotFound,
    ProviderFormatChanged,
    QuotaExceeded,
    TransientNetworkError,
)
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

API = "https://g.api.mega.co.nz/cs"

ERRORS = {
    -2: "EARGS", -3: "EAGAIN", -4: "ERATELIMIT", -9: "ENOENT", -11: "EACCESS", -16: "EBLOCKED",
    -17: "EOVERQUOTA", -18: "ETEMPUNAVAIL",
}


# ----------------------------------------------------------------------------- криптография
def b64d(s: str) -> bytes:
    s = s.replace("-", "+").replace("_", "/").replace(",", "")
    return base64.b64decode(s + "=" * (-len(s) % 4))


def a32(b: bytes) -> tuple[int, ...]:
    if len(b) % 4:
        b += b"\0" * (4 - len(b) % 4)
    return struct.unpack(f">{len(b) // 4}I", b)


def to_bytes(words: tuple[int, ...] | list[int]) -> bytes:
    return struct.pack(f">{len(words)}I", *words)


def aes_ecb_decrypt(key: bytes, data: bytes) -> bytes:
    d = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305 — так устроен протокол MEGA
    return d.update(data) + d.finalize()


def aes_ecb_encrypt(key: bytes, data: bytes) -> bytes:
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305
    return e.update(data) + e.finalize()


def split_file_key(k: tuple[int, ...]) -> tuple[bytes, tuple[int, int], tuple[int, int]]:
    if len(k) != 8:
        raise InvalidLink("bad MEGA file key")
    key = to_bytes([k[0] ^ k[4], k[1] ^ k[5], k[2] ^ k[6], k[3] ^ k[7]])
    return key, (k[4], k[5]), (k[6], k[7])


def decrypt_attr(enc: str, key: bytes) -> dict:
    raw = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).decryptor().update(b64d(enc))
    raw = raw.rstrip(b"\0")
    if not raw.startswith(b"MEGA{"):
        raise AccessDenied("bad MEGA key", user_message="Неверный ключ в ссылке MEGA: файл не расшифровать. "
                           "Скопируйте ссылку целиком, вместе с частью после «#».")
    return json.loads(raw[4:].decode("utf-8", "replace"))


class CtrTransform:
    """Расшифровка AES-CTR с произвольного смещения."""

    def __init__(self, key: bytes, nonce: tuple[int, int], offset: int) -> None:
        counter = struct.pack(">IIQ", nonce[0], nonce[1], offset // 16)
        self._d = Cipher(algorithms.AES(key), modes.CTR(counter)).decryptor()
        skip = offset % 16
        if skip:
            self._d.update(b"\0" * skip)

    def update(self, data: bytes) -> bytes:
        return self._d.update(data)


def chunk_bounds(size: int) -> list[tuple[int, int]]:
    out, pos, step = [], 0, 1
    while pos < size:
        ln = min(step * 128 * 1024, 1024 * 1024)
        out.append((pos, min(size, pos + ln)))
        pos += ln
        if step < 8:
            step += 1
    return out


def mega_mac(path: Path, key: bytes, nonce: tuple[int, int]) -> tuple[int, int]:
    """Condensed MAC MEGA по расшифрованному файлу."""
    size = path.stat().st_size
    iv = to_bytes([nonce[0], nonce[1], nonce[0], nonce[1]])
    file_mac = b"\0" * 16
    ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305
    with open(path, "rb") as f:
        for a, b in chunk_bounds(size):
            data = f.read(b - a)
            if len(data) % 16:
                data += b"\0" * (16 - len(data) % 16)
            enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor().update(data)
            chunk_mac = enc[-16:]
            file_mac = ecb.update(bytes(x ^ y for x, y in zip(file_mac, chunk_mac, strict=True)))
    m = a32(file_mac)
    return m[0] ^ m[1], m[2] ^ m[3]


# ----------------------------------------------------------------------------- ссылки
def parse_mega_url(url: str) -> tuple[str, str, str, str | None]:
    """→ (вид 'file'|'folder', handle, ключ, вложенный узел или None)."""
    u = url.strip()
    p = urlsplit(u)
    frag = p.fragment
    m = re.match(r"^/(file|folder)/([A-Za-z0-9_-]+)$", p.path)
    if m and frag:
        key, _, rest = frag.partition("/")
        sub = None
        sm = re.match(r"^(?:file|folder)/([A-Za-z0-9_-]+)", rest)
        if sm:
            sub = sm.group(1)
        return m.group(1), m.group(2), key, sub
    m = re.match(r"^(F?)!([A-Za-z0-9_-]+)!([A-Za-z0-9_,-]+)", frag)
    if m:
        return ("folder" if m.group(1) else "file"), m.group(2), m.group(3), None
    raise InvalidLink("mega link without key")


@register
class MegaProvider(Provider):
    id = "mega"
    title = "MEGA"
    badge = "M"
    color = "#D9272E"
    priority = 10

    def __init__(self, session) -> None:
        super().__init__(session)
        self._seq = 0

    @classmethod
    def can_handle(cls, url: str) -> bool:
        host = (urlsplit(url.strip()).hostname or "").lower()
        return host in ("mega.nz", "mega.co.nz", "www.mega.nz", "www.mega.co.nz")

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, range_requests=True, checksums=("mega-mac",),
                            max_connections=6, notes="Шифрование AES-CTR, проверка MAC; анонимная квота трафика")

    async def _call(self, payload: dict, folder: str | None = None) -> dict | list:
        self._seq += 1
        params = {"id": str(self._seq)}
        if folder:
            params["n"] = folder
        for attempt in range(5):
            res = await self.get_json(API, method="POST", params=params, data=json.dumps([payload]),
                                      headers={"Content-Type": "application/json"})
            if isinstance(res, int):
                res = [res]
            item = res[0] if isinstance(res, list) and res else res
            if isinstance(item, int) and item < 0:
                code = ERRORS.get(item, str(item))
                if item in (-3, -4, -18) and attempt < 4:
                    import asyncio

                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                if item == -9:
                    raise NotFound(code)
                if item == -17:
                    raise QuotaExceeded(code, user_message="Исчерпана бесплатная квота трафика MEGA для вашего "
                                        "IP-адреса. Загрузка продолжится, когда квота восстановится.")
                if item in (-11, -16):
                    raise AccessDenied(code, user_message="Файл MEGA недоступен: удалён по жалобе или закрыт.")
                raise TransientNetworkError(code)
            return item
        raise TransientNetworkError("mega EAGAIN")

    def _remote(self, name: str, rel: str, size: int, k: tuple[int, ...], extra: dict) -> RemoteFile:
        key, nonce, meta = split_file_key(k)

        def verify(path: Path, key=key, nonce=nonce, meta=meta) -> bool:
            return mega_mac(path, key, nonce) == meta

        return RemoteFile(name=name, rel_path=rel, size=size, remote_id=extra.get("h") or extra.get("n", ""),
                          checksums={"mega-mac": f"{meta[0]:08x}{meta[1]:08x}"}, extra=extra, max_connections=6,
                          transform_factory=lambda off, key=key, nonce=nonce: CtrTransform(key, nonce, off),
                          content_verifier=verify)

    async def get_metadata(self, url: str) -> ResolvedLink:
        kind, handle, key_s, sub = parse_mega_url(url)
        if kind == "file":
            k = a32(b64d(key_s))
            key, _nonce, _meta = split_file_key(k)
            d = await self._call({"a": "g", "p": handle, "g": 1, "ssl": 2})
            attrs = decrypt_attr(d["at"], key)
            name = sanitize_name(attrs.get("n") or handle)
            f = self._remote(name, name, int(d["s"]), k, {"h": handle, "k": key_s})
            f.link = DirectLink(d["g"])
            return self._resolved(url, LinkKind.FILE, name, total_size=f.size, file_count=1, files=[f])
        nodes, root_name = await self._folder(handle, key_s)
        files = self._folder_files(nodes, handle, key_s, sub)
        title = root_name if not sub else (files[0].name if len(files) == 1 else root_name)
        total = sum(f.size or 0 for f in files)
        res = self._resolved(url, LinkKind.FOLDER if len(files) != 1 or not sub else LinkKind.FILE,
                             sanitize_name(title), total_size=total, file_count=len(files), files=files)
        return res

    async def _folder(self, handle: str, key_s: str) -> tuple[list[dict], str]:
        master = to_bytes(a32(b64d(key_s))[:4])
        d = await self._call({"a": "f", "c": 1, "ca": 1, "r": 1}, folder=handle)
        nodes = []
        root_name = handle
        for n in d.get("f", []):
            ks = n.get("k", "")
            if ":" not in ks:
                continue
            enc = b64d(ks.split(":", 1)[1])
            try:
                raw = aes_ecb_decrypt(master, enc)
            except ValueError:
                continue
            k = a32(raw)
            node_key = to_bytes(k[:4]) if n.get("t") == 1 else split_file_key(k)[0]
            try:
                attrs = decrypt_attr(n["a"], node_key)
            except (AccessDenied, ValueError, KeyError):
                continue
            n = dict(n, _k=k, _name=sanitize_name(attrs.get("n") or n["h"]))
            nodes.append(n)
        parents = {n["h"] for n in nodes}
        for n in nodes:
            if n.get("t") == 1 and n.get("p") not in parents:
                root_name = n["_name"]
        if not nodes:
            raise ProviderFormatChanged("empty or undecryptable mega folder")
        return nodes, root_name

    def _folder_files(self, nodes: list[dict], folder: str, key_s: str, sub: str | None) -> list[RemoteFile]:
        by_h = {n["h"]: n for n in nodes}
        roots = [n for n in nodes if n.get("p") not in by_h]
        start = by_h.get(sub) if sub else (roots[0] if len(roots) == 1 else None)

        def rel_path(n: dict) -> str:
            parts = [n["_name"]]
            cur = by_h.get(n.get("p"))
            while cur is not None and cur is not start:
                parts.append(cur["_name"])
                cur = by_h.get(cur.get("p"))
            return "/".join(reversed(parts))

        def under(n: dict) -> bool:
            if start is None:
                return True
            if n is start:
                return start.get("t") == 0
            cur = by_h.get(n.get("p"))
            while cur is not None:
                if cur is start:
                    return True
                cur = by_h.get(cur.get("p"))
            return False

        out = []
        for n in nodes:
            if n.get("t") == 0 and under(n):
                out.append(self._remote(n["_name"], rel_path(n), int(n.get("s", 0)), n["_k"],
                                        {"n": n["h"], "folder": folder, "fk": key_s}))
        return out

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        meta = await self.get_metadata(url)
        for f in meta.files:
            yield f

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        if "h" in file.extra:
            d = await self._call({"a": "g", "p": file.extra["h"], "g": 1, "ssl": 2})
        else:
            d = await self._call({"a": "g", "n": file.extra["n"], "g": 1, "ssl": 2}, folder=file.extra["folder"])
        if not d.get("g"):
            raise AccessDenied("no download url")
        return DirectLink(d["g"])
