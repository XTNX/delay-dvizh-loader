"""Настройки пользователя: JSON-файл в папке настроек Windows."""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir, user_downloads_dir

from .constants import APP_AUTHOR, APP_ID

MODE_AUTO = "auto"
MODE_MAX = "max"
MODE_MANUAL = "manual"


@dataclass
class Settings:
    mode: str = MODE_AUTO
    save_dir: str = ""
    theme: str = "system"  # system | light | dark
    # Ручной режим
    connections: int = 8
    max_parallel_files: int = 4
    segment_mb: int = 16
    speed_limit_kbps: int = 0  # 0 — без ограничения
    timeout_s: int = 30
    retries: int = 8
    engine: str = "auto"  # auto | async | aria2
    proxy: str = ""
    preallocate: bool = True
    verify_checksums: bool = True
    auto_extract: bool = True
    on_conflict: str = "rename"  # rename | skip | overwrite
    # Умные функции (всё, что связано с буфером обмена, — только по согласию)
    watch_clipboard: bool = False
    auto_start: bool = False
    minimize_to_tray: bool = True
    notifications: bool = True
    shutdown_when_done: bool = False
    show_intro: bool = True
    extra: dict = field(default_factory=dict)

    def effective_save_dir(self) -> Path:
        if self.save_dir and Path(self.save_dir).is_dir():
            return Path(self.save_dir)
        return Path(user_downloads_dir())


def config_dir() -> Path:
    p = Path(os.environ.get("CLOUD_DL_HOME") or user_config_dir(APP_ID, APP_AUTHOR, roaming=True))
    p.mkdir(parents=True, exist_ok=True)
    return p


def data_dir() -> Path:
    p = Path(os.environ.get("CLOUD_DL_HOME") or user_data_dir(APP_ID, APP_AUTHOR))
    p.mkdir(parents=True, exist_ok=True)
    return p


class SettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or config_dir() / "settings.json"
        self._lock = threading.Lock()
        self.settings = self._load()

    def _load(self) -> Settings:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return Settings()
        known = {f.name for f in fields(Settings)}
        return Settings(**{k: v for k, v in raw.items() if k in known})

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self.settings), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
