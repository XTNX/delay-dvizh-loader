# Возможности интеграций (исследование, декабрь 2026)

Обозначения: ✅ есть · ⚠️ с оговорками · ❌ нет · ❓ не проверено.

**Важно.** В среде разработки не было сетевого доступа к облакам (исходящие запросы блокировал защитный хук). Поэтому все адаптеры написаны по документации и открытому коду других загрузчиков и проверены модульными тестами (разбор ссылок, криптография, логика). **На настоящих ссылках они не запускались**, кроме Яндекс Диска (проверен 19.12.2026, см. ниже). Перед тем как считать сервис поддерживаемым, прогоните `scripts\live_check.py`.

## Сводная таблица

| Сервис | Анонимно | Без ключа API | Прямая ссылка | Метаданные | Папки рекурсивно | Range / параллельно | Контрольные суммы | Время жизни ссылки | Механизм | Статус |
|---|---|---|---|---|---|---|---|---|---|---|
| HTTP/HTTPS (S3, R2, B2, любые) | ✅ | ✅ | ✅ | заголовки | — | проверяется 206 | ❌ (ETag — не сумма) | по подписи | прямой запрос | ✅ тесты |
| Яндекс Диск | ✅ | ✅ | ✅ `href` | ✅ | ✅ (страницы по 1000) | ✅ проверено | MD5, SHA-256 ✅ | ❓ часы | официальный публичный REST API | ✅ live 19.12.2026 (папка, файл 1,59 ГБ) |
| Google Диск | ✅ («все, у кого ссылка») | ✅ | ✅ после подтверждения | имя и размер из заголовков | ✅ `embeddedfolderview` (без лимита 50) | ❓ ожидается ✅ | ❌ (без API-ключа) | ❓ | страница загрузки, как gdown | ❓ live |
| Dropbox | ✅ | ✅ | ✅ `dl=1` | заголовки | ⚠️ только ZIP | файл: проверяется; ZIP: ❌ | ❌ (content_hash только через API) | ❓ | документированный `dl=1` | ❓ live |
| OneDrive (личный) | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ✅ если ссылка получена | SHA-1/SHA-256 | ~1 ч | недокументированный «badger»-токен + запасной `/download` | ⚠️ экспериментально |
| SharePoint / OneDrive для бизнеса | ⚠️ если ссылка «для всех» | ✅ | `download=1` | заголовки | ❌ | проверяется | ❌ | — | штатный параметр | ❓ |
| Облако Mail.ru | ✅ | ✅ | ✅ `weblink_get/…` | ✅ | ✅ | ❓ ожидается ✅ | собств. hash (не проверяем) | ❓ | неофициальный API веб-клиента | ❓ live |
| MEGA | ✅ | ✅ | ✅ (зашифрованный поток) | ✅ (расшифровка атрибутов) | ✅ | ✅ (CTR с любого смещения) | MAC MEGA ✅ | ❓ | протокол SDK MEGA (open source) | ❓ live, криптография ✅ |
| iCloud Drive | ✅ файлы | ✅ | ✅ `downloadURL` | имя/размер | ❌ | ❓ | ❌ | ❓ | CloudKit `records/resolve` | ❓ live |
| Pixeldrain | ✅ | ✅ | ✅ | ✅ | ✅ списки | ✅ (документирован) | SHA-256 | постоянная | официальный API | ❓ live |
| Nextcloud / ownCloud | ✅ | ✅ | ✅ WebDAV | ✅ PROPFIND | ✅ | ✅ | ❌ | постоянная | публичный WebDAV | ❓ live |

## Подробности и ограничения

### Яндекс Диск
- Ссылки: `disk.yandex.ru/d/…`, `/i/…`, `yadi.sk/d/…`, а также вложенные пути `…/d/KEY/папка`.
- API (официальная документация yandex.ru/dev/disk-api/doc/ru/reference/public):
  - `GET https://cloud-api.yandex.net/v1/disk/public/resources?public_key=…&path=…&limit=…&offset=…` — метаданные и содержимое папки;
  - `GET …/public/resources/download?public_key=…&path=…` — прямая ссылка `href`.
- Для папки без `path` сервис отдаёт ZIP: это стратегия «архив».
- **Живая проверка 19.12.2026** на публичной папке (7 файлов): список получен, Range работает, файл 1,59 ГБ скачан, сумма совпала. Скорость на сети разработчика упиралась в ~4 МБ/с: 1 соединение — 1,7 МБ/с, 2 — 3,7 МБ/с, 4–32 — 3,6–4,0 МБ/с. Это потолок канала или ограничение Яндекса, а не загрузчика. Ошибку «формат ответа изменился» вызывало gzip-сжатие ответов API, исправлено в 0.1.1.
- Ограничения: суточный лимит скачиваний популярных публичных файлов (`DiskPublicResourceDownloadLimitExceededError`, показывается понятным сообщением); ссылки на защищённые паролем ресурсы требуют пароль.

### Google Диск
- Ссылки: `/file/d/ID`, `open?id=`, `uc?id=`, `/drive/folders/ID`, `docs.google.com/(document|spreadsheets|presentation|drawings)/d/ID`. Документы экспортируются в DOCX/XLSX/PPTX/PDF.
- Файл: `drive.usercontent.google.com/download?id=…&export=download&confirm=t`. Если приходит страница «не удалось проверить на вирусы», отправляются скрытые поля её формы (`uuid` и др.), как это делает gdown.
- Папка: HTML `drive.google.com/embeddedfolderview?id=…`, рекурсивно. Размеры там не указаны и становятся известны при скачивании.
- Ограничения: «превышена квота загрузок» у популярных файлов (сообщение и повтор позже); разметка страниц неофициальная, Google может её изменить (ошибка «сервис изменил формат»). Google может рвать длинные соединения, это покрывает докачка. Источники: README и релизы gdown (v6.1: переход на embeddedfolderview).

### Dropbox
- `www.dropbox.com/scl/fi/…`, `/scl/fo/…`, `/s/…`, `/sh/…`. Параметр `dl=1` (справка Dropbox «force download»).
- Папки отдаются только ZIP-архивом, который собирается на лету: размер заранее неизвестен, докачка не гарантируется. Без API-токена списка файлов папки нет.

### OneDrive
- С 2024 года анонимный доступ через Graph и api.onedrive.com `shares/u!…` для личного OneDrive отвечает 401 (сообщения на Microsoft Learn Q&A и Tech Community; официального заявления нет).
- Веб-клиент OneDrive получает анонимный токен `POST https://api-badgerp.svc.ms/v1.0/token`. Этот механизм не документирован, адаптер пробует его первым.
- Если не вышло, для старых ссылок `onedrive.live.com/redir?resid=…&authkey=…` используется вариант `/download`. Если и это не сработало, пользователь видит понятное объяснение: что попросить у владельца.

### Облако Mail.ru
- `cloud.mail.ru/public/<id>[/путь]`.
- Сервер выдачи берётся из `GET /api/v2/dispatcher` (`weblink_get`), запасной вариант — из JSON в HTML страницы. Список папки: `/api/v4/public/list`, запасной — `/api/v2/folder`.
- Механизм неофициальный: подтверждён только открытым кодом (cmrudl.py) и обсуждениями на Habr Q&A.

### MEGA
- `mega.nz/file/H#K`, `mega.nz/folder/H#K[/file/N]`, старые `#!H!K`, `#F!H!K`.
- API `g.api.mega.co.nz/cs`: команды `g` (ссылка на файл) и `f` (дерево папки, параметр `n`).
- Поток шифрован AES-128-CTR. Расшифровка идёт в памяти по смещению каждого сегмента, поэтому работают и многопоточность, и докачка.
- После загрузки проверяется MAC MEGA (CBC-MAC по чанкам 128 КБ…1 МБ, свёрнутый до 64 бит). Это настоящая проверка содержимого.
- Ограничения: анонимная квота трафика на IP (ошибка −17 / HTTP 509). Задача ставится в очередь на повтор, пользователь получает понятное сообщение.

### iCloud Drive
- `www.icloud.com/iclouddrive/<shortGUID>#имя`. Запрос CloudKit `records/resolve`; ответ содержит `fileContent.downloadURL` (`${f}` подставляется именем файла).
- **Папки не поддерживаются**: анонимная выдача содержимого общих папок не подтверждена.
- iCloud Photos (общие альбомы) пока не реализованы.

### Pixeldrain
- Официальный API: `/api/file/{id}/info`, `/api/file/{id}`, `/api/list/{id}`. У бесплатной выдачи есть суточный лимит.

### Nextcloud / ownCloud
- `https://сервер/s/<token>`. Публичный WebDAV `public.php/webdav` с Basic `<token>:`, PROPFIND с `Depth: 1`; папка целиком — `/s/<token>/download`.
- Защищённые паролем ссылки пока не поддерживаются: появляется сообщение «требуется пароль».

## Не реализовано (второй приоритет)

Google Photos, iCloud Photos, WeTransfer, MediaFire, pCloud, Box, Proton Drive (сквозное шифрование), GoFile (требует токен веб-сайта), Filemail, TransferNow, Send Anywhere, FTP/FTPS, WebDAV вне Nextcloud.

Поддержка этих сервисов **не заявлена**. S3, Cloudflare R2 и Backblaze B2 работают как обычные прямые ссылки, если ссылка публичная или подписанная. Отдельных адаптеров с перечислением содержимого бакета для них нет.

## Источники

- Яндекс Диск — https://yandex.ru/dev/disk-api/doc/ru/reference/public
- gdown — https://github.com/wkentaro/gdown (README, релизы 6.x)
- OneDrive: 401 по shares — https://techcommunity.microsoft.com/discussions/onedrivedeveloper/how-to-generate-a-direct-download-link-from-the-shared-onedrive-link/4214194 ; https://learn.microsoft.com/en-us/answers/questions/1857874/
- Mail.ru — https://github.com/NaytSeyd/cmrudl.py ; https://qna.habr.com/q/577488
- iCloud/CloudKit — https://developer.apple.com/library/archive/documentation/DataManagement/Conceptual/CloudKitWebServicesReference/FetchingRecordInformation.html ; https://gist.github.com/jpillora/702ded79330043e38e8202b5c73835e5
- MEGA — https://github.com/meganz/sdk
- HTTP Range — RFC 9110, раздел 14
