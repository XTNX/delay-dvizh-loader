"""Точка входа."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler


def _setup_logging() -> None:
    from ..services.credentials import mask_text
    from .config import data_dir

    class Masking(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            return mask_text(super().format(record))

    h = RotatingFileHandler(data_dir() / "app.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    h.setFormatter(Masking("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)


def main() -> int:
    if sys.platform == "win32":
        import ctypes

        # Своя иконка на панели задач вместо значка Python.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DelayDvizh.Loader")
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    _setup_logging()

    from PySide6.QtCore import QLockFile, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QMessageBox

    from ..storage.database import Database
    from ..ui.main_window import MainWindow
    from ..ui.runner import AsyncRunner
    from ..ui.themes import brand
    from .config import SettingsStore, data_dir
    from .constants import APP_NAME

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)

    lock = QLockFile(str(data_dir() / "instance.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, APP_NAME, "Загрузчик уже запущен — его значок в трее.")
        return 0

    brand.load_fonts()
    app.setFont(brand.body_font(15))
    store = SettingsStore()
    db = Database(data_dir() / "downloads.sqlite")
    runner = AsyncRunner(store.settings, db)
    runner.start()
    win = MainWindow(store, runner)
    win.show()
    win.play_intro()
    code = app.exec()
    runner.stop()
    db.close()
    lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
