"""The bar at the top centre of the screen.

It appears only when Parachute is needed: after the wake phrase, while a command is shown or
runs. Otherwise a tiny dot at the top edge says "listening" (nothing at all when paused).
The bar never takes clicks: the agent can click right through it.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import QWidget

from parachute.gui import anim, theme, win

W = 440         # widest the bar gets (logical px); it is as wide as its text needs
H = 38          # one line
H2 = 50         # with a second, smaller line
MIN_W = 150
PAD = 16
STOP = 26       # round stop button while working
ORB_D = 48      # Parachute's orb above the bar
GAP = 6
MARGIN = 14     # room for the soft glow and shadow
TOP = 6         # distance from the top of the screen
HEARD_HIDE_S = 30.0  # "Listening…" after the wake phrase goes away if no command follows

FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)


def top_left(width: int) -> QPoint:
    from PySide6.QtGui import QGuiApplication

    geo = QGuiApplication.primaryScreen().availableGeometry()
    return QPoint(geo.center().x() - width // 2, geo.top() + TOP - MARGIN)


class StopButton(QWidget):
    """The round dark stop button at the right end of the bar (the only part that takes a click)."""

    clicked = Signal()

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(STOP + 4, STOP + 4)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Stop (or press Esc twice)")
        self.hover = 0.0

    def enterEvent(self, e):
        self.hover = 1.0
        self.update()

    def leaveEvent(self, e):
        self.hover = 0.0
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        r = STOP / 2 * (1.06 if self.hover else 1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(40, 44, 54) if self.hover else theme.INK_STRONG)
        p.drawEllipse(c, r, r)
        p.setBrush(QColor(255, 255, 255))
        sq = STOP * 0.30
        p.drawRoundedRect(QRectF(c.x() - sq / 2, c.y() - sq / 2, sq, sq), 2, 2)
        p.end()


class Pill(QWidget):
    """The orb with a small frosted bar under it: "Listening", "Understanding…", "Opening Zen…"."""

    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(W + 2 * MARGIN, ORB_D + GAP + H2 + 2 * MARGIN)  # never resized: no flicker
        self.text = "Listening"
        self.sub = ""
        self.state = "listening"  # listening | heard | acting
        self.phase = 0.0
        self.wanted = False
        self._old_text, self._swap_t = "", 1.0
        self._body_w = float(MIN_W)  # eased towards the width the text needs
        self.stop = StopButton()
        self._timer = QTimer(self, interval=16, timeout=self._tick)  # ~60 fps while visible
        from parachute.gui.motion import reduce_motion

        self._still = reduce_motion()
        self._heard_timer = QTimer(self, singleShot=True, timeout=self._heard_expired)

    # --- content -------------------------------------------------------------
    def set_status(self, state: str, text: str, sub: str = "") -> None:
        if text != self.text:  # the old words slide up and fade, the new ones come in
            self._old_text, self._swap_t = self.text, 0.0
        self.state, self.text, self.sub = state, text, sub
        if state == "heard":
            self._heard_timer.start(int(HEARD_HIDE_S * 1000))
        else:
            self._heard_timer.stop()
        self._place_stop()
        self.update()

    def _heard_expired(self) -> None:
        if self.state == "heard":
            self.disappear()

    def _target_w(self) -> float:
        w = QFontMetrics(theme.font(10, QFont.Weight.DemiBold)).horizontalAdvance(self.text)
        if self.sub:
            w = max(w, QFontMetrics(theme.font(8.5)).horizontalAdvance(self.sub))
        extra = STOP + 10 if self.state == "acting" else 0
        return float(max(MIN_W, min(W, w + 2 * PAD + extra)))

    # --- showing ---------------------------------------------------------------
    def appear(self) -> None:
        self.wanted = True
        if not self._timer.isActive():
            self._timer.start()
        self._place_stop()
        if self.isVisible() and self.windowOpacity() >= 1.0:
            return
        self._body_w = self._target_w()
        anim.appear(self, top_left(self.width()))

    def disappear(self) -> None:
        self.wanted = False
        self._heard_timer.stop()
        self.stop.hide()
        anim.vanish(self, self._timer.stop)

    def body_h(self) -> int:
        return H2 if self.sub else H

    def bottom(self) -> int:
        """Where the next card may start (logical y)."""
        return top_left(self.width()).y() + MARGIN + ORB_D + GAP + self.body_h() + 8

    def _body(self) -> QRectF:
        h = self.body_h()
        return QRectF(MARGIN + (W - self._body_w) / 2, MARGIN + ORB_D + GAP, self._body_w, h)

    def stop_centre(self) -> QPoint:
        b = self._body()
        tl = top_left(self.width())
        return QPoint(int(tl.x() + b.right() - 8 - STOP / 2), int(tl.y() + b.center().y()))

    def _place_stop(self) -> None:
        if self.wanted and self.state == "acting":
            c = self.stop_centre()
            self.stop.move(c.x() - self.stop.width() // 2, c.y() - self.stop.height() // 2)
            if not self.stop.isVisible():
                self.stop.show()
        else:
            self.stop.hide()

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    # --- painting ------------------------------------------------------------
    def _tick(self) -> None:
        if not self.isVisible():
            return
        if not self._still:
            self.phase = (self.phase + 0.03) % (2 * math.pi * 10)
        self._swap_t = min(1.0, self._swap_t + 16 / 200)
        target = self._target_w()
        if abs(target - self._body_w) > 0.5:
            self._body_w += (target - self._body_w) * (1.0 if self._still else 0.22)
            self._place_stop()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = self._body()
        theme.paint_glass(p, body, body.height() / 2)
        orb_c = QPointF(MARGIN + W / 2, MARGIN + ORB_D / 2)
        theme.paint_orb(p, orb_c, ORB_D / 2 * 0.92, self.phase, busy=self.state == "acting")

        right = body.right() - PAD - (STOP + 10 if self.state == "acting" else 0)
        x = body.left() + PAD
        width = right - x
        ease = 1 - (1 - self._swap_t) ** 3
        if self.state == "acting":  # a soft light runs along the bottom edge: it is working
            track = QRectF(body.left() + body.height() / 2, body.bottom() - 3.5, body.width() - body.height(), 1.6)
            run = (self.phase / (2 * math.pi) * 1.6) % 1.0
            seg = track.width() * 0.3
            left = track.left() - seg + (track.width() + seg) * run
            g = QLinearGradient(left, 0, left + seg, 0)
            g.setColorAt(0, QColor(56, 132, 255, 0))
            g.setColorAt(0.5, QColor(56, 132, 255, 190))
            g.setColorAt(1, QColor(56, 132, 255, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(g))
            l, r = max(left, track.left()), min(left + seg, track.right())
            if r > l:
                p.drawRoundedRect(QRectF(l, track.top(), r - l, track.height()), 0.8, 0.8)
        title_rect_h = 18
        top = body.top() + (7 if self.sub else (body.height() - title_rect_h) / 2)
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter
        if self.state == "acting":
            align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        p.setFont(theme.font(10, QFont.Weight.DemiBold))
        if ease < 1 and self._old_text:
            old = QColor(theme.INK)
            old.setAlphaF(1 - ease)
            p.setPen(old)
            p.drawText(QRectF(x, top - 7 * ease, width, title_rect_h), align,
                       self._elide(self._old_text, width, 10, bold=True))
        new = QColor(theme.INK)
        new.setAlphaF(ease)
        p.setPen(new)
        p.drawText(QRectF(x, top + 7 * (1 - ease), width, title_rect_h), align,
                   self._elide(self.text, width, 10, bold=True))
        if self.sub:
            p.setPen(theme.INK_SOFT)
            p.setFont(theme.font(8.5))
            p.drawText(QRectF(x, body.top() + 26, width, 16), align, self._elide(self.sub, width, 8.5))
        p.end()

    @staticmethod
    def _elide(text: str, width: float, size: float, bold: bool = False) -> str:
        f = theme.font(size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return QFontMetrics(f).elidedText(" ".join(text.split()), Qt.TextElideMode.ElideRight, int(width))

    def path(self) -> QPainterPath:  # used by tests
        path = QPainterPath()
        b = self._body()
        path.addRoundedRect(b, b.height() / 2, b.height() / 2)
        return path


class EdgeDot(QWidget):
    """A tiny line at the top edge of the screen that always tells the true state while the bar is
    hidden: blue and gently pulsing = listening, amber = restarting the microphone,
    red = microphone problem (still retrying)."""

    SIZE = (30, 26)
    TONES = {"listening": QColor(56, 132, 255), "restarting": QColor(234, 160, 40), "problem": QColor(220, 60, 60)}
    PULSE_S = 2.4

    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(*self.SIZE)
        self.wanted = False
        self.tone = "listening"
        self.phase = 0.0
        self._timer = QTimer(self, interval=50, timeout=self._tick)  # 20 fps on a tiny widget: cheap

    def set_tone(self, tone: str) -> None:
        if tone in self.TONES and tone != self.tone:
            self.tone = tone
            self.update()

    def appear(self) -> None:
        from parachute.gui.motion import reduce_motion

        self.wanted = True
        if not reduce_motion() and not self._timer.isActive():
            self._timer.start()
        if self.isVisible() and self.windowOpacity() >= 1.0:
            return
        from PySide6.QtGui import QGuiApplication

        geo = QGuiApplication.primaryScreen().geometry()
        anim.appear(self, QPoint(geo.center().x() - self.width() // 2, geo.top()), slide=4)

    def disappear(self) -> None:
        self.wanted = False
        self._timer.stop()
        anim.vanish(self)

    def _tick(self) -> None:
        self.phase = (self.phase + 0.05 * 2 * math.pi / self.PULSE_S) % (2 * math.pi)
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2 - 1)
        if self.tone == "listening":
            theme.paint_orb(p, c, 6.5, self.phase * 2, alpha=0.95)
        else:  # amber = restarting the microphone, red = microphone problem
            col = QColor(self.TONES[self.tone])
            pulse = 0.5 + 0.5 * math.sin(self.phase)
            g = QRadialGradient(c, 11)
            g.setColorAt(0, QColor(col.red(), col.green(), col.blue(), int(150 + 80 * pulse)))
            g.setColorAt(1, QColor(col.red(), col.green(), col.blue(), 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(g)
            p.drawEllipse(c, 11, 11)
            p.setBrush(col)
            p.drawEllipse(c, 4.5, 4.5)
        p.end()
