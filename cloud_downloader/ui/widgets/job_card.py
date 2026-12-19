"""Карточка загрузки: прогресс, скорость, кнопки; раскрывающаяся техническая панель."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...core.models import JobStatus, ProgressSnapshot
from .. import fmt
from ..themes import brand
from .brand_widgets import Card, ProviderBadge, SpeedGraph

STATUS_TEXT = {
    JobStatus.QUEUED: "В очереди",
    JobStatus.RESOLVING: "Анализ ссылки…",
    JobStatus.DOWNLOADING: "Скачивание",
    JobStatus.PAUSED: "Пауза",
    JobStatus.VERIFYING: "Проверка целостности…",
    JobStatus.EXTRACTING: "Распаковка…",
    JobStatus.DONE: "Готово",
    JobStatus.FAILED: "Ошибка",
    JobStatus.CANCELLED: "Отменено",
}


class JobCard(Card):
    pause_clicked = Signal(str)
    resume_clicked = Signal(str)
    cancel_clicked = Signal(str)
    retry_clicked = Signal(str)
    open_clicked = Signal(str)
    remove_clicked = Signal(str)
    logs_requested = Signal(str)

    def __init__(self, job_id: str, palette: brand.Palette, parent: QWidget | None = None) -> None:
        super().__init__(palette, parent)
        self.job_id = job_id
        self.p = palette
        self.status: JobStatus | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(8)

        top = QHBoxLayout()
        self.badge = ProviderBadge(size=38)
        top.addWidget(self.badge)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title = QLabel("…")
        self.title.setFont(brand.body_font(16, brand.QFont.Weight.Bold))
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.sub = QLabel("")
        self.sub.setObjectName("muted")
        titles.addWidget(self.title)
        titles.addWidget(self.sub)
        top.addLayout(titles, 1)
        self.pct = QLabel("")
        self.pct.setFont(brand.head_font(30))
        top.addWidget(self.pct)
        lay.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFixedHeight(12)
        lay.addWidget(self.bar)

        self.stats = QLabel("")
        self.stats.setObjectName("muted")
        self.stats.setWordWrap(True)
        lay.addWidget(self.stats)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_pause = self._chip("Пауза", lambda: self._toggle())
        self.btn_cancel = self._chip("Отмена", lambda: self.cancel_clicked.emit(self.job_id))
        self.btn_retry = self._chip("Повторить", lambda: self.retry_clicked.emit(self.job_id))
        self.btn_open = self._chip("Открыть папку", lambda: self.open_clicked.emit(self.job_id))
        self.btn_remove = self._chip("Убрать", lambda: self.remove_clicked.emit(self.job_id))
        for b in (self.btn_pause, self.btn_cancel, self.btn_retry, self.btn_open, self.btn_remove):
            btns.addWidget(b)
        btns.addStretch(1)
        self.btn_more = QPushButton("Подробнее ▾")
        self.btn_more.setObjectName("link")
        self.btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_more.clicked.connect(self._toggle_details)
        btns.addWidget(self.btn_more)
        lay.addLayout(btns)

        # Техническая панель (скрыта по умолчанию)
        self.details = QWidget()
        dl = QVBoxLayout(self.details)
        dl.setContentsMargins(0, 6, 0, 0)
        self.graph = SpeedGraph(palette)
        dl.addWidget(self.graph)
        self.tech = QLabel("")
        self.tech.setObjectName("mono")
        self.tech.setWordWrap(True)
        dl.addWidget(self.tech)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setObjectName("mono")
        self.log.setFixedHeight(120)
        dl.addWidget(self.log)
        self.details.setMaximumHeight(0)
        self.details.setVisible(False)
        lay.addWidget(self.details)
        self._anim: QPropertyAnimation | None = None

    def _chip(self, text: str, fn) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName("chip")
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(fn)
        return b

    def _toggle(self) -> None:
        if self.status == JobStatus.PAUSED:
            self.resume_clicked.emit(self.job_id)
        else:
            self.pause_clicked.emit(self.job_id)

    def _toggle_details(self) -> None:
        opening = not self.details.isVisible() or self.details.maximumHeight() == 0
        self.details.setVisible(True)
        if opening:
            self.logs_requested.emit(self.job_id)
        a = QPropertyAnimation(self.details, b"maximumHeight", self)
        a.setStartValue(self.details.maximumHeight())
        a.setEndValue(320 if opening else 0)
        a.setDuration(320)
        a.setEasingCurve(QEasingCurve.Type.OutCubic)
        if not opening:
            a.finished.connect(lambda: self.details.setVisible(False))
        a.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        self.btn_more.setText("Скрыть ▴" if opening else "Подробнее ▾")

    @property
    def details_open(self) -> bool:
        return self.details.isVisible() and self.details.maximumHeight() > 0

    def set_logs(self, lines: list[str]) -> None:
        sb = self.log.verticalScrollBar()
        at_end = sb.value() >= sb.maximum() - 4
        self.log.setPlainText("\n".join(lines[-300:]))
        if at_end:
            sb.setValue(sb.maximum())

    def update_from(self, s: ProgressSnapshot, badge: tuple[str, str]) -> None:
        self.status = s.status
        self.badge.set(*badge)
        self.title.setText(s.title or "…")
        total = s.total
        done = min(s.downloaded, total) if total else s.downloaded
        if total:
            frac = done / total if total else 0
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(frac * 1000) if s.status != JobStatus.DONE else 1000)
            self.pct.setText(f"{int(frac * 100) if s.status != JobStatus.DONE else 100}%")
        elif s.status == JobStatus.DONE:
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000)
            self.pct.setText("100%")
        elif s.status in (JobStatus.DOWNLOADING, JobStatus.RESOLVING):
            self.bar.setRange(0, 0)  # неизвестный размер — бегущая полоса
            self.pct.setText("")
        else:
            self.pct.setText("")

        status = STATUS_TEXT.get(s.status, str(s.status))
        files = ""
        if s.files_total and s.files_total > 1:
            files = f" · файлов {s.files_done} из {s.files_total}"
        elif s.files_total is None and s.files_done:
            files = f" · файлов {s.files_done}"
        self.sub.setText(f"{s.provider} · {status}{files}")

        if s.status in (JobStatus.DOWNLOADING, JobStatus.VERIFYING, JobStatus.EXTRACTING):
            parts = [f"{fmt.size(done)} из {fmt.size(total)}", fmt.speed(s.speed)]
            if s.eta is not None:
                parts.append(f"осталось {fmt.duration(s.eta)}")
            self.stats.setText(" · ".join(parts))
        elif s.status == JobStatus.DONE:
            self.stats.setText(f"Скачано {fmt.size(done)} · в среднем {fmt.speed(s.avg_speed)}")
        else:
            self.stats.setText(s.message or "")

        active = s.status in (JobStatus.QUEUED, JobStatus.RESOLVING, JobStatus.DOWNLOADING, JobStatus.PAUSED,
                              JobStatus.VERIFYING, JobStatus.EXTRACTING)
        self.btn_pause.setVisible(active and s.status not in (JobStatus.VERIFYING, JobStatus.EXTRACTING))
        self.btn_pause.setText("Продолжить" if s.status == JobStatus.PAUSED else "Пауза")
        self.btn_cancel.setVisible(active)
        self.btn_retry.setVisible(s.status in (JobStatus.FAILED, JobStatus.CANCELLED))
        self.btn_open.setVisible(s.status in (JobStatus.DONE, JobStatus.DOWNLOADING, JobStatus.PAUSED,
                                              JobStatus.FAILED))
        self.btn_remove.setVisible(not active)

        if s.status == JobStatus.DOWNLOADING:
            self.graph.push(s.speed)
        self.tech.setText(
            f"средняя {fmt.speed(s.avg_speed)} · пик {fmt.speed(s.peak_speed)} · соединений {s.connections} · "
            f"сегментов {s.segments}\nдвижок: {'собственный (asyncio)' if s.engine == 'async' else s.engine} · "
            f"сервис: {s.provider} · повторов: {s.retries}"
            + (f"\nфайл: {s.current_file}" if s.current_file else "")
        )
