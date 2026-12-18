"""Colours and fonts: calm, light, a soft blue accent."""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont

ACCENT = QColor(56, 132, 255)        # soft blue
ACCENT_LIGHT = QColor(120, 186, 255)
ACCENT_DEEP = QColor(28, 82, 214)
INK = QColor(24, 28, 38)             # text
INK_SOFT = QColor(96, 104, 120)      # secondary text
CARD = QColor(255, 255, 255, 236)    # pill and pop-up background
CARD_BORDER = QColor(255, 255, 255, 120)
SHADOW = QColor(15, 23, 42, 70)
WARN = QColor(234, 120, 40)
DANGER = QColor(220, 60, 60)
OK = QColor(40, 170, 110)

FAMILY = "Segoe UI Variable Text, Segoe UI, Inter, Arial"


def font(size: float = 10.5, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies([s.strip() for s in FAMILY.split(",")])
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


def qss_button(primary: bool) -> str:
    if primary:
        return ("QPushButton{background:#3884ff;color:white;border:none;border-radius:10px;"
                "padding:8px 16px;font-weight:600}"
                "QPushButton:hover{background:#2f74e6}QPushButton:pressed{background:#1c52d6}")
    return ("QPushButton{background:rgba(24,28,38,0.06);color:#181c26;border:none;border-radius:10px;"
            "padding:8px 16px;font-weight:600}"
            "QPushButton:hover{background:rgba(24,28,38,0.11)}")


# --- one look for everything: frosted glass, soft shadow, calm ink ------------------------------
GLASS = QColor(250, 251, 253, 228)       # frosted white
GLASS_EDGE = QColor(255, 255, 255, 170)  # light inner rim
GLASS_LINE = QColor(20, 24, 33, 20)      # hairline outline
INK_STRONG = QColor(17, 19, 24)          # the round stop button, primary buttons


def paint_glass(p, rect, radius: float, *, shadow: bool = True) -> None:
    """A frosted card: layered soft shadow, translucent white, hairline outline and a light rim."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QPen

    if shadow:
        for i, a in enumerate((16, 11, 7, 4)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(15, 23, 42, a))
            s = 1.5 + i * 2.2
            p.drawRoundedRect(rect.adjusted(-s, -s * 0.4, s, s * 1.4), radius + s, radius + s)
    p.setBrush(GLASS)
    p.setPen(QPen(GLASS_LINE, 1))
    p.drawRoundedRect(rect, radius, radius)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(GLASS_EDGE, 1))
    p.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), radius - 1, radius - 1)


def paint_orb(p, centre, r: float, phase: float, *, busy: bool = False, alpha: float = 1.0) -> None:
    """Parachute's own mark: a soft glowing blue orb (three slowly drifting light blobs) with a small
    white canopy arc inside. Breathes while listening, swirls while working."""
    import math

    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QPainterPath, QPen, QRadialGradient

    def col(c: QColor, a: float) -> QColor:
        c = QColor(c)
        c.setAlphaF(max(0.0, min(1.0, a * alpha)))
        return c

    breathe = 1 + 0.06 * math.sin(phase * 2)
    glow = QRadialGradient(centre, r * 1.9)
    glow.setColorAt(0, col(QColor(80, 160, 255), 0.35))
    glow.setColorAt(1, col(QColor(80, 160, 255), 0.0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(centre, r * 1.9 * breathe, r * 1.9 * breathe)
    speed = 2.2 if busy else 0.7
    for k, (dx, dy, c) in enumerate(((0.0, -0.22, QColor(120, 200, 255)), (-0.2, 0.15, QColor(60, 120, 255)),
                                     (0.22, 0.12, QColor(90, 110, 250)))):
        a = phase * speed + k * 2.1
        cx = centre.x() + r * (dx + 0.08 * math.cos(a))
        cy = centre.y() + r * (dy + 0.08 * math.sin(a))
        g = QRadialGradient(QPointF(cx, cy), r * 0.95)
        g.setColorAt(0, col(c, 0.95))
        g.setColorAt(0.7, col(c, 0.45))
        g.setColorAt(1, col(c, 0.0))
        p.setBrush(g)
        p.drawEllipse(QPointF(cx, cy), r * 0.95 * breathe, r * 0.95 * breathe)
    core = QRadialGradient(QPointF(centre.x() - r * 0.25, centre.y() - r * 0.3), r)
    core.setColorAt(0, col(QColor(235, 246, 255), 0.85))
    core.setColorAt(0.5, col(QColor(110, 170, 255), 0.55))
    core.setColorAt(1, col(QColor(40, 90, 230), 0.0))
    p.setBrush(core)
    p.drawEllipse(centre, r * 0.82 * breathe, r * 0.82 * breathe)
    # the canopy: a small white dome with a scalloped edge, two thin lines and a tiny rider
    w = r * 0.78
    dome = QRectF(centre.x() - w / 2, centre.y() - w * 0.55, w, w * 0.72)
    path = QPainterPath()
    path.moveTo(dome.left(), dome.center().y())
    path.arcTo(dome, 180, -180)
    bumps = 3
    step = w / bumps
    for k in range(bumps):  # gentle scallops along the bottom edge
        x0 = dome.right() - k * step
        path.quadTo(QPointF(x0 - step / 2, dome.center().y() + w * 0.09), QPointF(x0 - step, dome.center().y()))
    path.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(col(QColor(255, 255, 255), 0.96))
    p.drawPath(path)
    pen = QPen(col(QColor(255, 255, 255), 0.85), max(0.8, r * 0.05))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    base_y = dome.center().y() + w * 0.04
    rider = QPointF(centre.x(), centre.y() + r * 0.36)
    p.drawLine(QPointF(dome.left() + w * 0.12, base_y), QPointF(rider.x() - r * 0.04, rider.y() - r * 0.06))
    p.drawLine(QPointF(dome.right() - w * 0.12, base_y), QPointF(rider.x() + r * 0.04, rider.y() - r * 0.06))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(col(QColor(255, 255, 255), 0.95))
    p.drawEllipse(rider, r * 0.07, r * 0.07)
