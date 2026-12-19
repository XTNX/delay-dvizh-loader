# Запуск в режиме разработки: окружение, проверка стиля и типов, тесты, окно приложения.
param([switch]$Check)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
uv sync
if ($Check) {
    uv run ruff check cloud_downloader tests
    uv run pytest -q -p no:logging
}
uv run python run.py
