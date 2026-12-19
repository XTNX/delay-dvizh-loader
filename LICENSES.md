# Лицензии компонентов

| Компонент | Лицензия | Как используется |
|---|---|---|
| Python 3.12 | PSF License | среда выполнения (входит в сборку) |
| PySide6-Essentials / Qt 6 | LGPL-3.0 | интерфейс; динамическая компоновка (DLL Qt лежат отдельными файлами в папке приложения, их можно заменить) |
| aiohttp (+ multidict, yarl, frozenlist, aiosignal, propcache, aiohappyeyeballs) | Apache-2.0 | HTTP-клиент |
| cryptography | Apache-2.0 / BSD | AES для MEGA |
| platformdirs | MIT | системные папки |
| keyring | MIT | хранилище учётных данных Windows |
| psutil | BSD-3-Clause | загрузка CPU и памяти |
| PyInstaller (только сборка; загрузчик в EXE) | GPL-2.0 с исключением для загрузчика | сборка EXE; исключение разрешает распространять собранные программы на любых условиях |
| Sofia Sans Extra Condensed, Jura, Pangolin | SIL Open Font License 1.1 | фирменные шрифты, тексты лицензий — в `cloud_downloader/ui/resources/fonts/OFL-*.txt` |
| aria2 (необязательно, не входит по умолчанию) | GPL-2.0 | отдельная программа, запускается отдельным процессом; при включении в сборку нужно приложить её исходники или ссылку на них |

Логотип «Делай Движ» — собственность проекта, используется с его материалов (`Landing Site/assets/img/logo.png`).

Точный список транзитивных зависимостей и их версий — в `uv.lock`.
