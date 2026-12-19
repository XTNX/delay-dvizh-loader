# Как добавить новый сервис

Ядро не знает о конкретных облаках. Новый сервис — это один модуль в `cloud_downloader/providers/`. `registry.load_all()` подключает его автоматически.

```python
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

from ..core.models import Capabilities, DirectLink, LinkKind, RemoteFile, ResolvedLink
from ..storage.file_manager import sanitize_name
from .base import Provider
from .registry import register


@register
class ExampleProvider(Provider):
    id = "example"            # короткий код (пишется в базу)
    title = "Example Cloud"   # для интерфейса
    badge = "Ex"              # 1–2 буквы на круглой метке
    color = "#336699"
    priority = 50             # меньше — проверяется раньше; прямые ссылки — 1000

    @classmethod
    def can_handle(cls, url: str) -> bool:
        return (urlsplit(url).hostname or "") == "example.com"

    def get_capabilities(self) -> Capabilities:
        return Capabilities(anonymous=True, folders=True, range_requests=True, checksums=("sha256",))

    async def get_metadata(self, url: str) -> ResolvedLink:
        d = await self.get_json("https://api.example.com/info", params={"link": url})
        if d["type"] == "file":
            f = self._file(d, d["name"])
            return self._resolved(url, LinkKind.FILE, f.name, total_size=f.size, file_count=1, files=[f])
        return self._resolved(url, LinkKind.FOLDER, sanitize_name(d["name"]))

    async def list_files(self, url: str) -> AsyncIterator[RemoteFile]:
        ...  # yield RemoteFile(...) — rel_path с «/», можно отдавать постепенно

    async def get_download_url(self, file: RemoteFile) -> DirectLink:
        d = await self.get_json("https://api.example.com/download", params={"id": file.extra["id"]})
        return DirectLink(d["url"], headers={})
```

## Правила

1. **Сначала анонимный путь.** Вход в аккаунт — только если без него сервис не отдаёт файл. В этом случае поднимите `AuthRequired` с объяснением для пользователя. Токены хранятся через `services.credentials.save_token` (Windows Credential Manager).
2. **Временные ссылки в `extra` не кладите.** Туда идут только данные, по которым ссылку можно получить заново (id, ключ ресурса). Сама ссылка — в `RemoteFile.link`, движок обновит её через `refresh_download_url` при 401/403/410.
3. **Контрольные суммы** — в `checksums` (`sha256`, `sha1`, `md5`). Особая проверка провайдера — функция `content_verifier(path) -> bool`.
4. **Зашифрованный поток** — `transform_factory(offset)`, объект с методом `update(bytes) -> bytes`. Пример — `mega.py`.
5. **Папка только архивом** — `archive=ArchiveOption(...)` и `archive_only=True`.
6. **Ошибки** — исключения из `core/errors.py` (`NotFound`, `AccessDenied`, `QuotaExceeded`, `ProviderFormatChanged`…). У каждого есть русское сообщение для пользователя.
7. **Тесты:** разбор ссылок — в `tests/test_units.py`; логику с локальным сервером можно проверить, как в `tests/test_manager.py` (`FakeFolderProvider`).
8. **Документация:** добавьте строку в `PROVIDERS.md` со статусом «❓ live», пока адаптер не проверен на настоящих ссылках через `scripts/live_check.py`.
