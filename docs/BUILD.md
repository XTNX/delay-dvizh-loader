# Сборка

Нужно: Windows 10/11 x64, [uv](https://docs.astral.sh/uv/). Python uv скачает сам по `requires-python`. Для установщика — Inno Setup 6 (необязательно).

```powershell
cd cloud_downloader
powershell -ExecutionPolicy Bypass -File build.ps1          # тесты + EXE + portable + установщик
powershell -ExecutionPolicy Bypass -File build.ps1 -SkipTests
```

Что делает `build.ps1`:
1. `uv sync --frozen` — точные версии из `uv.lock` (файл фиксированных зависимостей). Для pip есть экспорт `requirements.lock.txt`.
2. Запускает тесты.
3. Создаёт `resources/app.ico` из логотипа (`scripts/make_icon.py`).
4. Собирает PyInstaller в режиме `--onedir`: запуск быстрее, чем у одного EXE, потому что ничего не распаковывается во временную папку. Лишние модули Qt (WebEngine, QML, 3D, Multimedia) исключены.
5. Упаковывает `dist\DelayDvizhLoader-<версия>-portable.zip`.
6. Если найден Inno Setup 6, собирает `dist\DelayDvizhLoader-<версия>-setup.exe`. Установка идёт без прав администратора, в `%LOCALAPPDATA%\Programs`.

aria2 (необязательно): положите проверенный `aria2c.exe` в `vendor\aria2\`, и сборка включит его. В настройках появится движок «aria2».

## Режим разработки

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1          # запуск
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1 -Check   # ruff + тесты + запуск
```

Где лежат данные: `%APPDATA%\DelayDvizh\DelayDvizhLoader\settings.json` — настройки; `%LOCALAPPDATA%\DelayDvizh\DelayDvizhLoader\downloads.sqlite` и `app.log` — база загрузок и журнал (ссылки в журнале замаскированы).
