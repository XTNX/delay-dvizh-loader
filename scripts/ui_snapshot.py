"""Снимки окна для проверки интерфейса: запускает окно с реальной загрузкой с локального сервера.

    .venv\\Scripts\\python scripts\\ui_snapshot.py <папка-для-снимков> [light|dark]
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("CLOUD_DL_HOME", tempfile.mkdtemp(prefix="cdl-snap-"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cloud_downloader.app.config import SettingsStore  # noqa: E402
from cloud_downloader.devtools.local_server import LocalServer, Scenario, random_bytes  # noqa: E402
from cloud_downloader.storage.database import Database  # noqa: E402
from cloud_downloader.ui.main_window import MainWindow  # noqa: E402
from cloud_downloader.ui.runner import AsyncRunner  # noqa: E402
from cloud_downloader.ui.themes import brand  # noqa: E402


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    theme = sys.argv[2] if len(sys.argv) > 2 else "light"
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    brand.load_fonts()
    app.setFont(brand.body_font(15))
    home = Path(os.environ["CLOUD_DL_HOME"])
    store = SettingsStore()
    store.settings.theme = theme
    store.settings.save_dir = str(home / "dl")
    (home / "dl").mkdir(exist_ok=True)
    db = Database(home / "db.sqlite")
    runner = AsyncRunner(store.settings, db)
    runner.start()
    server = LocalServer()
    runner.submit(server.start()).result(5)
    url = runner.submit(_add(server)).result(5)
    url2 = runner.submit(_add2(server)).result(5)
    win = MainWindow(store, runner)
    win.resize(760, 860)
    win.show()
    win.play_intro()
    shots = [(300, "intro_mid"), (2200, "start")]
    for ms, name in shots:
        QTimer.singleShot(ms, lambda n=name: win.grab().save(str(out / f"{theme}_{n}.png")))
    QTimer.singleShot(2400, lambda: win.link.setPlainText(url))
    QTimer.singleShot(3400, lambda: win.grab().save(str(out / f"{theme}_analysis.png")))
    QTimer.singleShot(3600, win._download)
    QTimer.singleShot(3700, lambda: (win.link.setPlainText(url2), win._download()))
    QTimer.singleShot(4100, lambda: win.grab().save(str(out / f"{theme}_sticker.png")))

    def open_details():
        for c in win.cards.values():
            c._toggle_details()
            break

    QTimer.singleShot(6000, open_details)
    QTimer.singleShot(7600, lambda: win.grab().save(str(out / f"{theme}_downloading.png")))
    QTimer.singleShot(16000, lambda: win.grab().save(str(out / f"{theme}_done.png")))
    QTimer.singleShot(16500, lambda: (setattr(win, "_quitting", True), app.quit()))
    app.exec()
    runner.submit(server.stop()).result(5)
    runner.stop()


async def _add(server: LocalServer) -> str:
    return server.add_bytes("Отчёт_за_квартал.mp4", random_bytes(48 * 1024 * 1024), Scenario(rate=900_000))


async def _add2(server: LocalServer) -> str:
    return server.add_bytes("presentation.pdf", random_bytes(3 * 1024 * 1024, seed=3), Scenario(rate=600_000))


if __name__ == "__main__":
    main()
