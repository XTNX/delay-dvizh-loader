"""Главное окно: ВСТАВИЛ ССЫЛКУ → ВЫБРАЛ ПАПКУ → НАЖАЛ «СКАЧАТЬ» → ПОЛУЧИЛ ФАЙЛЫ."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..app.config import SettingsStore
from ..app.constants import APP_NAME
from ..core.models import JobStatus, LinkKind, ResolvedLink
from ..providers.registry import find_provider
from ..services.clipboard import extract_links, looks_like_cloud
from ..services.notifications import Notifier
from . import fmt
from .dialogs.history_dialog import HistoryDialog
from .dialogs.settings_dialog import SettingsDialog
from .runner import AsyncRunner
from .themes import brand
from .widgets.brand_widgets import Card, CorrugatedButton, LogoBadge, ProviderBadge, Sticker
from .widgets.job_card import JobCard

ACTIVE = (JobStatus.QUEUED, JobStatus.RESOLVING, JobStatus.DOWNLOADING, JobStatus.VERIFYING, JobStatus.EXTRACTING)


class LinkEdit(QPlainTextEdit):
    """Поле ссылки: одна или несколько ссылок (по одной на строку), принимает перетаскивание."""

    def __init__(self, on_submit) -> None:
        super().__init__()
        self.setObjectName("linkEdit")
        self.setPlaceholderText("Вставьте ссылку на файл или папку")
        self.setTabChangesFocus(True)
        self.setFixedHeight(56)
        self.on_submit = on_submit
        self.textChanged.connect(self._grow)
        self.setAcceptDrops(True)

    def _grow(self) -> None:
        lines = max(1, min(4, self.document().blockCount()))
        self.setFixedHeight(56 if lines == 1 else 30 + 22 * lines)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.on_submit()
            return
        super().keyPressEvent(e)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        text = source.text() if source.hasText() else ""
        if source.hasUrls():
            text = "\n".join(u.toString() for u in source.urls() if u.scheme() in ("http", "https")) or text
        links = extract_links(text)
        if links:
            cur = self.toPlainText().strip()
            self.setPlainText("\n".join([*([cur] if cur else []), *links]))
            self.moveCursor(self.textCursor().MoveOperation.End)
        else:
            super().insertFromMimeData(source)


class MainWindow(QMainWindow):
    def __init__(self, store: SettingsStore, runner: AsyncRunner) -> None:
        super().__init__()
        self.store = store
        self.s = store.settings
        self.runner = runner
        self.palette_ = brand.palette_for(self.s.theme)
        self.cards: dict[str, JobCard] = {}
        self._analysis: dict[str, ResolvedLink | str] = {}
        self._last_clip = ""
        self._shutdown_armed = False
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(brand.resources_dir() / "logo.png")))
        self.resize(760, 820)
        self.setMinimumSize(560, 600)
        self.setAcceptDrops(True)
        self._build()
        self._apply_theme()
        self._tray()

        b = runner.bridge
        b.analysis_ready.connect(self._on_analysis)
        b.analysis_failed.connect(self._on_analysis_failed)
        b.event.connect(self._on_event)
        self._debounce = QTimer(self, singleShot=True, interval=450, timeout=self._analyze_now)
        self._refresh = QTimer(self, interval=250, timeout=self._tick)
        self._refresh.start()
        QApplication.clipboard().dataChanged.connect(self._clipboard_changed)
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._import_txt)

    # ------------------------------------------------------------------ интерфейс
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(28, 22, 28, 18)
        outer.setSpacing(14)

        header = QHBoxLayout()
        self.logo = LogoBadge(60)
        header.addWidget(self.logo)
        tbox = QVBoxLayout()
        tbox.setSpacing(0)
        self.title = QLabel("ДЕЛАЙ ДВИЖ")
        self.title.setFont(brand.head_font(44))
        tbox.addWidget(self.title)
        self.subtitle = QLabel("загрузчик из облаков")
        self.subtitle.setFont(brand.hand_font(19))
        tbox.addWidget(self.subtitle)
        header.addLayout(tbox, 1)
        self.gear = QPushButton("⚙︎")
        self.gear.setObjectName("ghost")
        gf = brand.body_font(22, brand.QFont.Weight.Bold)
        gf.setFamilies(["Segoe UI Symbol", brand.BODY])
        self.gear.setFont(gf)
        self.gear.setFixedSize(46, 46)
        self.gear.setToolTip("Настройки, история, импорт ссылок")
        self.gear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gear.clicked.connect(self._menu)
        header.addWidget(self.gear, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(header)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.link = LinkEdit(self._download)
        self.link.textChanged.connect(lambda: self._debounce.start())
        row.addWidget(self.link, 1)
        paste = QPushButton("Вставить")
        paste.setObjectName("ghost")
        paste.setFixedHeight(56)
        paste.setToolTip("Вставить ссылку из буфера обмена (можно несколько — по одной на строку)")
        paste.setCursor(Qt.CursorShape.PointingHandCursor)
        paste.clicked.connect(self._paste)
        row.addWidget(paste, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(row)

        drow = QHBoxLayout()
        drow.setSpacing(10)
        self.folder = QLineEdit(str(self.s.effective_save_dir()))
        self.folder.setReadOnly(True)
        self.folder.setToolTip("Папка сохранения")
        drow.addWidget(self.folder, 1)
        pick = QPushButton("Папка…")
        pick.setObjectName("ghost")
        pick.setCursor(Qt.CursorShape.PointingHandCursor)
        pick.clicked.connect(self._pick_folder)
        drow.addWidget(pick)
        outer.addLayout(drow)

        self.go = CorrugatedButton("Скачать")
        self.go.clicked.connect(self._download)
        outer.addWidget(self.go)

        # Карточка анализа ссылки
        self.analysis = Card(self.palette_)
        al = QHBoxLayout(self.analysis)
        al.setContentsMargins(16, 12, 16, 12)
        self.a_badge = ProviderBadge(size=42)
        al.addWidget(self.a_badge)
        at = QVBoxLayout()
        at.setSpacing(2)
        self.a_title = QLabel("")
        self.a_title.setFont(brand.body_font(16, brand.QFont.Weight.Bold))
        self.a_title.setWordWrap(True)
        self.a_info = QLabel("")
        self.a_info.setObjectName("muted")
        self.a_info.setWordWrap(True)
        at.addWidget(self.a_title)
        at.addWidget(self.a_info)
        al.addLayout(at, 1)
        self.analysis.setVisible(False)
        outer.addWidget(self.analysis)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        self.jobs_layout = QVBoxLayout(holder)
        self.jobs_layout.setContentsMargins(4, 8, 4, 8)
        self.jobs_layout.setSpacing(14)
        self.empty = QLabel("Тут появятся загрузки.\nВставьте ссылку — остальное сделаем сами.")
        self.empty.setFont(brand.hand_font(20))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.jobs_layout.addWidget(self.empty)
        self.jobs_layout.addStretch(1)
        self.scroll.setWidget(holder)
        outer.addWidget(self.scroll, 1)

    def _apply_theme(self) -> None:
        self.palette_ = brand.palette_for(self.s.theme)
        QApplication.instance().setStyleSheet(brand.stylesheet(self.palette_))
        self.empty.setStyleSheet(f"color: {self.palette_.muted};")
        self.subtitle.setStyleSheet(f"color: {self.palette_.muted};")

    def _tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon(str(brand.resources_dir() / "logo.png")), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        show = QAction("Показать окно", self, triggered=self._show_from_tray)
        self.cancel_shutdown = QAction("Отменить выключение компьютера", self, triggered=self._abort_shutdown)
        self.cancel_shutdown.setVisible(False)
        quit_ = QAction("Выход", self, triggered=self._quit)
        menu.addAction(show)
        menu.addAction(self.cancel_shutdown)
        menu.addSeparator()
        menu.addAction(quit_)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda r: self._show_from_tray()
                                    if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()
        self.notifier = Notifier(self.tray)
        self.notifier.enabled = self.s.notifications

    def play_intro(self) -> None:
        if not self.s.show_intro:
            return
        self.logo.play_intro()
        QTimer.singleShot(950, self.logo.bounce)

    # ------------------------------------------------------------------ наклейки
    def sticker(self, text: str, accent: bool = False, hold: int = 3000) -> None:
        st = Sticker(text, self.palette_, self.centralWidget(), accent=accent)
        x = max(16, (self.centralWidget().width() - st.width()) // 2)
        y = self.go.geometry().bottom() + 10
        st.move(QPoint(x, y))
        st.pop(hold)

    # ------------------------------------------------------------------ ссылки и анализ
    def _links(self) -> list[str]:
        return extract_links(self.link.toPlainText())

    def _paste(self) -> None:
        text = QApplication.clipboard().text()
        links = extract_links(text)
        if not links:
            self.sticker("В буфере обмена нет ссылки")
            return
        self.link.setPlainText("\n".join(links))
        self.logo.bounce()
        if self.s.auto_start:
            QTimer.singleShot(200, self._download)

    def _analyze_now(self) -> None:
        links = self._links()
        if not links:
            self.analysis.setVisible(False)
            return
        first = links[0]
        try:
            cls = find_provider(first)
            self.a_badge.set(cls.badge, cls.color)
            self.a_title.setText(f"{cls.title}: анализирую ссылку…")
        except Exception:  # noqa: BLE001
            self.a_badge.set("?", brand.KHAKI)
            self.a_title.setText("Ссылка не распознана")
        extra = f" · ссылок: {len(links)}" if len(links) > 1 else ""
        self.a_info.setText("Можно нажимать «Скачать», не дожидаясь анализа" + extra)
        self.analysis.setVisible(True)
        if first not in self._analysis:
            self.runner.analyze(first)
        else:
            cached = self._analysis[first]
            if isinstance(cached, str):
                self._on_analysis_failed(first, cached)
            else:
                self._on_analysis(first, cached)

    def _on_analysis(self, url: str, res: ResolvedLink) -> None:
        self._analysis[url] = res
        links = self._links()
        if not links or links[0] != url:
            return
        cls = find_provider(url)
        self.a_badge.set(cls.badge, cls.color)
        kind = "Папка" if res.kind == LinkKind.FOLDER else "Файл"
        self.a_title.setText(f"{kind}: {res.title}")
        parts = [res.provider_title]
        if res.total_size:
            parts.append(fmt.size(res.total_size))
        if res.file_count:
            parts.append(f"{res.file_count} {fmt.plural(res.file_count, 'файл', 'файла', 'файлов')}")
        if res.archive_only:
            parts.append("скачается архивом и распакуется")
        parts.append("доступно для скачивания ✓")
        if len(links) > 1:
            parts.append(f"ссылок: {len(links)}")
        self.a_info.setText(" · ".join(parts))

    def _on_analysis_failed(self, url: str, msg: str) -> None:
        self._analysis[url] = msg
        links = self._links()
        if links and links[0] == url:
            self.a_info.setText(msg)

    # ------------------------------------------------------------------ команды
    def _pick_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Куда сохранить", self.folder.text())
        if d:
            self.folder.setText(d)
            self.s.save_dir = d
            self.store.save()

    def _download(self) -> None:
        links = self._links()
        if not links:
            self.sticker("Сначала вставьте ссылку")
            self.link.setFocus()
            return
        folder = Path(self.folder.text())
        self.s.save_dir = str(folder)
        self.store.save()
        for url in links:
            self._add_job(url, folder)
        self.link.clear()
        self.analysis.setVisible(False)
        self.sticker("Поехали!" if len(links) == 1 else f"В очереди: {len(links)}", accent=True, hold=1600)
        self.logo.bounce()

    def _add_job(self, url: str, folder: Path) -> None:
        mgr = self.runner.manager

        async def add() -> str:
            return mgr.add(url, folder)

        self.runner.submit(add())

    def _menu(self) -> None:
        m = QMenu(self)
        m.addAction("Настройки", self._settings)
        m.addAction("История загрузок", self._history)
        m.addAction("Импорт ссылок из TXT…", self._import_txt)
        m.addSeparator()
        m.addAction("Открыть папку загрузок", lambda: self._open_path(Path(self.folder.text())))
        m.exec(self.gear.mapToGlobal(self.gear.rect().bottomLeft()))

    def _settings(self) -> None:
        dlg = SettingsDialog(self.s, self.palette_, self)
        if dlg.exec():
            new = dlg.result_settings()
            self.store.settings = new
            self.s = new
            self.store.save()
            self.runner.call(self.runner.manager.apply_settings, new)
            self.notifier.enabled = new.notifications
            if new.save_dir:
                self.folder.setText(new.save_dir)
            self._apply_theme()
            self.sticker("Сохранено")

    def _history(self) -> None:
        dlg = HistoryDialog(self.runner.manager.jobs_repo, self.palette_, self)
        dlg.redownload.connect(lambda url, folder: self._add_job(url, Path(folder)))
        dlg.exec()

    def _import_txt(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт ссылок", "", "Текст (*.txt);;Все файлы (*)")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            self.sticker("Не удалось прочитать файл")
            return
        links = extract_links(text)
        if not links:
            self.sticker("В файле нет ссылок")
            return
        self.link.setPlainText("\n".join(links))
        self.sticker(f"Найдено ссылок: {len(links)}")

    def _open_path(self, p: Path) -> None:
        """Открывает папку в Проводнике. Скачанные программы никогда не запускаются автоматически."""
        if sys.platform != "win32":
            return
        if p.is_file():
            subprocess.Popen(["explorer", "/select,", str(p)], shell=False)  # noqa: S603, S607
        elif p.exists():
            os.startfile(str(p))  # noqa: S606 — папка, не файл
        elif p.parent.exists():
            os.startfile(str(p.parent))  # noqa: S606

    # ------------------------------------------------------------------ события и обновление
    def _tick(self) -> None:
        snaps = self.runner.manager.snapshots()
        seen = set()
        for s in snaps:
            seen.add(s.job_id)
            card = self.cards.get(s.job_id)
            if card is None:
                card = self._make_card(s.job_id)
            rt = self.runner.manager.jobs.get(s.job_id)
            badge = ("?", brand.KHAKI)
            if rt:
                try:
                    cls = find_provider(rt.url)
                    badge = (cls.badge, cls.color)
                except Exception:  # noqa: BLE001, S110
                    pass
            card.update_from(s, badge)
            if card.details_open:
                card.set_logs(self.runner.manager.job_logs(s.job_id))
        for jid in list(self.cards):
            if jid not in seen:
                self.cards.pop(jid).deleteLater()
        self.empty.setVisible(not self.cards)
        active = [s for s in snaps if s.status in ACTIVE]
        if active:
            total_speed = sum(s.speed for s in active)
            self.tray.setToolTip(f"{APP_NAME}\nАктивных загрузок: {len(active)} · {fmt.speed(total_speed)}")
        else:
            self.tray.setToolTip(APP_NAME)

    def _make_card(self, job_id: str) -> JobCard:
        card = JobCard(job_id, self.palette_)
        m = self.runner.manager
        card.pause_clicked.connect(lambda j: self.runner.call(m.pause, j))
        card.resume_clicked.connect(lambda j: self.runner.call(m.resume, j))
        card.cancel_clicked.connect(lambda j: self.runner.call(m.cancel, j))
        card.retry_clicked.connect(lambda j: self.runner.call(m.retry, j))
        card.remove_clicked.connect(lambda j: self.runner.call(m.remove, j))
        card.open_clicked.connect(self._open_job)
        card.logs_requested.connect(lambda j: card.set_logs(m.job_logs(j)))
        self.jobs_layout.insertWidget(0, card)
        self.cards[job_id] = card
        return card

    def _open_job(self, job_id: str) -> None:
        rt = self.runner.manager.jobs.get(job_id)
        if rt:
            self._open_path(rt.output or rt.save_dir)

    def _on_event(self, kind: str, job_id: str, data: dict) -> None:
        if kind == "done":
            rt = self.runner.manager.jobs.get(job_id)
            took = fmt.duration((rt.finished or 0) - rt.started) if rt else ""
            size = fmt.size(rt.downloaded_base + rt.session_bytes) if rt else ""
            self.sticker(f"Готово! {data.get('title', '')}", accent=True, hold=3500)
            self.logo.bounce()
            self.notifier.notify("Загрузка завершена", f"{data.get('title', '')}\n{size} за {took}")
            self._maybe_shutdown()
        elif kind == "failed":
            self.notifier.notify("Загрузка не удалась", f"{data.get('title', '')}\n{data.get('message', '')}",
                                 error=True)

    def _maybe_shutdown(self) -> None:
        if not self.s.shutdown_when_done or self._shutdown_armed or sys.platform != "win32":
            return
        if any(s.status in ACTIVE or s.status == JobStatus.PAUSED for s in self.runner.manager.snapshots()):
            return
        self._shutdown_armed = True
        self.s.shutdown_when_done = False  # срабатывает один раз
        self.store.save()
        subprocess.Popen(["shutdown", "/s", "/t", "60", "/c", "Загрузки завершены — компьютер выключится через минуту."],  # noqa: S603, S607
                         shell=False)
        self.cancel_shutdown.setVisible(True)
        self.notifier.notify("Выключение через минуту", "Отменить можно в меню значка в трее.")

    def _abort_shutdown(self) -> None:
        subprocess.Popen(["shutdown", "/a"], shell=False)  # noqa: S603, S607
        self.cancel_shutdown.setVisible(False)
        self._shutdown_armed = False

    def _clipboard_changed(self) -> None:
        if not self.s.watch_clipboard:
            return  # без согласия пользователя буфер не читаем
        text = QApplication.clipboard().text()
        if text == self._last_clip:
            return
        self._last_clip = text
        links = [u for u in extract_links(text) if looks_like_cloud(u)]
        if not links:
            return
        if self.s.auto_start:
            for u in links:
                self._add_job(u, Path(self.folder.text()))
            self.notifier.notify("Ссылка из буфера", f"Начинаю скачивание: {len(links)}")
        elif not self.link.toPlainText().strip():
            self.link.setPlainText("\n".join(links))
            self.sticker("Нашёл ссылку в буфере обмена")

    # ------------------------------------------------------------------ окно
    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if e.mimeData().hasText() or e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        md = e.mimeData()
        text = md.text() if md.hasText() else ""
        if md.hasUrls():
            local = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile().lower().endswith(".txt")]
            if local:
                text = Path(local[0]).read_text(encoding="utf-8", errors="replace")
            else:
                text = "\n".join(u.toString() for u in md.urls()) or text
        links = extract_links(text)
        if links:
            self.link.setPlainText("\n".join(links))
            self.logo.bounce()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e: QCloseEvent) -> None:  # noqa: N802
        if self.s.minimize_to_tray and QSystemTrayIcon.isSystemTrayAvailable() and not getattr(self, "_quitting", False):
            e.ignore()
            self.hide()
            if any(s.status in ACTIVE for s in self.runner.manager.snapshots()):
                self.notifier.notify(APP_NAME, "Загрузки продолжаются в фоне. Значок — в трее.")
            return
        self._quitting = True
        e.accept()
        QApplication.instance().quit()

    def _quit(self) -> None:
        self._quitting = True
        self.close()
