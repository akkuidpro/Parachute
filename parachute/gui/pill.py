"""The bar at the top centre of the screen.

It appears only when Parachute is needed: after the wake phrase, while a command is shown or
runs. Otherwise a tiny dot at the top edge says "listening" (nothing at all when paused).
The bar never takes clicks: the agent can click right through it.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen,
                           QRadialGradient)
from PySide6.QtWidgets import QWidget

from parachute.gui import anim, theme, win

W = 440         # logical px: same width as the cards below it
H = 48
PAD = 10
ORB = 26
MARGIN = 10     # room for the soft shadow
TOP = 10        # distance from the top of the screen
HEARD_HIDE_S = 30.0  # "Listening…" after the wake phrase goes away if no command follows

FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)


def top_left(width: int) -> QPoint:
    from PySide6.QtGui import QGuiApplication

    geo = QGuiApplication.primaryScreen().availableGeometry()
    return QPoint(geo.center().x() - width // 2, geo.top() + TOP - MARGIN)


class Pill(QWidget):
    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(W + 2 * MARGIN, H + 2 * MARGIN)  # never resized: no flicker
        self.text = "Listening"
        self.sub = ""
        self.state = "listening"  # listening | heard | acting
        self.phase = 0.0
        self.wanted = False
        self._old_text, self._swap_t = "", 1.0
        self._timer = QTimer(self, interval=33, timeout=self._tick)
        from parachute.gui.motion import reduce_motion

        if not reduce_motion():
            self._timer.start()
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
        self.update()

    def _heard_expired(self) -> None:
        if self.state == "heard":
            self.disappear()

    # --- showing ---------------------------------------------------------------
    def appear(self) -> None:
        self.wanted = True
        if self.isVisible() and self.windowOpacity() >= 1.0:
            return
        anim.appear(self, top_left(self.width()))

    def disappear(self) -> None:
        self.wanted = False
        self._heard_timer.stop()
        anim.vanish(self)

    def bottom(self) -> int:
        """Where the next card may start (logical y)."""
        return top_left(self.width()).y() + MARGIN + H + 8

    def showEvent(self, e):
        super().showEvent(e)
        win.prepare_overlay(self)

    # --- painting ------------------------------------------------------------
    def _tick(self) -> None:
        if self.isVisible():
            self.phase = (self.phase + 0.06) % (2 * math.pi)
            self._swap_t = min(1.0, self._swap_t + 33 / 180)
            self.update()

    def _body(self) -> QRectF:
        return QRectF(MARGIN, MARGIN, W, H)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = self._body()
        for i, a in enumerate((18, 10, 5)):  # soft shadow
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, a))
            r = body.adjusted(-1 - i, 1, 1 + i, 2 + i * 2)
            p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setBrush(theme.CARD)
        p.setPen(QPen(QColor(24, 28, 38, 22), 1))
        p.drawRoundedRect(body, H / 2, H / 2)

        c = QPointF(body.left() + PAD + ORB / 2, body.center().y())
        breathe = 1 + 0.10 * math.sin(self.phase * 2)
        r = ORB / 2 * (breathe if self.state != "acting" else 1)
        g = QRadialGradient(c, r * 1.4)
        g.setColorAt(0, theme.ACCENT_LIGHT)
        g.setColorAt(0.6, theme.ACCENT)
        g.setColorAt(1, QColor(56, 132, 255, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(c, r * 1.25, r * 1.25)
        p.setBrush(theme.ACCENT_DEEP)
        p.drawEllipse(c, r * 0.55, r * 0.55)
        if self.state == "acting":
            pen = QPen(QColor(255, 255, 255, 235), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            start = int(-math.degrees(self.phase * 3) * 16)
            p.drawArc(QRectF(c.x() - 6.5, c.y() - 6.5, 13, 13), start, 100 * 16)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 240))
            for k in range(3):  # three little level bars
                hgt = 3 + 4 * (0.5 + 0.5 * math.sin(self.phase * 3 + k * 1.3))
                p.drawRoundedRect(QRectF(c.x() - 5 + k * 4, c.y() - hgt / 2, 2, hgt), 1, 1)

        x = c.x() + ORB / 2 + 12
        width = body.right() - 18 - x
        ease = 1 - (1 - self._swap_t) ** 3
        if self.state == "acting":  # a soft light runs along the bottom edge: it is working
            track = QRectF(body.left() + H / 2, body.bottom() - 4, W - H, 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(56, 132, 255, 28))
            p.drawRoundedRect(track, 1, 1)
            run = (self.phase / (2 * math.pi) * 2) % 1.0
            seg = track.width() * 0.28
            left = track.left() - seg + (track.width() + seg) * run
            g = QLinearGradient(left, 0, left + seg, 0)
            g.setColorAt(0, QColor(56, 132, 255, 0))
            g.setColorAt(0.5, QColor(56, 132, 255, 200))
            g.setColorAt(1, QColor(56, 132, 255, 0))
            p.setBrush(QBrush(g))
            p.drawRoundedRect(QRectF(max(left, track.left()), track.top(),
                                     min(left + seg, track.right()) - max(left, track.left()), 2), 1, 1)
        p.setPen(theme.INK)
        if self.sub:
            p.setFont(theme.font(10, QFont.Weight.DemiBold))
            if ease < 1 and self._old_text:
                old = QColor(theme.INK)
                old.setAlphaF(1 - ease)
                p.setPen(old)
                p.drawText(QRectF(x, body.top() + 6 - 8 * ease, width, 18), Qt.AlignmentFlag.AlignVCenter,
                           self._elide(self._old_text, width, 10, bold=True))
            new = QColor(theme.INK)
            new.setAlphaF(ease)
            p.setPen(new)
            p.drawText(QRectF(x, body.top() + 6 + 8 * (1 - ease), width, 18), Qt.AlignmentFlag.AlignVCenter,
                       self._elide(self.text, width, 10, bold=True))
            p.setPen(theme.INK_SOFT)
            p.setFont(theme.font(8.5))
            p.drawText(QRectF(x, body.top() + 24, width, 16), Qt.AlignmentFlag.AlignVCenter,
                       self._elide(self.sub, width, 8.5))
        else:
            p.setFont(theme.font(10.5, QFont.Weight.DemiBold))
            p.drawText(QRectF(x, body.top(), width, H), Qt.AlignmentFlag.AlignVCenter,
                       self._elide(self.text, width, 10.5, bold=True))
        p.end()

    @staticmethod
    def _elide(text: str, width: float, size: float, bold: bool = False) -> str:
        f = theme.font(size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        return QFontMetrics(f).elidedText(" ".join(text.split()), Qt.TextElideMode.ElideRight, int(width))

    def path(self) -> QPainterPath:  # used by tests
        path = QPainterPath()
        path.addRoundedRect(self._body(), H / 2, H / 2)
        return path


class EdgeDot(QWidget):
    """A tiny line at the top edge of the screen that always tells the true state while the bar is
    hidden: blue and gently pulsing = listening, amber = restarting the microphone,
    red = microphone problem (still retrying)."""

    SIZE = (34, 12)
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
        p.setPen(Qt.PenStyle.NoPen)
        c = QColor(self.TONES[self.tone])
        pulse = 0.5 + 0.5 * math.sin(self.phase)  # 0..1, slow
        c.setAlpha(int(150 + 80 * pulse))
        inset = 5 - 2 * pulse  # the line breathes a little wider
        p.setBrush(c)
        p.drawRoundedRect(QRectF(inset, 2, self.width() - 2 * inset, 4), 2, 2)
        p.end()
