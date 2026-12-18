"""Sticky notes: answers and things Parachute wants to tell you. They stay on the screen until
you close them (×), you can drag them anywhere, and copy their text.

- They never take the keyboard away from the app you work in.
- While a task runs they step aside (fade out) so they never cover what Parachute clicks,
  and come back when it is done. They are never part of the screenshots sent to the model.
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from parachute.gui import anim, theme, win
from parachute.gui.motion import Button

WIDTH = 380
GAP = 10
RIGHT = 18
TOP = 70
MAX_TEXT = 1500

FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
         | Qt.WindowType.WindowDoesNotAcceptFocus)


class Note(QWidget):
    def __init__(self, board: "Board", title: str, text: str, kind: str = "note"):
        super().__init__(None, FLAGS)
        self.board = board
        self.kind = kind  # note | answer
        self.text = text[:MAX_TEXT]
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedWidth(WIDTH)
        self.moved_by_hand = False
        self._drag: QPoint | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(30, 22, 26, 22)
        box.setSpacing(8)
        head = QHBoxLayout()
        tag = QLabel("Answer" if kind == "answer" else "Note")
        tag.setFont(theme.font(8.5, QFont.Weight.DemiBold))
        tag.setStyleSheet("color:#3884ff;background:transparent")
        head.addWidget(tag, 1)
        self.copy_button = Button("Copy")
        self.copy_button.setFont(theme.font(8.5, QFont.Weight.DemiBold))
        self.copy_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_button.clicked.connect(self.copy)
        head.addWidget(self.copy_button)
        self.close_button = Button("×")
        self.close_button.setFont(theme.font(11, QFont.Weight.DemiBold))
        self.close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_button.setToolTip("Close")
        self.close_button.clicked.connect(self.dismiss)
        head.addWidget(self.close_button)
        box.addLayout(head)
        if title:
            t = QLabel(title)
            t.setWordWrap(True)
            t.setFont(theme.font(11, QFont.Weight.DemiBold))
            t.setStyleSheet("color:#181c26;background:transparent")
            box.addWidget(t)
        body = QLabel(self.text)
        body.setWordWrap(True)
        body.setFont(theme.font(10))
        body.setStyleSheet("color:#2a2f3a;background:transparent")
        body.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(body)
        self.setFixedHeight(max(120, box.totalHeightForWidth(WIDTH)))  # wrapped text fully visible

    # --- actions ---------------------------------------------------------------
    def copy(self) -> None:
        QApplication.clipboard().setText(self.text)
        self.copy_button.setText("Copied")
        QTimer.singleShot(1400, lambda: self.copy_button.setText("Copy"))

    def dismiss(self) -> None:
        self.board.on_touch()
        self.board.remove(self)
        anim.vanish(self, self.deleteLater)

    # --- dragging ----------------------------------------------------------------
    def mousePressEvent(self, e):
        self.board.on_touch()  # a click on a note stops Parachute talking
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self._drag is not None:
            self.moved_by_hand = True
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        self._drag = None

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)  # never in the screenshots for the model

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(12, 10, -12, -14)
        for i, a in enumerate((22, 14, 7)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, a))
            p.drawRoundedRect(r.adjusted(-2 - i * 2, -1 - i, 2 + i * 2, 4 + i * 2), 18 + i * 2, 18 + i * 2)
        p.setBrush(theme.CARD)
        p.setPen(QPen(QColor(24, 28, 38, 18), 1))
        p.drawRoundedRect(r, 18, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.ACCENT)  # a thin blue edge on the left: "from Parachute"
        p.drawRoundedRect(QRectF(r.left() + 8, r.top() + 18, 3, r.height() - 36), 1.5, 1.5)
        p.end()


class Board:
    """All notes, stacked at the top right (until you drag one somewhere else)."""

    def __init__(self):
        self.notes: list[Note] = []
        self.stepped_aside = False
        self.on_touch = lambda: None

    def add(self, title: str, text: str, kind: str = "note") -> Note:
        note = Note(self, title, text, kind)
        self.notes.append(note)
        if not self.stepped_aside:
            anim.appear(note, self._target(note), slide=10)
            self._relayout()
        return note

    def remove(self, note: Note) -> None:
        if note in self.notes:
            self.notes.remove(note)
        self._relayout()

    def step_aside(self) -> None:
        """A task starts: notes fade out so they never cover what Parachute clicks."""
        self.stepped_aside = True
        for n in self.notes:
            anim.vanish(n)

    def come_back(self) -> None:
        if not self.stepped_aside:
            return
        self.stepped_aside = False
        for n in self.notes:
            anim.appear(n, n.pos() if n.moved_by_hand else self._target(n), slide=6)
        self._relayout()

    def _target(self, note: Note) -> QPoint:
        geo = QGuiApplication.primaryScreen().availableGeometry()
        y = geo.top() + TOP
        for n in self.notes:
            if n is note:
                break
            if not n.moved_by_hand:
                y += n.height() - 24 + GAP
        return QPoint(geo.right() - WIDTH - RIGHT, y)

    def _relayout(self) -> None:
        for n in self.notes:
            if not n.moved_by_hand and n.isVisible():
                anim.glide(n, self._target(n))
