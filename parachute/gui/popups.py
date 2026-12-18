"""Clean pop-ups: command preview, confirm, questions, typed commands, notices, toasts.

All are rounded white cards near the top of the screen. Those that need an answer take the
keyboard (Enter / Esc) so keys never reach the app below; afterwards focus goes back.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget)

from parachute.gui import anim, theme, win

RADIUS = 18
WIDTH = 464   # window width; the visible card is 440 wide, like the bar
GAP = 6


class Stack:
    """Keeps the bar and the cards in one clean column at the top: nothing overlaps."""

    open: list = []
    top: Callable[[], int] | None = None  # set by the app: where the first card may start

    @classmethod
    def first_y(cls) -> int:
        if cls.top is not None:
            try:
                return cls.top()
            except Exception:
                pass
        return QApplication.primaryScreen().availableGeometry().top() + 8

    @classmethod
    def ordered(cls) -> list:
        return sorted(cls.open, key=lambda c: isinstance(c, Toast))  # messages under questions

    @classmethod
    def target(cls, card) -> "QPoint":
        from PySide6.QtCore import QPoint

        screen = QApplication.primaryScreen().availableGeometry()
        y = cls.first_y()
        for c in cls.ordered():
            if c is card:
                break
            y += c.height() - 24 + GAP  # the windows overlap only by their transparent shadow edge
        return QPoint(screen.center().x() - card.width() // 2, y)

    @classmethod
    def relayout(cls) -> None:
        for c in list(cls.open):
            try:
                anim.glide(c, cls.target(c))
            except RuntimeError:  # already deleted
                cls.open.remove(c)


class Card(QWidget):
    """Frameless rounded card. Subclasses fill self.body (a QVBoxLayout)."""

    finished = Signal(object)

    def __init__(self, width: int = WIDTH, *, takes_focus: bool = False, top_offset: int = 70,
                 click_through: bool = False):
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        if not takes_focus:
            flags |= Qt.WindowType.WindowDoesNotAcceptFocus
        if click_through:  # clicks go to the app underneath (the agent may click there)
            flags |= Qt.WindowType.WindowTransparentForInput
        super().__init__(None, flags)
        self.takes_focus = takes_focus
        self.top_offset = top_offset
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if not takes_focus:
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(width)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(30, 26, 30, 24)
        self.body.setSpacing(10)
        self._done = False
        self._previous_fg = 0

    def label(self, text: str, size: float = 10.5, *, bold: bool = False, soft: bool = False,
              wrap: bool = True) -> QLabel:
        lab = QLabel(text)
        lab.setFont(theme.font(size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal))
        lab.setWordWrap(wrap)
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        lab.setStyleSheet(f"color: {'#606878' if soft else '#181c26'}; background: transparent;")
        self.body.addWidget(lab)
        return lab

    def buttons(self, *specs: tuple[str, bool, Callable[[], None]]) -> list[QPushButton]:
        row = QHBoxLayout()
        row.addStretch(1)
        out = []
        for text, primary, fn in specs:
            b = QPushButton(text)
            b.setFont(theme.font(10, QFont.Weight.DemiBold))
            b.setStyleSheet(theme.qss_button(primary))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(fn)
            row.addWidget(b)
            out.append(b)
        self.body.addLayout(row)
        return out

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(12, 10, -12, -14)
        for i, a in enumerate((22, 14, 7)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, a))
            p.drawRoundedRect(r.adjusted(-2 - i * 2, -1 - i, 2 + i * 2, 4 + i * 2), RADIUS + i * 2, RADIUS + i * 2)
        p.setBrush(theme.CARD)
        p.setPen(QPen(QColor(24, 28, 38, 18), 1))
        p.drawRoundedRect(r, RADIUS, RADIUS)
        self.paint_extra(p, r)
        p.end()

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        pass

    def present(self) -> None:
        self.adjustSize()
        if self.takes_focus:
            self._previous_fg = win.foreground()
        Stack.open.append(self)
        anim.appear(self, Stack.target(self))
        Stack.relayout()
        if self.takes_focus:
            win.bring_to_front(self)

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    def finish(self, result) -> None:
        if self._done:
            return
        self._done = True
        if self in Stack.open:
            Stack.open.remove(self)
        if self.takes_focus:
            win.restore_foreground(self._previous_fg)
        self.finished.emit(result)
        anim.vanish(self, self.deleteLater)
        Stack.relayout()


class PreviewCard(Card):
    """'open Notepad' starts by itself when the countdown ends. Esc (anywhere) or Cancel stops it."""

    def __init__(self, command: str, heard: str, seconds: float):
        super().__init__(WIDTH)
        self.body.setContentsMargins(30, 26, 96, 34)  # room for the countdown and progress line
        self.seconds = max(0.1, seconds)
        self.left = self.seconds
        self.label("Starting soon", 9, soft=True)
        self.label(f"“{command}”", 13, bold=True)
        if heard:
            self.label(f"Heard: “{heard}”", 9, soft=True)
        self.label("Press Esc or Cancel to stop it.", 9, soft=True)
        row = self.buttons(("Cancel  (Esc)", False, lambda: self.finish(False)))
        row[0].setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._timer = QTimer(self, interval=40, timeout=self._tick)
        self._timer.start()

    def _tick(self) -> None:
        self.left -= 0.04
        self.update()
        if self.left <= 0:
            self._timer.stop()
            self.finish(True)

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        import math

        frac = max(0.0, min(1.0, 1 - self.left / self.seconds))
        # countdown ring with the seconds left
        c = QRectF(r.right() - 82, r.top() + 24, 52, 52)
        p.setPen(QPen(QColor(56, 132, 255, 45), 4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c)
        pen = QPen(theme.ACCENT, 4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(c, 90 * 16, -int(360 * 16 * (1 - frac)))
        p.setPen(theme.INK)
        p.setFont(theme.font(15, QFont.Weight.DemiBold))
        p.drawText(c, Qt.AlignmentFlag.AlignCenter, str(max(1, math.ceil(self.left))))
        bar = QRectF(r.left() + 24, r.bottom() - 12, (r.width() - 48), 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(56, 132, 255, 40))
        p.drawRoundedRect(bar, 1.5, 1.5)
        p.setBrush(theme.ACCENT)
        p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * frac, 3), 1.5, 1.5)


class ConfirmCard(Card):
    """'Allow this step?' Enter allows, Esc refuses."""

    def __init__(self, what: str, why: str):
        super().__init__(WIDTH, takes_focus=True)
        self.label("Allow this step?", 13, bold=True)
        self.label(what, 10.5)
        if why:
            self.label(f"Why Parachute asks: {why}", 9, soft=True)
        self.buttons(("Don't allow  (Esc)", False, lambda: self.finish(False)),
                     ("Allow  (Enter)", True, lambda: self.finish(True)))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish(True)
        elif e.key() == Qt.Key.Key_Escape:
            self.finish(False)

    def closeEvent(self, e):
        self.finish(False)


class InputCard(Card):
    """A question from Parachute (or a typed command). Returns the text, '' = stop."""

    def __init__(self, title: str, prompt: str, placeholder: str, ok: str, cancel: str):
        super().__init__(WIDTH, takes_focus=True)
        self.label(title, 13, bold=True)
        if prompt:
            self.label(prompt, 10.5)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.edit.setFont(theme.font(11))
        self.edit.setStyleSheet("QLineEdit{border:1px solid rgba(24,28,38,0.14);border-radius:10px;padding:9px 12px;"
                                "background:white;color:#181c26}QLineEdit:focus{border:1px solid #3884ff}")
        self.edit.returnPressed.connect(lambda: self.finish(self.edit.text().strip()))
        self.body.addWidget(self.edit)
        self.buttons((cancel, False, lambda: self.finish("")), (ok, True, lambda: self.finish(self.edit.text().strip())))

    def present(self) -> None:
        super().present()
        self.edit.setFocus()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.finish("")


class NoticeCard(Card):
    """Information or a yes/no choice, e.g. the open-mode warning or sign-in."""

    def __init__(self, title: str, text: str, ok: str = "OK", cancel: str | None = None, width: int = WIDTH):
        super().__init__(width, takes_focus=True)
        self.label(title, 13, bold=True)
        self.label(text, 10.5)
        specs = []
        if cancel:
            specs.append((cancel, False, lambda: self.finish(False)))
        specs.append((ok, True, lambda: self.finish(True)))
        self.buttons(*specs)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish(True)
        elif e.key() == Qt.Key.Key_Escape:
            self.finish(False)


class ConsentCard(Card):
    """First-run notice: what leaves this PC. Nothing is sent until you agree."""

    def __init__(self, notice: str):
        super().__init__(620, takes_focus=True)
        self.label("Before you start", 14, bold=True)
        self.label("Please read what Parachute sends, and what never leaves your PC.", 10.5, soft=True)
        text = QTextBrowser()
        text.setPlainText(notice.strip("\n").replace("=" * 66 + "\n", "").replace("=" * 66, ""))
        text.setFont(theme.font(9.5))
        text.setMinimumHeight(360)
        text.setStyleSheet("QTextBrowser{border:none;background:rgba(24,28,38,0.04);border-radius:12px;"
                           "padding:10px;color:#181c26}")
        self.body.addWidget(text)
        self.buttons(("Quit", False, lambda: self.finish(False)), ("I agree", True, lambda: self.finish(True)))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.finish(False)


class Toast(Card):
    """A short message under the pill that fades away by itself."""

    def __init__(self, text: str, kind: str = "info", seconds: float = 4.5):
        super().__init__(WIDTH, click_through=True)
        self.body.setContentsMargins(50, 20, 30, 22)
        self.kind = kind
        self.label(text, 10)
        QTimer.singleShot(int(seconds * 1000), lambda: self.finish(None))

    def paint_extra(self, p: QPainter, r: QRectF) -> None:
        color = {"ok": theme.OK, "warn": theme.WARN, "error": theme.DANGER}.get(self.kind, theme.ACCENT)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QRectF(r.left() + 20, r.center().y() - 4, 8, 8))
