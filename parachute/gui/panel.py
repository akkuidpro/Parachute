"""The quick panel: hover over the blue line at the top and it grows into a small panel where you
can type a command (when you can't talk), see what Parachute is doing, pause or resume, and
repeat one of your last commands.

- It opens only on hover (the line itself stays click-through) and never while a task runs.
- It takes the keyboard only when you click into the text box, and gives it back afterwards,
  so the app you work in keeps its focus.
- It closes when the mouse leaves (unless you are typing), on Esc, or when a command starts.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget

from parachute.gui import theme, win
from parachute.gui.motion import Button, reduce_motion

W = 440
MARGIN = 12
OPEN_MS = 320
CLOSE_MS = 180
HOVER_OPEN_S = 0.18     # the mouse rests this long on the line before the panel opens
LEAVE_CLOSE_S = 0.6     # the mouse is away this long before it closes again
HOT_PAD = 16            # px around the line that count as "on it"

FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)


def hot_zone(dot_rect: QRect) -> QRect:
    return dot_rect.adjusted(-HOT_PAD * 2, 0, HOT_PAD * 2, HOT_PAD)


class QuickPanel(QWidget):
    submitted = Signal(str)
    toggled = Signal()

    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(W + 2 * MARGIN)
        self.grow = 0.0  # 0 = the thin line, 1 = the full panel (springy)
        self._previous_fg = 0
        self._closing = False
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._set_grow)
        self._anim.finished.connect(self._anim_done)

        box = QVBoxLayout(self)
        box.setContentsMargins(MARGIN + 18, MARGIN + 14, MARGIN + 18, MARGIN + 16)
        box.setSpacing(10)
        top = QHBoxLayout()
        self.state = QLabel("Listening")
        self.state.setFont(theme.font(10, QFont.Weight.DemiBold))
        self.state.setStyleSheet("color:#181c26;background:transparent")
        top.addWidget(self.state, 1)
        self.pause = Button("Pause")
        self.pause.setFont(theme.font(9, QFont.Weight.DemiBold))
        self.pause.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pause.clicked.connect(self.toggled.emit)
        top.addWidget(self.pause)
        box.addLayout(top)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Type a command and press Enter…")
        self.edit.setFont(theme.font(10.5))
        self.edit.setStyleSheet("QLineEdit{border:1px solid rgba(24,28,38,0.12);border-radius:12px;"
                                "padding:9px 12px;background:rgba(255,255,255,0.9);color:#181c26}"
                                "QLineEdit:focus{border:1px solid #3884ff}")
        self.edit.returnPressed.connect(self._send)
        self.edit.installEventFilter(self)
        box.addWidget(self.edit)
        self.recent_row = QHBoxLayout()
        self.recent_row.setSpacing(6)
        box.addLayout(self.recent_row)
        self._content = [self.state, self.pause, self.edit]
        self._chips: list[Button] = []
        self._fit()

        self._watch = QTimer(self, interval=100, timeout=self._watch_mouse)
        self._away = 0.0

    # --- content -------------------------------------------------------------
    def set_state(self, text: str, listening: bool) -> None:
        self.state.setText(text)
        self.pause.setText("Pause" if listening else "Resume")

    def set_recent(self, commands: list[str]) -> None:
        for c in self._chips:
            c.setParent(None)
            c.deleteLater()
        self._chips = []
        for cmd in commands[:3]:
            label = cmd if len(cmd) <= 34 else cmd[:33] + "…"
            b = Button(label)
            b.setFont(theme.font(8.5))
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setToolTip(cmd)
            b.clicked.connect(lambda _=False, c=cmd: self._run(c))
            self.recent_row.addWidget(b)
            self._chips.append(b)
        if commands:
            self.recent_row.addStretch(1)
        self._fit()

    def _fit(self) -> None:
        """A fixed size measured with everything shown, so the springy painting never jumps."""
        for w in self._content + self._chips:
            w.setVisible(True)
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)
        self.setFixedHeight(self.layout().sizeHint().height())
        self._set_grow(self.grow)

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    # --- open / close ------------------------------------------------------------
    def open_at(self, top_centre: QPoint) -> None:
        if self.isVisible() and not self._closing:
            return
        self._closing = False
        self.move(top_centre.x() - self.width() // 2, top_centre.y())
        self.show()
        self._watch.start()
        self._animate(1.0, OPEN_MS, QEasingCurve.Type.OutBack)

    def close_panel(self) -> None:
        if not self.isVisible() or self._closing:
            return
        self._closing = True
        self._watch.stop()
        if self.edit.hasFocus() or self._previous_fg:
            win.restore_foreground(self._previous_fg)  # the app you were in gets the keyboard back
            self._previous_fg = 0
        self.edit.clear()
        self._animate(0.0, CLOSE_MS, QEasingCurve.Type.InCubic)

    @property
    def is_open(self) -> bool:
        return self.isVisible() and not self._closing

    def _animate(self, to: float, ms: int, curve) -> None:
        self._anim.stop()
        if reduce_motion():
            self._set_grow(to)
            self._anim_done()
            return
        self._anim.setDuration(ms)
        self._anim.setEasingCurve(curve)
        self._anim.setStartValue(self.grow)
        self._anim.setEndValue(to)
        self._anim.start()

    def _set_grow(self, v) -> None:
        self.grow = float(v)
        show = self.grow > 0.55
        for w in self._content + self._chips:
            w.setVisible(show)
        self.update()

    def _anim_done(self) -> None:
        if self._closing and self.grow <= 0.01:
            self.hide()
            self._closing = False

    # --- input -------------------------------------------------------------------
    def eventFilter(self, obj, e) -> bool:
        if obj is self.edit and e.type() == QEvent.Type.MouseButtonPress and not self.isActiveWindow():
            self._previous_fg = win.foreground()  # remember the app, give it back later
            win.bring_to_front(self)
            self.edit.setFocus()
        if obj is self.edit and e.type() == QEvent.Type.KeyPress and e.key() == Qt.Key.Key_Escape:
            self.close_panel()
            return True
        return False

    def _send(self) -> None:
        self._run(self.edit.text().strip())

    def _run(self, command: str) -> None:
        if not command:
            return
        self.close_panel()  # gives the keyboard back to your app before the task starts
        self.submitted.emit(command)

    def _watch_mouse(self) -> None:
        inside = self.geometry().adjusted(-8, -8, 8, 8).contains(QCursor.pos())
        if inside or self.edit.text().strip():
            self._away = 0.0
            return
        self._away += 0.1
        if self._away >= LEAVE_CLOSE_S:
            self.close_panel()

    # --- painting ----------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        g = max(0.0, self.grow)
        full = QRectF(MARGIN, MARGIN, W, self.height() - 2 * MARGIN)
        # from the thin line (34 x 4) to the full panel; OutBack overshoots a little: springy
        w = 34 + (full.width() - 34) * g
        h = 4 + (full.height() - 4) * min(g, 1.04)
        r = QRectF(full.center().x() - w / 2, MARGIN, w, h)
        radius = min(18.0, h / 2)
        alpha = max(0.0, min(1.0, g * 1.6))
        for i, a in enumerate((20, 12, 6)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, int(a * alpha)))
            p.drawRoundedRect(r.adjusted(-1 - i, 1, 1 + i, 2 + i * 2), radius + i, radius + i)
        bg = QColor(theme.CARD)
        bg.setAlpha(int(bg.alpha() * alpha + 200 * (1 - alpha)))
        line = QColor(56, 132, 255)
        p.setBrush(bg if g > 0.15 else line)
        p.setPen(QPen(QColor(24, 28, 38, int(20 * alpha)), 1))
        p.drawRoundedRect(r, radius, radius)
        p.end()


def contains_cursor(rect: QRect, pos: QPoint | None = None) -> bool:
    return hot_zone(rect).contains(pos if pos is not None else QCursor.pos())


class HoverWatch:
    """Polls the mouse 10 times a second (cheap) and opens the panel after a short rest on the line."""

    def __init__(self, dot: QWidget, can_open: Callable[[], bool], open_panel: Callable[[], None]):
        self.dot = dot
        self.can_open = can_open
        self.open_panel = open_panel
        self.rested = 0.0
        self.timer = QTimer(interval=100, timeout=self.tick)
        self.timer.start()

    def tick(self) -> None:
        if not self.dot.isVisible() or not self.can_open():
            self.rested = 0.0
            return
        if contains_cursor(self.dot.frameGeometry()):
            self.rested += 0.1
            if self.rested >= HOVER_OPEN_S:
                self.rested = 0.0
                self.open_panel()
        else:
            self.rested = 0.0
