"""Поиск ссылок в тексте (вставка, буфер обмена, TXT, перетаскивание)."""

from __future__ import annotations

import re

_URL = re.compile(r"(?:https?://|(?:www\.)?(?:disk\.yandex|yadi\.sk|drive\.google|1drv\.ms|mega\.nz|cloud\.mail\.ru))"
                  r"[^\s<>\"'«»]+", re.I)

CLOUD_HOSTS = ("disk.yandex", "yadi.sk", "drive.google", "docs.google", "dropbox.com", "1drv.ms", "onedrive.live",
               "sharepoint.com", "cloud.mail.ru", "mega.nz", "mega.co.nz", "icloud.com", "pixeldrain.com")


def extract_links(text: str) -> list[str]:
    out: list[str] = []
    for m in _URL.finditer(text or ""):
        u = m.group(0).rstrip(".,;)]}")
        if not u.lower().startswith("http"):
            u = "https://" + u
        if u not in out:
            out.append(u)
    return out


def looks_like_cloud(url: str) -> bool:
    low = url.lower()
    return any(h in low for h in CLOUD_HOSTS)
