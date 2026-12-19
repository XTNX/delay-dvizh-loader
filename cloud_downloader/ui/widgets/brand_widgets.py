"""Фирменные виджеты: значок-логотип с анимацией из финального ролика, «рифлёная» кнопка-картон,
наклейка-облачко (как плашки с никами в ролике) и карточка с мягкой тенью хаки."""

from __future__ import annotations

import math

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QParallelAnimationGroup,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSequentialAnimationGroup,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QFrame, QGraphicsDropShadowEffect, QWidget

from ..themes import brand


def soft_shadow(w: QWidget, palette: brand.Palette, blur: int = 28, dy: int = 8) -> None:
    """Тень как в Cutroom: цвет хаки ~28 %, размытие, смещение вниз."""
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(palette.shadow)
    w.setGraphicsEffect(eff)


class LogoBadge(QWidget):
    """Круглый значок «ДЕЛАЙ ДВИЖ».

    Вступление повторяет финальную анимацию: значок влетает с вращением и смазом и «пружинит»
    (кривая eback). В покое логотип стоит ровно — по брендбуку его не поворачивают и не искажают;
    вращение — только как движение в анимации. Размер не меньше 32 px.
    """

    def __init__(self, size: int = 56, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._px = QPixmap(str(brand.resources_dir() / "logo.png"))
        self._size = max(32, size)
        self.setFixedSize(self._size + 12, self._size + 12)
        self._angle = 0.0
        self._scale = 1.0
        self._blur = 0.0
        self._opacity = 1.0
        self._anim: QParallelAnimationGroup | QSequentialAnimationGroup | None = None

    def _get_angle(self) -> float:
        return self._angle

    def _set_angle(self, v: float) -> None:
        self._angle = v
        self.update()

    def _get_scale(self) -> float:
        return self._scale

    def _set_scale(self, v: float) -> None:
        self._scale = v
        self.update()

    def _get_blur(self) -> float:
        return self._blur

    def _set_blur(self, v: float) -> None:
        self._blur = v
        self.update()

    def _get_opacity(self) -> float:
        return self._opacity

    def _set_opacity(self, v: float) -> None:
        self._opacity = v
        self.update()

    angle = Property(float, _get_angle, _set_angle)
    scale = Property(float, _get_scale, _set_scale)
    blur = Property(float, _get_blur, _set_blur)
    opacity = Property(float, _get_opacity, _set_opacity)

    def play_intro(self, duration: int = 1300) -> None:
        """Влёт с оборотом и смазом, затем пружинистая посадка — как в финальном ролике."""
        g = QParallelAnimationGroup(self)
        spin = QPropertyAnimation(self, b"angle")
        spin.setStartValue(-540.0)
        spin.setEndValue(0.0)
        spin.setDuration(duration)
        spin.setEasingCurve(QEasingCurve.Type.OutQuart)
        sc = QPropertyAnimation(self, b"scale")
        sc.setStartValue(0.35)
        sc.setEndValue(1.0)
        sc.setDuration(int(duration * 0.75))
        sc.setEasingCurve(brand.eback())
        bl = QPropertyAnimation(self, b"blur")
        bl.setStartValue(1.0)
        bl.setEndValue(0.0)
        bl.setDuration(int(duration * 0.8))
        bl.setEasingCurve(brand.eout())
        op = QPropertyAnimation(self, b"opacity")
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        op.setDuration(250)
        for a in (spin, sc, bl, op):
            g.addAnimation(a)
        self._anim = g
        g.start()

    def bounce(self) -> None:
        """Короткий «пружинящий» отклик (успешная загрузка, вставка ссылки)."""
        seq = QSequentialAnimationGroup(self)
        up = QPropertyAnimation(self, b"scale")
        up.setStartValue(1.0)
        up.setEndValue(1.12)
        up.setDuration(140)
        up.setEasingCurve(brand.eout())
        down = QPropertyAnimation(self, b"scale")
        down.setStartValue(1.12)
        down.setEndValue(1.0)
        down.setDuration(420)
        down.setEasingCurve(brand.eback())
        seq.addAnimation(up)
        seq.addAnimation(down)
        self._anim = seq
        seq.start()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        c = QPointF(self.width() / 2, self.height() / 2)
        s = self._size * self._scale
        # Смаз движения: несколько полупрозрачных копий по дуге вращения.
        trails = int(self._blur * 6)
        for i in range(trails, -1, -1):
            p.save()
            p.translate(c)
            p.rotate(self._angle + i * 14 * self._blur)
            p.setOpacity(self._opacity * (1.0 if i == 0 else 0.18 * (1 - i / (trails + 1))))
            # Кремовый ободок значка, как в финальном ролике (виден и на тёмной теме).
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(brand.CREAM))
            p.drawEllipse(QRectF(-s / 2 - 3, -s / 2 - 3, s + 6, s + 6))
            p.drawPixmap(QRectF(-s / 2, -s / 2, s, s), self._px, QRectF(self._px.rect()))
            p.restore()


class CorrugatedButton(QAbstractButton):
    """Большая кнопка «Скачать»: оранжевый «рифлёный картон» из ролика, текст хаки жирно (≥24 px)."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(64)
        self._shift = 0.0
        self._press = 0.0
        self._timer = QTimer(self, interval=33, timeout=self._tick)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _tick(self) -> None:
        self._shift = (self._shift + 0.6) % 6
        self.update()

    def enterEvent(self, e) -> None:  # noqa: N802
        self._timer.start()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._timer.stop()
        super().leaveEvent(e)

    def _get_press(self) -> float:
        return self._press

    def _set_press(self, v: float) -> None:
        self._press = v
        self.update()

    press = Property(float, _get_press, _set_press)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        a = QPropertyAnimation(self, b"press", self)
        a.setEndValue(1.0)
        a.setDuration(90)
        a.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        a = QPropertyAnimation(self, b"press", self)
        a.setEndValue(0.0)
        a.setDuration(380)
        a.setEasingCurve(brand.eback())
        a.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        super().mouseReleaseEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        k = 1 - 0.03 * self._press
        r = QRectF(r.center().x() - r.width() * k / 2, r.center().y() - r.height() * k / 2, r.width() * k,
                   r.height() * k)
        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        enabled = self.isEnabled()
        base = QColor(brand.ORANGE if enabled else "#D9B38C")
        p.fillPath(path, base)
        p.save()
        p.setClipPath(path)
        # Рифление: тонкие вертикальные рёбра светлее/темнее, как у картона в ролике.
        light, dark = QColor(255, 255, 255, 26), QColor(69, 67, 53, 30)
        x = r.left() - 6 + self._shift
        while x < r.right():
            p.fillRect(QRectF(x, r.top(), 1.4, r.height()), light)
            p.fillRect(QRectF(x + 2.2, r.top(), 1.2, r.height()), dark)
            x += 6
        # Мягкое затемнение к низу — объём картона.
        p.fillRect(QRectF(r.left(), r.center().y(), r.width(), r.height() / 2), QColor(69, 67, 53, 18))
        p.restore()
        if self.hasFocus():
            p.setPen(QPen(QColor(brand.KHAKI), 2))
            p.drawPath(path)
        p.setPen(QColor(brand.KHAKI))
        p.setFont(brand.head_font(32))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text())

    def sizeHint(self):  # noqa: D102
        from PySide6.QtCore import QSize

        return QSize(240, 64)


class Sticker(QWidget):
    """Наклейка-облачко с хвостиком (как плашки с никами в конце ролика): выскакивает с наклоном и
    выпрямляется (eback), держится и плавно исчезает."""

    clicked = Signal()

    def __init__(self, text: str, palette: brand.Palette, parent: QWidget, accent: bool = False) -> None:
        super().__init__(parent)
        self.text = text
        self.p = palette
        self.accent = accent
        self._t = 0.0
        self._tilt = -9.0
        self._alpha = 1.0
        f = brand.hand_font(19)
        fm = QFontMetrics(f)
        w = min(parent.width() - 40, fm.horizontalAdvance(text) + 48)
        lines = max(1, math.ceil((fm.horizontalAdvance(text) + 48) / max(1, w)))
        self.resize(w, 26 + lines * fm.height() + 14)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def _get_t(self) -> float:
        return self._t

    def _set_t(self, v: float) -> None:
        self._t = v
        self.update()

    def _get_alpha(self) -> float:
        return self._alpha

    def _set_alpha(self, v: float) -> None:
        self._alpha = v
        self.update()

    t = Property(float, _get_t, _set_t)
    alpha = Property(float, _get_alpha, _set_alpha)

    def pop(self, hold_ms: int = 3200) -> None:
        self.show()
        self.raise_()
        seq = QSequentialAnimationGroup(self)
        a = QPropertyAnimation(self, b"t")
        a.setStartValue(0.0)
        a.setEndValue(1.0)
        a.setDuration(520)
        a.setEasingCurve(brand.eback())
        seq.addAnimation(a)
        if hold_ms <= 0:  # постоянная плашка: только «выскочить»
            self._anim = seq
            seq.start()
            return
        seq.addPause(hold_ms)
        fade = QPropertyAnimation(self, b"alpha")
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setDuration(380)
        fade.setEasingCurve(brand.eio())
        seq.addAnimation(fade)
        seq.finished.connect(self.deleteLater)
        seq.start()

    def mousePressEvent(self, _e) -> None:  # noqa: N802
        self.clicked.emit()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._alpha * min(1.0, self._t * 3))
        s = 0.6 + 0.4 * self._t
        tilt = self._tilt * (1 - self._t)
        p.translate(self.width() / 2, self.height() / 2)
        p.rotate(tilt)
        p.scale(s, s)
        p.translate(-self.width() / 2, -self.height() / 2)
        r = QRectF(6, 4, self.width() - 12, self.height() - 18)
        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        tail = QPainterPath()
        tail.moveTo(r.left() + 16, r.bottom() - 2)
        tail.lineTo(r.left() + 10, r.bottom() + 11)
        tail.lineTo(r.left() + 32, r.bottom() - 2)
        path = path.united(tail)
        p.fillPath(path.translated(0, 4), self.p.shadow)
        p.fillPath(path, QColor(brand.ORANGE if self.accent else brand.CREAM))
        p.setPen(QColor(brand.KHAKI))
        p.setFont(brand.hand_font(19))
        p.drawText(r.adjusted(18, 6, -14, -6), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.text)


class Card(QFrame):
    """Карточка-«наклейка»: поверхность со скруглением и мягкой тенью хаки."""

    def __init__(self, palette: brand.Palette, parent: QWidget | None = None, radius: int = 20) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setStyleSheet(f"#card {{ background: {palette.surface}; border-radius: {radius}px; }}")
        soft_shadow(self, palette, blur=26, dy=6)


class ProviderBadge(QWidget):
    """Круглая метка сервиса (своих логотипов сторонних сервисов не рисуем — только буквы и цвет)."""

    def __init__(self, text: str = "", color: str = brand.KHAKI, size: int = 40, parent: QWidget | None = None):
        super().__init__(parent)
        self.text = text
        self.color = color
        self.setFixedSize(size, size)

    def set(self, text: str, color: str) -> None:
        self.text, self.color = text, color
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(self.color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        p.setPen(QColor("#FFFFFF"))
        f = QFont(brand.HEAD)
        f.setPixelSize(int(self.height() * (0.5 if len(self.text) <= 2 else 0.36)))
        f.setWeight(QFont.Weight.ExtraBold)
        p.setFont(f)
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text)


class SpeedGraph(QWidget):
    """График скорости за последние ~2 минуты."""

    def __init__(self, palette: brand.Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.p = palette
        self.samples: list[float] = []
        self.setMinimumHeight(90)

    def push(self, v: float) -> None:
        self.samples.append(v)
        del self.samples[:-240]
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(self.p.line), 1))
        for i in range(1, 4):
            y = r.top() + r.height() * i / 4
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        if len(self.samples) < 2:
            return
        mx = max(self.samples) or 1
        n = len(self.samples)
        path = QPainterPath()
        for i, v in enumerate(self.samples):
            x = r.left() + r.width() * i / (n - 1)
            y = r.bottom() - r.height() * 0.9 * v / mx
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        fill = QPainterPath(path)
        fill.lineTo(r.right(), r.bottom())
        fill.lineTo(r.left(), r.bottom())
        c = QColor(brand.ORANGE)
        c.setAlpha(50)
        p.fillPath(fill, c)
        p.setPen(QPen(QColor(brand.ORANGE), 2))
        p.drawPath(path)
