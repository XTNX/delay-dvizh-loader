# Сборка «Делай Движ · Загрузчик» для Windows 11 x64.
# Результат:
#   dist\DelayDvizhLoader\                     — папка приложения (onedir: быстрый запуск)
#   dist\DelayDvizhLoader-<версия>-portable.zip — portable-версия
#   dist\DelayDvizhLoader-<версия>-setup.exe    — установщик (если установлен Inno Setup 6)
# Запуск:  powershell -ExecutionPolicy Bypass -File build.ps1 [-SkipTests]
param([switch]$SkipTests)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$version = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
Write-Host "== Версия $version"

Write-Host "== Зависимости (uv.lock)"
uv sync --frozen
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }

if (-not $SkipTests) {
    Write-Host "== Тесты"
    uv run --frozen pytest -q -p no:logging
    if ($LASTEXITCODE -ne 0) { throw "tests failed" }
}

Write-Host "== Иконка"
uv run --frozen python scripts\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "icon failed" }

Write-Host "== PyInstaller"
$aria = "vendor\aria2\aria2c.exe"
$extra = @()
if (Test-Path $aria) { $extra += @("--add-binary", "$aria;vendor\aria2") ; Write-Host "   + aria2c.exe" }
uv run --frozen pyinstaller --noconfirm --clean --windowed --onedir `
    --name DelayDvizhLoader --icon resources\app.ico `
    --add-data "cloud_downloader\ui\resources;cloud_downloader\ui\resources" `
    --collect-submodules cloud_downloader.providers `
    --exclude-module tkinter --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.Qt3DCore `
    --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtMultimedia `
    --exclude-module PySide6.QtPdf --exclude-module PySide6.QtSql --exclude-module pytest `
    @extra run.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

Copy-Item README.md, LICENSES.md dist\DelayDvizhLoader\ -Force

Write-Host "== Portable"
$zip = "dist\DelayDvizhLoader-$version-portable.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\DelayDvizhLoader\* -DestinationPath $zip
Write-Host "   $zip"

Write-Host "== Установщик"
$iscc = @("$env:ProgramFiles(x86)\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc "/DAppVersion=$version" installer\setup.iss
    if ($LASTEXITCODE -ne 0) { throw "inno setup failed" }
} else {
    Write-Warning "Inno Setup 6 не найден — установщик не собран (portable-версия готова)."
}
Write-Host "== Готово"
