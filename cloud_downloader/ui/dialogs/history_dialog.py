"""История загрузок с повторным скачиванием."""

from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...services.credentials import unprotect
from ...storage.database import JobRepo
from .. import fmt
from ..themes import brand
from ..widgets.job_card import STATUS_TEXT


class HistoryDialog(QDialog):
    redownload = Signal(str, str)  # ссылка, папка

    def __init__(self, repo: JobRepo, palette: brand.Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("История загрузок")
        self.resize(820, 520)
        self.setStyleSheet(f"QDialog {{ background: {palette.bg}; }}")
        self.repo = repo
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        head = QLabel("История")
        head.setFont(brand.head_font(34))
        lay.addWidget(head)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Когда", "Название", "Размер", "Статус", "Сервис"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        again = QPushButton("Скачать снова")
        again.setObjectName("ghost")
        again.clicked.connect(self._again)
        close = QPushButton("Закрыть")
        close.setObjectName("ghost")
        close.clicked.connect(self.accept)
        row.addWidget(again)
        row.addWidget(close)
        lay.addLayout(row)
        self._rows = repo.history()
        self.table.setRowCount(len(self._rows))
        for i, r in enumerate(self._rows):
            when = dt.datetime.fromtimestamp(r["created_at"]).strftime("%d.%m.%Y %H:%M")
            vals = [when, r["title"] or r["source_masked"], fmt.size(r["total_size"]),
                    STATUS_TEXT.get(r["status"], r["status"]), r["provider"]]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(i, j, it)

    def _again(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            r = self._rows[row]
            try:
                self.redownload.emit(unprotect(r["source_enc"]), r["save_dir"])
            except Exception:  # noqa: BLE001, S110 — ссылку зашифровал другой пользователь Windows
                return
            self.accept()
