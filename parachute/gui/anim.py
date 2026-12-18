"""Small, calm animations: fade + short slide in, fade out, smooth move."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation

IN_MS = 180
OUT_MS = 140
MOVE_MS = 200


def _keep(widget, anim) -> None:
    old = getattr(widget, "_anim", None)
    if old is not None:
        try:
            old.stop()
        except RuntimeError:
            pass
    widget._anim = anim


def _still() -> bool:
    from parachute.gui.motion import reduce_motion

    return reduce_motion()


def appear(widget, at: QPoint, *, slide: int = 8) -> None:
    """Show at `at`, fading in while sliding down a few pixels."""
    if _still():  # Windows "Animation effects" is off
        _keep(widget, None)
        widget.move(at)
        widget.setWindowOpacity(1.0)
        widget.show()
        return
    widget.setWindowOpacity(0.0)
    widget.move(at.x(), at.y() - slide)
    widget.show()
    group = QParallelAnimationGroup(widget)
    fade = QPropertyAnimation(widget, b"windowOpacity", widget)
    fade.setDuration(IN_MS)
    fade.setStartValue(0.0)
    fade.setEndValue(1.0)
    fade.setEasingCurve(QEasingCurve.Type.OutCubic)
    move = QPropertyAnimation(widget, b"pos", widget)
    move.setDuration(IN_MS)
    move.setStartValue(QPoint(at.x(), at.y() - slide))
    move.setEndValue(at)
    move.setEasingCurve(QEasingCurve.Type.OutCubic)
    group.addAnimation(fade)
    group.addAnimation(move)
    _keep(widget, group)
    group.start()


def vanish(widget, then: Callable[[], None] | None = None) -> None:
    """Fade out, then hide (and call `then`)."""
    if not widget.isVisible() or _still():
        _keep(widget, None)
        widget.hide()
        widget.setWindowOpacity(1.0)
        if then:
            then()
        return
    fade = QPropertyAnimation(widget, b"windowOpacity", widget)
    fade.setDuration(OUT_MS)
    fade.setStartValue(widget.windowOpacity())
    fade.setEndValue(0.0)
    fade.setEasingCurve(QEasingCurve.Type.InCubic)

    def done() -> None:
        widget.hide()
        widget.setWindowOpacity(1.0)
        if then:
            then()

    fade.finished.connect(done)
    _keep(widget, fade)
    fade.start()


def glide(widget, to: QPoint) -> None:
    """Move smoothly (used when the stack of cards changes)."""
    if widget.pos() == to:
        return
    if not widget.isVisible() or _still():
        widget.move(to)
        return
    move = QPropertyAnimation(widget, b"pos", widget)
    move.setDuration(MOVE_MS)
    move.setStartValue(widget.pos())
    move.setEndValue(to)
    move.setEasingCurve(QEasingCurve.Type.OutCubic)
    _keep(widget, move)
    if widget.windowOpacity() < 1.0:  # an interrupted fade-in
        widget.setWindowOpacity(1.0)
    move.start()
