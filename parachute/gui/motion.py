"""Small hover and press animations (about 140 ms) and the Windows "reduce animations" switch.

Everything here is cheap: an animation only runs while the mouse enters, leaves or presses a
control; nothing ticks in the background.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QPushButton, QSpinBox, QWidget

HOVER_MS = 140


@lru_cache(maxsize=1)
def reduce_motion() -> bool:
    """True when Windows "Animation effects" is off (Settings > Accessibility > Visual effects)."""
    if os.environ.get("PARACHUTE_REDUCE_MOTION"):
        return os.environ["PARACHUTE_REDUCE_MOTION"] not in ("0", "")
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        on = ctypes.c_int(1)
        SPI_GETCLIENTAREAANIMATION = 0x1042
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(on), 0):
            return not on.value
    except Exception:
        pass
    return False


def mix(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t), round(a.alpha() + (b.alpha() - a.alpha()) * t))


class _Tween:
    """A value from 0 to 1 that eases towards a target and calls back on every frame."""

    def __init__(self, owner: QObject, on_value):
        self.value = 0.0
        self.anim = QVariantAnimation(owner)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.anim.valueChanged.connect(self._set)
        self.on_value = on_value

    def _set(self, v) -> None:
        self.value = float(v)
        self.on_value()

    def to(self, target: float, ms: int = HOVER_MS) -> None:
        self.anim.stop()
        if reduce_motion() or ms <= 0:
            self._set(target)
            return
        self.anim.setDuration(ms)
        self.anim.setStartValue(self.value)
        self.anim.setEndValue(float(target))
        self.anim.start()


PRIMARY = (QColor(56, 132, 255), QColor(40, 110, 236), QColor(255, 255, 255))
SECONDARY = (QColor(24, 28, 38, 15), QColor(24, 28, 38, 30), QColor(24, 28, 38))


class Button(QPushButton):
    """A rounded button whose colour and size change smoothly on hover and press."""

    def __init__(self, text: str, primary: bool = False, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.primary = primary
        self.hover = _Tween(self, self.update)
        self.press = _Tween(self, self.update)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setStyleSheet("")

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self.text()) + 36, max(36, fm.height() + 18))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def event(self, e) -> bool:
        t = e.type()
        if t == QEvent.Type.Enter:
            self.hover.to(1)
        elif t == QEvent.Type.Leave:
            self.hover.to(0)
            self.press.to(0, 90)
        elif t == QEvent.Type.MouseButtonPress:
            self.press.to(1, 90)
        elif t == QEvent.Type.MouseButtonRelease:
            self.press.to(0, 120)
        return super().event(e)

    def paintEvent(self, e) -> None:
        base, hover, ink = PRIMARY if self.primary else SECONDARY
        scale = 1 + 0.03 * self.hover.value - 0.05 * self.press.value
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        w, h = r.width() * scale, r.height() * scale
        r = QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(base, hover, self.hover.value))
        p.drawRoundedRect(r, 10 * scale, 10 * scale)
        p.setPen(ink if self.isEnabled() else QColor(150, 150, 150))
        p.setFont(self.font())
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class FieldHover(QObject):
    """Text boxes, drop-downs and checkboxes: the border/background tints smoothly on hover."""

    REST, HOT = QColor(24, 28, 38, 36), QColor(56, 132, 255, 150)

    def __init__(self, widget: QWidget):
        super().__init__(widget)
        self.widget = widget
        self.base = widget.styleSheet()
        self.tween = _Tween(self, self._paint)
        widget.setAttribute(Qt.WidgetAttribute.WA_Hover)
        widget.installEventFilter(self)

    def eventFilter(self, obj, e) -> bool:
        if e.type() == QEvent.Type.Enter:
            self.tween.to(1)
        elif e.type() == QEvent.Type.Leave:
            self.tween.to(0)
        return False

    def _paint(self) -> None:
        c = mix(self.REST, self.HOT, self.tween.value)
        rgba = f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha() / 255:.2f})"
        if isinstance(self.widget, QCheckBox):
            bg = f"rgba(56,132,255,{0.07 * self.tween.value:.3f})"
            css = f"QCheckBox{{background:{bg};border-radius:8px;padding:3px 6px}}"
        else:
            kind = type(self.widget).__name__
            css = f"{kind}{{border:1px solid {rgba}}}" if self.tween.value > 0.01 else ""
        self.widget.setStyleSheet(self.base + css)


def add_hover(*widgets: QWidget) -> None:
    for w in widgets:
        if isinstance(w, (QLineEdit, QComboBox, QSpinBox, QCheckBox)):
            FieldHover(w)
