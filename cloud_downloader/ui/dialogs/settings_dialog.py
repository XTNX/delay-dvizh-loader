"""Настройки: три режима (Автоматический / Максимальная скорость / Ручной) и умные функции."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...app.config import MODE_AUTO, MODE_MANUAL, MODE_MAX, Settings
from ...engines.aria2_engine import find_aria2
from ..themes import brand


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, palette: brand.Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(520)
        self.setStyleSheet(f"QDialog {{ background: {palette.bg}; }}")
        self.s = replace(settings)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        head = QLabel("Настройки")
        head.setFont(brand.head_font(34))
        lay.addWidget(head)
        hint = QLabel("По умолчанию всё подобрано автоматически — менять ничего не обязательно.")
        hint.setFont(brand.hand_font(17))
        hint.setWordWrap(True)
        lay.addWidget(hint)

        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # --- Скорость
        speed = QWidget()
        sl = QVBoxLayout(speed)
        self.mode_group = QButtonGroup(self)
        modes = [
            (MODE_AUTO, "Автоматический", "Приложение само подбирает число соединений и файлов."),
            (MODE_MAX, "Максимальная скорость", "Смелее наращивает параллельность — в пределах сервера и ПК."),
            (MODE_MANUAL, "Ручной", "Все параметры задаёте вы."),
        ]
        self.mode_buttons: dict[str, QRadioButton] = {}
        for key, title, desc in modes:
            rb = QRadioButton(title)
            rb.setFont(brand.body_font(15, brand.QFont.Weight.Bold))
            self.mode_group.addButton(rb)
            self.mode_buttons[key] = rb
            sl.addWidget(rb)
            d = QLabel(desc)
            d.setObjectName("muted")
            d.setContentsMargins(30, 0, 0, 6)
            sl.addWidget(d)
        self.mode_buttons.get(self.s.mode, self.mode_buttons[MODE_AUTO]).setChecked(True)

        self.manual = QWidget()
        form = QFormLayout(self.manual)
        self.connections = self._spin(1, 32, self.s.connections)
        self.parallel = self._spin(1, 32, self.s.max_parallel_files)
        self.segment = self._spin(1, 256, self.s.segment_mb, " МБ")
        self.timeout = self._spin(5, 300, self.s.timeout_s, " с")
        self.retries = self._spin(1, 50, self.s.retries)
        self.engine = QComboBox()
        self.engine.addItem("Собственный (рекомендуется)", "auto")
        aria = find_aria2()
        self.engine.addItem("aria2" + ("" if aria else " — не найден"), "aria2")
        self.engine.setCurrentIndex(1 if self.s.engine == "aria2" else 0)
        self.proxy = QLineEdit(self.s.proxy)
        self.proxy.setPlaceholderText("http://адрес:порт (пусто — системный)")
        self.prealloc = QCheckBox("Выделять место под файл заранее")
        self.prealloc.setChecked(self.s.preallocate)
        form.addRow("Соединений на файл", self.connections)
        form.addRow("Файлов одновременно", self.parallel)
        form.addRow("Размер сегмента", self.segment)
        form.addRow("Таймаут", self.timeout)
        form.addRow("Повторных попыток", self.retries)
        form.addRow("Сетевой движок", self.engine)
        form.addRow("Прокси", self.proxy)
        form.addRow("", self.prealloc)
        sl.addWidget(self.manual)
        sl.addStretch(1)
        self.mode_group.buttonToggled.connect(lambda *_: self._sync())
        tabs.addTab(speed, "Скорость")

        # --- Общие
        gen = QWidget()
        gl = QFormLayout(gen)
        dir_row = QHBoxLayout()
        self.save_dir = QLineEdit(self.s.save_dir)
        self.save_dir.setPlaceholderText("Системная папка «Загрузки»")
        pick = QPushButton("Выбрать…")
        pick.setObjectName("ghost")
        pick.clicked.connect(self._pick_dir)
        dir_row.addWidget(self.save_dir, 1)
        dir_row.addWidget(pick)
        gl.addRow("Папка сохранения", dir_row)
        self.limit = self._spin(0, 10_000_000, self.s.speed_limit_kbps, " КБ/с")
        self.limit.setSpecialValueText("без ограничения")
        gl.addRow("Ограничение скорости", self.limit)
        self.conflict = QComboBox()
        for key, title in (("rename", "Переименовать: «файл (2)»"), ("skip", "Пропустить"),
                           ("overwrite", "Перезаписать")):
            self.conflict.addItem(title, key)
        self.conflict.setCurrentIndex(max(0, self.conflict.findData(self.s.on_conflict)))
        gl.addRow("Если имя занято", self.conflict)
        self.theme = QComboBox()
        for key, title in (("system", "Как в Windows"), ("light", "Светлая (кремовая)"), ("dark", "Тёмная (хаки)")):
            self.theme.addItem(title, key)
        self.theme.setCurrentIndex(max(0, self.theme.findData(self.s.theme)))
        gl.addRow("Тема", self.theme)
        self.verify = QCheckBox("Проверять контрольные суммы")
        self.verify.setChecked(self.s.verify_checksums)
        self.extract = QCheckBox("Распаковывать скачанные архивы папок")
        self.extract.setChecked(self.s.auto_extract)
        gl.addRow("", self.verify)
        gl.addRow("", self.extract)
        tabs.addTab(gen, "Общие")

        # --- Удобство
        smart = QWidget()
        ml = QVBoxLayout(smart)
        self.clip = QCheckBox("Замечать облачные ссылки в буфере обмена")
        self.clip.setChecked(self.s.watch_clipboard)
        self.autostart = QCheckBox("Начинать скачивание сразу после вставки ссылки")
        self.autostart.setChecked(self.s.auto_start)
        self.tray = QCheckBox("Сворачивать в трей при закрытии окна")
        self.tray.setChecked(self.s.minimize_to_tray)
        self.notify = QCheckBox("Показывать уведомления Windows")
        self.notify.setChecked(self.s.notifications)
        self.intro = QCheckBox("Показывать заставку с логотипом при запуске")
        self.intro.setChecked(self.s.show_intro)
        self.shutdown = QCheckBox("Выключить компьютер, когда все загрузки завершатся")
        self.shutdown.setChecked(self.s.shutdown_when_done)
        for w in (self.clip, self.autostart, self.tray, self.notify, self.intro, self.shutdown):
            ml.addWidget(w)
        note = QLabel("Буфер обмена не отслеживается, пока вы сами не включите первую галочку. "
                      "Выключение компьютера срабатывает один раз и предупреждает за минуту.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        ml.addWidget(note)
        ml.addStretch(1)
        tabs.addTab(smart, "Удобство")

        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("Сохранить")
        ok.setObjectName("ghost")
        ok.setStyleSheet(f"QPushButton {{ background: {brand.ORANGE}; color: {brand.KHAKI}; border: none; "
                         f"border-radius: 14px; padding: 10px 22px; font-weight: 800; }}")
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)
        self._sync()

    def _spin(self, lo: int, hi: int, val: int, suffix: str = "") -> QSpinBox:
        s = QSpinBox()
        s.setRange(lo, hi)
        s.setValue(val)
        s.setSuffix(suffix)
        return s

    def _pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Папка сохранения", self.save_dir.text())
        if d:
            self.save_dir.setText(d)

    def _sync(self) -> None:
        self.manual.setEnabled(self.mode_buttons[MODE_MANUAL].isChecked())

    def result_settings(self) -> Settings:
        s = self.s
        s.mode = next(k for k, b in self.mode_buttons.items() if b.isChecked())
        s.connections = self.connections.value()
        s.max_parallel_files = self.parallel.value()
        s.segment_mb = self.segment.value()
        s.timeout_s = self.timeout.value()
        s.retries = self.retries.value()
        s.engine = self.engine.currentData()
        s.proxy = self.proxy.text().strip()
        s.preallocate = self.prealloc.isChecked()
        s.save_dir = self.save_dir.text().strip()
        s.speed_limit_kbps = self.limit.value()
        s.on_conflict = self.conflict.currentData()
        s.theme = self.theme.currentData()
        s.verify_checksums = self.verify.isChecked()
        s.auto_extract = self.extract.isChecked()
        s.watch_clipboard = self.clip.isChecked()
        s.auto_start = self.autostart.isChecked()
        s.minimize_to_tray = self.tray.isChecked()
        s.notifications = self.notify.isChecked()
        s.show_intro = self.intro.isChecked()
        s.shutdown_when_done = self.shutdown.isChecked()
        return s
