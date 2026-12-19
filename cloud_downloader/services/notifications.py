"""Системные уведомления Windows через значок в трее (Qt использует штатные всплывающие уведомления)."""

from __future__ import annotations

from PySide6.QtWidgets import QSystemTrayIcon


class Notifier:
    def __init__(self, tray: QSystemTrayIcon | None) -> None:
        self.tray = tray
        self.enabled = True

    def notify(self, title: str, text: str, error: bool = False) -> None:
        if not self.enabled or self.tray is None or not QSystemTrayIcon.supportsMessages():
            return
        icon = QSystemTrayIcon.MessageIcon.Warning if error else QSystemTrayIcon.MessageIcon.Information
        self.tray.showMessage(title, text, icon, 6000)
