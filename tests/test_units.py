from __future__ import annotations

import os
import struct
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from cloud_downloader.core.errors import NoWritePermission
from cloud_downloader.core.speed_optimizer import SpeedOptimizer, initial_connections
from cloud_downloader.engines.segment_manager import SegmentManager
from cloud_downloader.providers import mega
from cloud_downloader.providers.dropbox import is_folder, with_dl1
from cloud_downloader.providers.google_drive import parse_drive_url
from cloud_downloader.providers.mailru import weblink_of
from cloud_downloader.providers.registry import find_provider, load_all
from cloud_downloader.services.credentials import mask_url, protect, unprotect
from cloud_downloader.storage.file_manager import safe_join, sanitize_name, sanitize_rel_path, unique_path

load_all()


@pytest.mark.parametrize(("url", "pid"), [
    ("https://disk.yandex.ru/d/AbCdEf123", "yandex"),
    ("https://yadi.sk/d/AbCdEf123", "yandex"),
    ("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing", "gdrive"),
    ("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOp", "gdrive"),
    ("https://docs.google.com/document/d/1AbCdEfGhIjKlMnOp/edit", "gdrive"),
    ("https://www.dropbox.com/scl/fi/abc/file.zip?rlkey=x&dl=0", "dropbox"),
    ("https://1drv.ms/u/s!AbCdEf", "onedrive"),
    ("https://cloud.mail.ru/public/AbCd/EfGh", "mailru"),
    ("https://mega.nz/file/AbCdEfGh#KeyKeyKey", "mega"),
    ("https://www.icloud.com/iclouddrive/0aBcDeFgHiJkLmNoP#file", "icloud"),
    ("https://pixeldrain.com/u/AbCd1234", "pixeldrain"),
    ("https://cloud.example.org/s/AbCdEf12345", "nextcloud"),
    ("https://example.com/file.iso", "http"),
])
def test_provider_detection(url, pid):
    assert find_provider(url).id == pid


def test_drive_parsing():
    assert parse_drive_url("https://drive.google.com/open?id=1AbCdEfGhIjK") == ("file", "1AbCdEfGhIjK", "")
    kind, fid, rk = parse_drive_url("https://drive.google.com/drive/u/0/folders/1AbCdEfGhIjK?resourcekey=0-xyz")
    assert (kind, fid, rk) == ("folder", "1AbCdEfGhIjK", "0-xyz")


def test_dropbox_dl1():
    u = with_dl1("https://www.dropbox.com/scl/fi/abc/a.mp4?rlkey=k&dl=0")
    assert "dl=1" in u and "rlkey=k" in u and "dl=0" not in u
    assert is_folder("https://www.dropbox.com/scl/fo/abc/xyz?rlkey=k")


def test_mailru_weblink():
    assert weblink_of("https://cloud.mail.ru/public/AbCd/EfGh/") == "AbCd/EfGh"


def test_mega_url_forms():
    assert mega.parse_mega_url("https://mega.nz/file/H1#K1") == ("file", "H1", "K1", None)
    assert mega.parse_mega_url("https://mega.nz/folder/F1#K2/file/N1") == ("folder", "F1", "K2", "N1")
    assert mega.parse_mega_url("https://mega.nz/#!H2!K3") == ("file", "H2", "K3", None)
    assert mega.parse_mega_url("https://mega.nz/#F!F2!K4") == ("folder", "F2", "K4", None)


def _mega_encrypt(plain: bytes, k: tuple[int, ...]) -> bytes:
    key, nonce, _ = mega.split_file_key(k)
    c = Cipher(algorithms.AES(key), modes.CTR(struct.pack(">IIQ", nonce[0], nonce[1], 0))).encryptor()
    return c.update(plain)


def test_mega_ctr_any_offset_and_mac(tmp_path: Path):
    words = struct.unpack(">8I", os.urandom(32))
    key, nonce, _ = mega.split_file_key(words)
    plain = os.urandom(3 * 1024 * 1024 + 777)
    enc = _mega_encrypt(plain, words)
    # Расшифровка «сегментами» с невыровненных смещений.
    out = bytearray()
    for a, b in [(0, 1000), (1000, 1_048_581), (1_048_581, len(enc))]:
        t = mega.CtrTransform(key, nonce, a)
        out += t.update(enc[a:b])
    assert bytes(out) == plain
    # MAC: считаем «эталон» и проверяем совпадение и несовпадение.
    p = tmp_path / "x.bin"
    p.write_bytes(plain)
    mac = mega.mega_mac(p, key, nonce)
    good = (*words[:6], *mac)
    key2, nonce2, meta2 = mega.split_file_key(good)
    assert meta2 == mac
    p.write_bytes(plain[:-1] + bytes([plain[-1] ^ 1]))
    assert mega.mega_mac(p, key, nonce) != mac


def test_mega_attr_roundtrip():
    key = os.urandom(16)
    raw = b'MEGA{"n":"\xd1\x84\xd0\xb0\xd0\xb9\xd0\xbb.txt"}'
    raw += b"\0" * (-len(raw) % 16)
    enc = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).encryptor().update(raw)
    import base64

    s = base64.urlsafe_b64encode(enc).decode().rstrip("=")
    assert mega.decrypt_attr(s, key)["n"] == "файл.txt"


@pytest.mark.parametrize(("raw", "expected"), [
    ("CON", "_CON"), ("con.txt", "_con.txt"), ("a<b>c?.txt", "a_b_c_.txt"), ("name. ", "name"),
    ("", "file"), ("..", "file"), ("LPT1.log", "_LPT1.log"),
])
def test_sanitize(raw, expected):
    assert sanitize_name(raw) == expected


def test_long_name_keeps_extension():
    n = sanitize_name("а" * 400 + ".mkv")
    assert n.endswith(".mkv") and len(n) <= 200


def test_path_traversal(tmp_path: Path):
    assert sanitize_rel_path("../../etc/passwd") == "etc/passwd"
    assert safe_join(tmp_path, "a/../../b").is_relative_to(tmp_path.resolve())
    # Абсолютные пути Windows и UNC остаются внутри выбранной папки.
    for evil in ("C:\\Windows\\system32\\x.dll", "\\\\server\\share\\x", "/abs/x"):
        assert safe_join(tmp_path, evil).is_relative_to(tmp_path.resolve())
    with pytest.raises(NoWritePermission):
        from cloud_downloader.storage import file_manager as fm

        orig = fm.sanitize_rel_path
        fm.sanitize_rel_path = lambda r: r  # без очистки «..» защита safe_join всё равно срабатывает
        try:
            fm.safe_join(tmp_path, "../outside.txt")
        finally:
            fm.sanitize_rel_path = orig


def test_unique_path(tmp_path: Path):
    p = tmp_path / "a.txt"
    p.write_text("1")
    assert unique_path(p).name == "a (2).txt"


def test_segments_split_and_state():
    sm = SegmentManager(100 * 1024 * 1024, min_split=1024 * 1024)
    a = sm.acquire()
    b = sm.acquire()  # кража половины у активного
    assert a and b and a.end + 1 == b.start
    a.pos = a.fetch = a.end + 1
    st = sm.to_state()
    sm2 = SegmentManager(100 * 1024 * 1024, 1024 * 1024, st)
    assert sm2.written == sm.written
    assert SegmentManager(10, 1, [[0, 3, 0], [5, 9, 5]]).segments[0].end == 9  # дыра → состояние сброшено


def test_optimizer_backs_off_on_429():
    opt = SpeedOptimizer(current=8, max_conn=16)
    assert opt.throttled(5) == 4
    assert initial_connections(5 * 1024 * 1024) == 1
    assert initial_connections(5 * 1024**3) >= 8


def _drive(opt, speed_of, seconds, monkeypatch, step=0.5):
    """Прогоняет оптимизатор по «виртуальному времени»: speed_of(n) — скорость при n соединениях."""
    import cloud_downloader.core.speed_optimizer as so

    clock = [0.0]
    monkeypatch.setattr(so.time, "monotonic", lambda: clock[0])
    opt._last_eval = 0.0
    total = 0.0
    while clock[0] < seconds:
        clock[0] += step
        total += speed_of(opt.current) * step
        opt.evaluate(int(total), active=opt.current)
    return opt.current


def test_optimizer_ramps_fast_when_server_limits_each_connection(monkeypatch):
    opt = SpeedOptimizer(current=4, max_conn=16)
    # 4 МБ/с на соединение, канал до 200 МБ/с: каждое соединение окупается.
    n = _drive(opt, lambda c: 4 * 1024**2 * c, 3.0, monkeypatch)
    assert n == 16  # 4 → 8 → 16 за ~2 секунды, а не за десятки


def test_optimizer_does_not_ramp_when_link_is_saturated(monkeypatch):
    opt = SpeedOptimizer(current=4, max_conn=16)
    # Скорость упирается в канал: больше соединений ничего не даёт.
    n = _drive(opt, lambda c: 100 * 1024**2, 20.0, monkeypatch)
    assert n <= 8 and not opt.warmup


def test_secrets_masked_and_protected():
    url = "https://s3.example.com/b/k?X-Amz-Signature=abc&X-Amz-Expires=60&name=1#secretkey"
    m = mask_url(url)
    assert "abc" not in m and "secretkey" not in m and "name=1" in m
    assert unprotect(protect("https://mega.nz/file/x#KEY")) == "https://mega.nz/file/x#KEY"
