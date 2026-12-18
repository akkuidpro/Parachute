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
