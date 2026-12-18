"""The Settings window (tray > Settings…). Plain words, no files to edit.

Some changes work at once; the name, microphone, speech model and language need a quick
restart, which the window says and does for you. The safety basics (Esc twice stops
everything; passwords and card numbers are never typed) are always on and not listed as options.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QWidget)

from parachute import config
from parachute.gui import theme
from parachute.gui.motion import Button, add_hover
from parachute.gui.popups import Card

FIELD_QSS = ("QLineEdit,QComboBox,QSpinBox{border:1px solid rgba(24,28,38,0.14);border-radius:9px;"
             "padding:6px 10px;background:white;color:#181c26;min-height:22px}"
             "QLineEdit:focus,QComboBox:focus,QSpinBox:focus{border:1px solid #3884ff}"
             "QComboBox QAbstractItemView{background:white;color:#181c26;selection-background-color:#e6efff;"
             "selection-color:#181c26}"
             "QComboBox::drop-down{border:none;width:26px}"
             "QSpinBox::up-button,QSpinBox::down-button{border:none;width:20px;background:transparent}"
             "QCheckBox{color:#181c26;spacing:8px}")

PERMISSION = [("big", "Only for the big things",
               "Asks only before paying or ordering, allowing access or installing, sending emails and deleting "
               "files. Not for add to cart, chat messages, searches or moving files."),
              ("important", "Only for important actions",
               "Asks before sending, buying or paying, deleting or moving files and submitting forms."),
              ("strict", "Ask more often",
               "Also asks before clearing text, closing windows without saving and other changes.")]
MODELS = [("small", "Quick (small, 480 MB)"), ("large-v3-turbo", "Best understanding (large-v3-turbo, 1.6 GB)")]
LANGUAGES = [("", "Automatic (English or German)"), ("en", "English"), ("de", "German")]
RESTART_KEYS = {"name", "microphone", "model", "language", "web_search"}


@dataclass
class Choices:
    name: str
    mode: str
    permission: str
    countdown: int
    microphone: str
    model: str
    language: str
    sense_check: bool
    debug_shots: bool
    web_search: bool = False
    voice: str = "off"      # off | slow | normal | fast
    voice_name: str = ""


def current(cfg: config.Config) -> Choices:
    from parachute.voice.commands import assistant_name

    li = cfg.listening
    return Choices(assistant_name(li.wake_phrase) or "sky", li.mode,
                   cfg.safety.confirm_level if cfg.safety.confirm_level in ("big", "important", "strict") else "important",
                   int(round(li.confirm_delay_seconds)), li.microphone, li.whisper_model, li.language,
                   li.sense_check, cfg.debug.save_failed_task_screenshots, cfg.privacy.web_search,
                   (cfg.voice.speed if cfg.voice.enabled else "off"), cfg.voice.name)


def clean_name(text: str) -> str:
    from parachute.voice.commands import normalize

    words = normalize(text).split()
    return words[-1] if words else ""


def _arrow_icons() -> str:
    """Small chevrons for the drop-downs and the number field, drawn once into a temp folder."""
    import tempfile
    from pathlib import Path

    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QPainter, QPen, QPixmap

    folder = Path(tempfile.gettempdir()) / "parachute-ui"
    folder.mkdir(exist_ok=True)
    paths = {}
    for name, pts in (("down", [(3, 5), (7, 9), (11, 5)]), ("up", [(3, 9), (7, 5), (11, 9)])):
        pm = QPixmap(14, 14)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(96, 104, 120), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolyline([QPointF(x, y) for x, y in pts])
        p.end()
        path = folder / f"chevron-{name}.png"
        pm.save(str(path))
        paths[name] = path.as_posix()
    return (f"QComboBox::down-arrow{{image:url({paths['down']});width:14px;height:14px}}"
            f"QSpinBox::up-arrow{{image:url({paths['up']});width:12px;height:12px}}"
            f"QSpinBox::down-arrow{{image:url({paths['down']});width:12px;height:12px}}")


class SettingsCard(Card):
    """finished(Choices | None)"""

    def __init__(self, cfg: config.Config, *, signed_in: str = "", microphones: list[tuple[str, str]] | None = None,
                 voices: list[tuple[str, str]] | None = None):
        super().__init__(600, takes_focus=True)
        try:
            self.setStyleSheet(FIELD_QSS + _arrow_icons())
        except Exception:
            self.setStyleSheet(FIELD_QSS)
        self.start = current(cfg)
        self.label("Settings", 14, bold=True)
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        row = 0

        def add(title: str, widget: QWidget, hint: str = "") -> None:
            nonlocal row
            lab = QLabel(title)
            lab.setFont(theme.font(10, QFont.Weight.DemiBold))
            lab.setStyleSheet("color:#181c26;background:transparent")
            grid.addWidget(lab, row, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(widget, row, 1)
            row += 1
            if hint:
                h = QLabel(hint)
                h.setWordWrap(True)
                h.setFont(theme.font(8.5))
                h.setStyleSheet("color:#606878;background:transparent")
                grid.addWidget(h, row, 1)
                row += 1

        def combo(items, value) -> QComboBox:
            c = QComboBox()
            c.setFont(theme.font(10))
            for key, text in items:
                c.addItem(text, key)
            i = c.findData(value)
            c.setCurrentIndex(i if i >= 0 else 0)
            return c

        self.name = QLineEdit(self.start.name)
        self.name.setFont(theme.font(10.5))
        self.name.setMaxLength(20)
        add("Name", self.name, "")
        hint = QLabel()
        hint.setWordWrap(True)
        hint.setFont(theme.font(8.5))
        hint.setStyleSheet("color:#606878;background:transparent")
        grid.addWidget(hint, row, 1)
        row += 1
        self.name_hint = hint
        self.name.textChanged.connect(self._update_name_hint)
        self._update_name_hint()

        self.mode = combo([("wake", "Only after its name"), ("open", "Everything I say (open mode)")], self.start.mode)
        add("Listens to", self.mode, "Open mode turns everything you say into a command while listening is on.")
        self.permission = combo([(k, t) for k, t, _ in PERMISSION], self.start.permission)
        self.permission_hint = QLabel()
        add("Asks permission", self.permission)
        self.permission_hint.setWordWrap(True)
        self.permission_hint.setFont(theme.font(8.5))
        self.permission_hint.setStyleSheet("color:#606878;background:transparent")
        grid.addWidget(self.permission_hint, row, 1)
        row += 1
        self.permission.currentIndexChanged.connect(self._update_permission_hint)
        self._update_permission_hint()
        self.countdown = QSpinBox()
        self.countdown.setRange(2, 15)
        self.countdown.setSuffix(" seconds")
        self.countdown.setValue(max(2, min(15, self.start.countdown)))
        add("Countdown", self.countdown, "How long a command is shown before it runs (Esc cancels).")
        mics = [("", "Windows default")] + (microphones or [])
        if self.start.microphone and all(k != self.start.microphone for k, _ in mics):
            mics.append((self.start.microphone, self.start.microphone))
        self.microphone = combo(mics, self.start.microphone)
        add("Microphone", self.microphone)
        self.model = combo(MODELS if any(k == self.start.model for k, _ in MODELS)
                           else MODELS + [(self.start.model, self.start.model)], self.start.model)
        add("Speech model", self.model, "Best understands you better but needs a moment longer per command. "
            "Quick is faster but mishears more. Runs on this PC only; a new model is downloaded once.")
        self.language = combo(LANGUAGES, self.start.language)
        add("Language", self.language)
        self.voice = combo([("off", "Off"), ("normal", "On"), ("slow", "On, slower"), ("fast", "On, faster")],
                           self.start.voice)
        add("Talks back", self.voice, "Says short things out loud: \"On it\", the result, questions it has, and the "
            "start of an answer. Windows makes the voice on this PC; nothing is sent or downloaded.")
        vs = [("", "Automatic (language you spoke)")] + [(n, f"{n} ({c})") for n, c in (voices or [])]
        if self.start.voice_name and all(k != self.start.voice_name for k, _ in vs):
            vs.append((self.start.voice_name, self.start.voice_name))
        self.voice_name = combo(vs, self.start.voice_name)
        add("Voice", self.voice_name)
        self.sense = QCheckBox("Fix misheard words before a command runs")
        self.sense.setChecked(self.start.sense_check)
        self.sense.setFont(theme.font(9.5))
        add("", self.sense)
        self.debug = QCheckBox("Save screenshots of failed tasks (on this PC only)")
        self.debug.setChecked(self.start.debug_shots)
        self.debug.setFont(theme.font(9.5))
        add("", self.debug)
        self.web = QCheckBox("Questions: let ChatGPT look things up on the web")
        self.web.setChecked(self.start.web_search)
        self.web.setFont(theme.font(9.5))
        add("", self.web, "Off: answers only from what the model knows (prices may be out of date). "
            "On: OpenAI's own web search may be used for questions. Only the question text is used.")
        # The list scrolls when the screen is small (laptops at 150% scaling are only ~720 px high).
        from PySide6.QtWidgets import QFrame, QScrollArea

        inner = QWidget()
        inner.setStyleSheet("background:transparent")
        inner.setLayout(grid)
        grid.setContentsMargins(0, 0, 8, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidget(inner)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            "QScrollArea{background:transparent}"
            "QScrollBar:vertical{background:transparent;width:8px;margin:2px}"
            "QScrollBar::handle:vertical{background:rgba(24,28,38,0.18);border-radius:4px;min-height:30px}"
            "QScrollBar::handle:vertical:hover{background:rgba(24,28,38,0.32)}"
            "QScrollBar::add-line,QScrollBar::sub-line{height:0}")
        screen_h = QApplication.primaryScreen().availableGeometry().height()
        self.scroll.setFixedHeight(max(260, min(inner.sizeHint().height() + 4, screen_h - 330)))
        self.body.addWidget(self.scroll)

        account = QHBoxLayout()
        acc = QLabel(f"Signed in: {signed_in}" if signed_in else "Not signed in yet")
        acc.setFont(theme.font(9))
        acc.setWordWrap(True)
        acc.setStyleSheet("color:#606878;background:transparent")
        account.addWidget(acc, 1)
        self.sign_out_button = Button("Sign out")
        self.sign_out_button.setFont(theme.font(9.5, QFont.Weight.DemiBold))
        self.sign_out_button.clicked.connect(lambda: self.finish("sign out"))
        self.sign_out_button.setVisible(bool(signed_in))
        account.addWidget(self.sign_out_button)
        self.body.addLayout(account)
        self.label("Always on: Esc twice stops everything, Parachute never types passwords, card numbers or tokens, "
                   "and it stops on sign-in and payment screens.",
                   8.5, soft=True)
        self.restart_note = self.label("", 9, soft=True)
        self.buttons(("Cancel", False, lambda: self.finish(None)), ("Save", True, self._save))
        add_hover(self.name, self.mode, self.permission, self.countdown, self.microphone, self.model,
                  self.language, self.sense, self.debug, self.web, self.voice, self.voice_name)
        for w in (self.name, self.microphone, self.model, self.language):
            (w.textChanged if isinstance(w, QLineEdit) else w.currentIndexChanged).connect(self._update_restart)
        self.web.toggled.connect(self._update_restart)
        self._update_restart()

    # --- helpers ---------------------------------------------------------------
    def _update_name_hint(self) -> None:
        n = clean_name(self.name.text()) or "…"
        self.name_hint.setText(f"Say “hey {n}”, “hello {n}”, “hi {n}” or just “{n}”, then your command.")

    def _update_permission_hint(self) -> None:
        key = self.permission.currentData()
        self.permission_hint.setText(next(h for k, _, h in PERMISSION if k == key))

    def choices(self) -> Choices:
        return Choices(clean_name(self.name.text()) or self.start.name, self.mode.currentData(),
                       self.permission.currentData(), self.countdown.value(), self.microphone.currentData(),
                       self.model.currentData(), self.language.currentData(), self.sense.isChecked(),
                       self.debug.isChecked(), self.web.isChecked(), self.voice.currentData(),
                       self.voice_name.currentData())

    def needs_restart(self) -> bool:
        c = self.choices()
        return any(getattr(c, k) != getattr(self.start, k) for k in RESTART_KEYS)

    def _update_restart(self) -> None:
        self.restart_note.setText("Parachute restarts to use the new name, microphone, speech model or language."
                                  if self.needs_restart() else "")

    def _save(self) -> None:
        self.finish(self.choices())

    def present(self) -> None:  # centred on the screen, not in the stack under the bar
        self.adjustSize()
        geo = QApplication.primaryScreen().availableGeometry()
        from parachute.gui import win

        self._previous_fg = win.foreground()
        self.move(geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2)
        self.show()
        win.bring_to_front(self)
        self.name.setFocus()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.finish(None)


def apply(cfg: config.Config, start: Choices, new: Choices, path=None) -> list[str]:
    """Write the changed settings (keeping the file's comments). Returns what changed."""
    changes = []

    def put(section, key, value, what):
        config.set_value(section, key, value, path)
        sec = getattr(cfg, section)
        setattr(sec, key, value)
        changes.append(what)

    if new.name != start.name:
        put("listening", "wake_phrase", f"hey {new.name}", "name")
        if new.name != "sky":  # the mishearing list was made for "sky"
            put("listening", "wake_alternates", "", "alternates")
    if new.mode != start.mode:
        put("listening", "mode", new.mode, "mode")
    if new.permission != start.permission:
        put("safety", "confirm_level", new.permission, "permission")
    if new.countdown != start.countdown:
        put("listening", "confirm_delay_seconds", float(new.countdown), "countdown")
    if new.microphone != start.microphone:
        put("listening", "microphone", new.microphone, "microphone")
    if new.model != start.model:
        put("listening", "whisper_model", new.model, "model")
    if new.language != start.language:
        put("listening", "language", new.language, "language")
    if new.sense_check != start.sense_check:
        put("listening", "sense_check", new.sense_check, "sense_check")
    if new.debug_shots != start.debug_shots:
        put("debug", "save_failed_task_screenshots", new.debug_shots, "debug")
    if new.voice != start.voice:
        put("voice", "enabled", new.voice != "off", "voice")
        if new.voice != "off":
            put("voice", "speed", new.voice, "voice")
    if new.voice_name != start.voice_name:
        put("voice", "name", new.voice_name, "voice")
    if new.web_search != start.web_search:
        put("privacy", "web_search", new.web_search, "web_search")
    return changes
