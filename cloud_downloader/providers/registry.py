"""Реестр адаптеров. Новые адаптеры подключаются модулем в пакете `providers` без правки ядра."""

from __future__ import annotations

import importlib
import pkgutil

from ..core.errors import InvalidLink
from .base import Provider

_REGISTRY: list[type[Provider]] = []


def register(cls: type[Provider]) -> type[Provider]:
    if cls not in _REGISTRY:
        _REGISTRY.append(cls)
        _REGISTRY.sort(key=lambda c: c.priority)
    return cls


def load_all() -> list[type[Provider]]:
    from .. import providers as pkg

    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name not in {"base", "registry"} and not mod.name.startswith("_"):
            importlib.import_module(f"{pkg.__name__}.{mod.name}")
    return list(_REGISTRY)


def find_provider(url: str) -> type[Provider]:
    if not _REGISTRY:
        load_all()
    for cls in _REGISTRY:
        try:
            if cls.can_handle(url):
                return cls
        except Exception:  # noqa: BLE001, S112 — один кривой адаптер не ломает остальные
            continue
    raise InvalidLink(url)
