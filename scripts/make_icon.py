"""Делает resources/app.ico из логотипа (размеры 16–256 px) средствами Qt."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    QGuiApplication(sys.argv[:1] + ["-platform", "offscreen"])
    src = QImage(str(ROOT / "cloud_downloader" / "ui" / "resources" / "logo.png"))
    out = ROOT / "resources"
    out.mkdir(exist_ok=True)
    img = QImage(256, 256, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFF9EB"))
    p.drawEllipse(QRectF(2, 2, 252, 252))
    p.drawImage(QRectF(8, 8, 240, 240), src)
    p.end()
    img.save(str(out / "app.png"))
    if not img.save(str(out / "app.ico")):
        raise SystemExit("ICO writer not available")
    print(out / "app.ico")


if __name__ == "__main__":
    main()
