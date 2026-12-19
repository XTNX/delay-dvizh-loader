"""Фирменный стиль «Делай Движ» для Qt: палитра 60/30/10, шрифты, кривые анимаций.

Источник: база знаний «Брендбук — визуал» (кремовый #FFF9EB 60 %, оранжевый #FF7700 30 %,
хаки #454335 10 %; Sofia Sans Extra Condensed — заголовки заглавными, Jura — текст, Pangolin —
подписи «от руки») и язык анимаций программы монтажа Cutroom (eio/eout/eback c=1.4, тени хаки 28 %).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEasingCurve
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication

CREAM = "#FFF9EB"
ORANGE = "#FF7700"
KHAKI = "#454335"


def resources_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", ""))
    cand = base / "cloud_downloader" / "ui" / "resources"
    return cand if cand.is_dir() else Path(__file__).resolve().parents[1] / "resources"


@dataclass(frozen=True)
class Palette:
    dark: bool
    bg: str          # 60 %
    surface: str     # карточки-«наклейки»
    text: str
    muted: str
    accent: str      # 30 % — оранжевый формами
    on_accent: str   # на оранжевом — хаки, жирно
    line: str
    shadow: QColor


LIGHT = Palette(False, CREAM, "#FFFFFF", KHAKI, "#7A7766", ORANGE, KHAKI, "#E9E0C9", QColor(69, 67, 53, 72))
DARK = Palette(True, KHAKI, "#55533F", CREAM, "#CFC9B3", ORANGE, KHAKI, "#6A684F", QColor(0, 0, 0, 110))

HEAD = "Sofia Sans Extra Condensed"
BODY = "Jura"
HAND = "Pangolin"


def load_fonts() -> None:
    fonts = resources_dir() / "fonts"
    for f in fonts.glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(f))


def head_font(px: int, weight: QFont.Weight = QFont.Weight.ExtraBold) -> QFont:
    f = QFont(HEAD)
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setCapitalization(QFont.Capitalization.AllUppercase)
    f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 102)
    return f


def body_font(px: int = 15, weight: QFont.Weight = QFont.Weight.Medium) -> QFont:
    f = QFont(BODY)
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


def hand_font(px: int = 18) -> QFont:
    f = QFont(HAND)
    f.setPixelSize(px)
    return f


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    try:
        from PySide6.QtCore import Qt

        return hints.colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:
        return False


def palette_for(theme: str) -> Palette:
    if theme == "dark":
        return DARK
    if theme == "light":
        return LIGHT
    return DARK if system_is_dark() else LIGHT


# ----------------------------------------------------------------------------- кривые анимаций Cutroom
def eback() -> QEasingCurve:
    """«Капсулы вырастают с небольшим перелётом» — eback из gfx_live.py Cutroom:
    1 + (c+1)(x-1)^3 + c(x-1)^2, c = 1.4. Это ровно формула OutBack (Пеннер) с overshoot = 1.4."""
    curve = QEasingCurve(QEasingCurve.Type.OutBack)
    curve.setOvershoot(1.4)
    return curve


def eout() -> QEasingCurve:
    return QEasingCurve(QEasingCurve.Type.OutCubic)  # 1 - (1 - x)^3, как eout в Cutroom


def eio() -> QEasingCurve:
    return QEasingCurve(QEasingCurve.Type.InOutCubic)  # как eio в Cutroom


def stylesheet(p: Palette) -> str:
    return f"""
    QWidget {{ background: transparent; color: {p.text}; }}
    QMainWindow, #root {{ background: {p.bg}; }}
    QToolTip {{ background: {p.surface}; color: {p.text}; border: 1px solid {p.line}; padding: 6px 8px;
                border-radius: 8px; }}
    #linkEdit, QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
        background: {p.surface}; border: 2px solid {p.line}; border-radius: 14px; padding: 10px 14px;
        selection-background-color: {p.accent}; selection-color: {KHAKI};
    }}
    #linkEdit:focus, QLineEdit:focus, QPlainTextEdit:focus {{ border-color: {p.accent}; }}
    QSpinBox, QComboBox {{ padding: 6px 10px; border-radius: 10px; min-height: 22px; }}
    QComboBox QAbstractItemView {{ background: {p.surface}; color: {p.text}; selection-background-color: {p.accent};
        selection-color: {KHAKI}; border: 1px solid {p.line}; }}
    QPushButton#ghost {{ background: {p.surface}; border: 2px solid {p.line}; border-radius: 14px;
        padding: 8px 14px; font-weight: 600; }}
    QPushButton#ghost:hover {{ border-color: {p.accent}; }}
    QPushButton#ghost:pressed {{ background: {p.line}; }}
    QPushButton#chip {{ background: {p.surface}; border: 2px solid {p.line}; border-radius: 12px;
        padding: 5px 12px; font-size: 13px; font-weight: 600; }}
    QPushButton#chip:hover {{ border-color: {p.accent}; }}
    QPushButton#link {{ border: none; color: {p.muted}; text-decoration: underline; font-size: 13px; }}
    QPushButton#link:hover {{ color: {p.accent}; }}
    QProgressBar {{ background: {p.line}; border: none; border-radius: 6px; height: 12px; text-align: center;
        color: transparent; }}
    QProgressBar::chunk {{ background: {p.accent}; border-radius: 6px; }}
    QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {p.line}; border-radius: 4px; min-height: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QCheckBox {{ spacing: 10px; }}
    QCheckBox::indicator {{ width: 20px; height: 20px; border-radius: 6px; border: 2px solid {p.line};
        background: {p.surface}; }}
    QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; }}
    QRadioButton::indicator {{ width: 18px; height: 18px; border-radius: 10px; border: 2px solid {p.line};
        background: {p.surface}; }}
    QRadioButton::indicator:checked {{ background: {p.accent}; border-color: {p.accent}; }}
    QTabWidget::pane {{ border: none; }}
    QTabBar::tab {{ background: transparent; padding: 8px 14px; margin-right: 4px; border-radius: 10px;
        color: {p.muted}; font-weight: 600; }}
    QTabBar::tab:selected {{ background: {p.surface}; color: {p.text}; }}
    QTableWidget {{ background: {p.surface}; border: 1px solid {p.line}; border-radius: 12px; gridline-color: {p.line}; }}
    QHeaderView::section {{ background: {p.bg}; border: none; padding: 6px; font-weight: 700; }}
    QMenu {{ background: {p.surface}; border: 1px solid {p.line}; border-radius: 10px; padding: 6px; }}
    QMenu::item {{ padding: 7px 18px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {p.accent}; color: {KHAKI}; }}
    #muted {{ color: {p.muted}; font-size: 13px; }}
    #mono {{ font-family: Consolas, monospace; font-size: 12px; color: {p.muted}; }}
    """
