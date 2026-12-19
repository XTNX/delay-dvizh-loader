"""Google Drive — штатное анонимное скачивание по публичной ссылке (тот же путь, что у браузера и gdown).

* Файл: https://drive.usercontent.google.com/download?id=ID&export=download&confirm=t
  Для больших файлов Google показывает страницу «не удалось проверить на вирусы» с формой; её
  скрытые поля (id, export, confirm, uuid, at) отправляются повторно — как кнопка «Всё равно скачать».
* Папка: https://drive.google.com/embeddedfolderview?id=ID — HTML-список без ограничения в 50 файлов
  (так делает gdown ≥ 6.1). Размеры в списке не указаны.
* Google Документы/Таблицы/Презентации экспортируются в DOCX/XLSX/PPTX.

Ограничения: публичный API без ключа недоступен; при большом трафике Google отвечает
«превышена квота» — показываем понятное сообщение. Это неофициальные страницы, формат может меняться.
"""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from ..core.errors import AccessDenied, DownloadError, NotFound, ProviderFormatChanged, QuotaExceeded
from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..network.client import map_network_error, raise_for_status
from ..network.range_detector import filename_from_disposition, parse_content_range
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register

DL = "https://drive.usercontent.google.com/download"
_ID = r"([A-Za-z0-9_-]{10,})"
_EXPORT = {
    "document": ("docx", "https://docs.google.com/document/d/{id}/export?format=docx"),
    "spreadsheets": ("xlsx", "https://docs.google.com/spreadsheets/d/{id}/export?format=xlsx"),
    "presentation": ("pptx", "https://docs.google.com/presentation/d/{id}/export/pptx"),
    "drawings": ("pdf", "https://docs.google.com/drawings/d/{id}/export/pdf"),
}


def parse_drive_url(url: str) -> tuple[str, str, str]:
    """→ (вид, id, resourcekey). Вид: file | folder | document | spreadsheets | presentation | drawings."""
    p = urlsplit(url.strip())
    q = parse_qs(p.query)
    rk = (q.get("resourcekey") or [""])[0]
    path = p.path
    m = re.search(r"/drive/(?:u/\d+/)?folders/" + _ID, path)
    if m:
        return "folder", m.group(1), rk
    m = re.search(r"/(document|spreadsheets|presentation|drawings)/d/" + _ID, path)
    if m:
        return m.group(1), m.group(2), rk
    m = re.search(r"/file/d/" + _ID, path)
    if m:
        return "file", m.group(1), rk
    if "id" in q and re.fullmatch(_ID, q["id"][0]):
        kind = "folder" if "embeddedfolderview" in path else "file"
        return kind, q["id"][0], rk
    raise ValueError("no drive id")


@register
class GoogleDriveProvider(Provider):
    id = "gdrive"
    title = "Google Диск"
    badge = "G"
    color = "#1FA463"
    priority = 10

    @classmethod
    def can_handle(cls, url: str) -> bool:
        host = (urlsplit(url.strip()).hostname or "").lower()
        if host not in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
            return False
        try:
            parse_drive_url(url)
            return True
        except ValueError:
            return False

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, archive_folders=False, range_requests=True,
                            checksums=(), max_connections=8,
                            notes="Скачивание через страницу подтверждения; без API-ключа контрольных сумм нет")

    # ------------------------------------------------------------------ файл
    async def _confirm_link(self, file_id: str, rk: str) -> tuple[DirectLink, str, int | None]:
        """Проходит страницу подтверждения и возвращает (ссылка, имя, размер)."""
        params = {"id": file_id, "export": "download", "confirm": "t"}
        if rk:
            params["resourcekey"] = rk
        url = DL + "?" + urlencode(params)
        for _ in range(3):
            try:
                async with self.session.get(url, headers={"Range": "bytes=0-0"}, allow_redirects=True,
                                            auto_decompress=True) as resp:
                    if resp.status == 404:
                        raise NotFound("drive 404")
                    if resp.status in (401, 403):
                        raise AccessDenied("drive 403", user_message="Файл Google Диска закрыт: владелец не открыл "
                                           "доступ по ссылке. Попросите включить «Все, у кого есть ссылка».")
                    raise_for_status(resp.status, resp.headers, url)
                    ctype = resp.headers.get("Content-Type", "")
                    disp = resp.headers.get("Content-Disposition", "")
                    if disp or "text/html" not in ctype:
                        name = filename_from_disposition(disp) or file_id
                        cr = parse_content_range(resp.headers.get("Content-Range"))
                        size = cr[2] if cr else None
                        if size is None and resp.headers.get("Content-Length", "").isdigit():
                            size = int(resp.headers["Content-Length"])
                        return DirectLink(str(resp.url)), name, size
                    page = await resp.text(errors="replace")
            except DownloadError:
                raise
            except (aiohttp.ClientError, TimeoutError) as e:
                raise map_network_error(e) from e
            if "Quota exceeded" in page or "quota" in page.lower() and "exceeded" in page.lower():
                raise QuotaExceeded("drive quota", user_message="Google ограничил скачивание этого файла: "
                                    "слишком много загрузок за сутки. Попробуйте позже.")
            form = re.search(r'<form[^>]+id="download-form"[^>]+action="([^"]+)"', page)
            if not form:
                if "ServiceLogin" in page or "accounts.google.com" in page:
                    raise AccessDenied("login page", user_message="Google Диск требует вход: файл не открыт по ссылке.")
                raise ProviderFormatChanged("drive confirm page without form")
            fields = dict(re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', page))
            url = html.unescape(form.group(1)) + "?" + urlencode({k: html.unescape(v) for k, v in fields.items()})
        raise ProviderFormatChanged("drive confirm loop")

    async def get_metadata(self, url: str) -> ResolvedLink:
        kind, fid, rk = parse_drive_url(url)
        if kind == "folder":
            title, _ = await self._folder_page(fid, rk)
            return self._resolved(url, LinkKind.FOLDER, sanitize_name(title or "Google Drive"))
        if kind in _EXPORT:
            ext, tpl = _EXPORT[kind]
            link = DirectLink(tpl.format(id=fid))
            f = RemoteFile(name=f"{fid}.{ext}", rel_path=f"{fid}.{ext}", remote_id=fid, link=None,
                           extra={"export": tpl.format(id=fid)}, max_connections=1)
            name = await self._export_name(link.url) or f.name
            f.name = f.rel_path = sanitize_name(name)
            return self._resolved(url, LinkKind.FILE, f.name, file_count=1, files=[f])
        link, name, size = await self._confirm_link(fid, rk)
        name = sanitize_name(name)
        f = RemoteFile(name=name, rel_path=name, size=size, remote_id=fid, link=link,
                       extra={"id": fid, "rk": rk}, max_connections=8)
        return self._resolved(url, LinkKind.FILE, name, total_size=size, file_count=1, files=[f])

    async def _export_name(self, url: str) -> str:
        try:
            async with self.session.get(url, allow_redirects=True) as resp:
                if resp.status in (401, 403, 404):
                    raise AccessDenied("export denied", user_message="Документ Google закрыт для скачивания по ссылке.")
                return filename_from_disposition(resp.headers.get("Content-Disposition"))
        except DownloadError:
            raise
        except (aiohttp.ClientError, TimeoutError) as e:
            raise map_network_error(e) from e

    # ------------------------------------------------------------------ папка
    async def _folder_page(self, fid: str, rk: str) -> tuple[str, list[tuple[str, str, str]]]:
        params = {"id": fid}
        if rk:
            params["resourcekey"] = rk
        page, _ = await self.get_text("https://drive.google.com/embeddedfolderview", params=params)
        title_m = re.search(r"<title>(.*?)</title>", page, re.S)
        title = html.unescape(title_m.group(1).strip()) if title_m else fid
        if "flip-entry" not in page and "flip-entries" not in page:
            if "accounts.google.com" in page:
                raise AccessDenied("folder login", user_message="Папка Google Диска закрыта: доступ только по входу.")
        entries: list[tuple[str, str, str]] = []
        for m in re.finditer(r'<div class="flip-entry" id="entry-([^"]+)".*?<div class="flip-entry-title">(.*?)</div>',
                             page, re.S):
            eid, name = m.group(1), html.unescape(m.group(2)).strip()
            href = re.search(r'href="([^"]+)"', page[m.start(): m.end()])
            link = html.unescape(href.group(1)) if href else ""
            kind = "file"
            if "/folders/" in link:
                kind = "folder"
            else:
                dm = re.search(r"/(document|spreadsheets|presentation|drawings)/d/", link)
                if dm:
                    kind = dm.group(1)
            entries.append((eid, name, kind))
        return title, entries

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        kind, fid, rk = parse_drive_url(url)
        if kind != "folder":
            meta = await self.get_metadata(url)
            for f in meta.files:
                yield f
            return
        stack = [(fid, "")]
        seen: set[str] = set()
        while stack:
            folder_id, rel = stack.pop()
            if folder_id in seen:
                continue
            seen.add(folder_id)
            _, entries = await self._folder_page(folder_id, rk if folder_id == fid else "")
            for eid, name, kind in entries:
                safe = sanitize_name(name)
                if kind == "folder":
                    stack.append((eid, f"{rel}{safe}/"))
                elif kind in _EXPORT:
                    ext, tpl = _EXPORT[kind]
                    yield RemoteFile(name=f"{safe}.{ext}", rel_path=f"{rel}{safe}.{ext}", remote_id=eid,
                                     extra={"export": tpl.format(id=eid)}, max_connections=1)
                else:
                    yield RemoteFile(name=safe, rel_path=f"{rel}{safe}", remote_id=eid,
                                     extra={"id": eid, "rk": ""}, max_connections=8)

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        if "export" in file.extra:
            return DirectLink(file.extra["export"])
        link, _name, size = await self._confirm_link(file.extra["id"], file.extra.get("rk", ""))
        if file.size is None:
            file.size = size
        return link
