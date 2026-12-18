"""Sense check of spoken commands (misheard words fixed before running)."""

import time

from parachute.providers.base import Done, ProviderError
from parachute.voice import sense


class Model:
    def __init__(self, reply=None, error=None, delay=0.0):
        self.reply, self.error, self.delay = reply, error, delay
        self.calls = []

    def complete(self, *, instructions, input, tools=None):
        self.calls.append(input[0]["content"])
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return Done(text=self.reply)


def test_reels_become_wheels():
    m = Model('{"command": "open bikeshop and search for dt swiss wheels", "changed": true}')
    out = sense.check(m, "open bikeshop and search for dt swiss reels", "Zen")
    assert out == ("open bikeshop and search for dt swiss wheels", True)
    assert "dt swiss reels" in m.calls[0] and "Zen" in m.calls[0]  # text only: command + app names


def test_short_or_fine_commands_stay():
    m = Model('{"command": "open notepad", "changed": false}')
    assert sense.check(m, "open notepad") == ("open notepad", False)
    assert m.calls == []  # too short to need a check
    assert sense.check(m, "open zen browser please") == ("open zen browser please", False)


def test_failures_keep_the_heard_command():
    cmd = "search for dt swiss reels"
    assert sense.check(Model(error=ProviderError("limit reached")), cmd) == (cmd, False)
    assert sense.check(Model("not json at all"), cmd) == (cmd, False)
    assert sense.check(Model('{"command": "' + "x " * 200 + '", "changed": true}'), cmd) == (cmd, False)
    assert sense.check(Model('{"command": "a", "changed": true}', delay=0.5), cmd, timeout=0.1) == (cmd, False)


def test_listen_app_shows_original_when_changed(monkeypatch):
    from parachute import config
    from parachute.voice.app import ListenApp

    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()

    class C:
        fixes = []

        def correct(self, t):
            return t

    app.corrector = C()
    app.provider = Model('{"command": "search for dt swiss wheels", "changed": true}')
    app.agent = type("A", (), {"apps": ""})()
    seen = []
    app.checking = seen.append
    assert app.correct("search for dt swiss reels") == "search for dt swiss wheels"
    assert app._heard == {"search for dt swiss wheels": "search for dt swiss reels"}
    assert seen == ["search for dt swiss reels"]
    app.cfg.listening.sense_check = False
    assert app.correct("search for dt swiss reels") == "search for dt swiss reels"


def test_heard_text_is_shown_under_understanding_even_without_sense_check():
    from parachute import config
    from parachute.voice.app import ListenApp

    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()
    app.cfg.listening.sense_check = False

    class C:
        fixes = []

        def correct(self, t):
            return t

    app.corrector = C()
    seen = []
    app.checking = seen.append
    app.correct("open zen")
    assert seen == ["open zen"]


def test_questions_are_told_apart_from_tasks():
    from parachute.voice import sense

    assert sense.looks_like_question("is 400 francs a good price for a fox suspension fork")
    assert sense.looks_like_question("what is a NAS")
    assert not sense.looks_like_question("open zen and search for dt swiss wheels")
    assert not sense.looks_like_question("is there a way to open notepad")  # unclear -> task
    reply = '{"command": "is 400 francs a good price for a fox fork", "changed": false, "kind": "question"}'
    assert sense.review(Model(reply), "is 400 francs a good price for a fox fork") == (
        "is 400 francs a good price for a fox fork", False, "question")
    assert sense.kind_of('{"command": "x", "changed": false}', "open notepad") == "task"


def test_a_question_is_answered_without_touching_the_pc():
    from parachute import config
    from parachute.voice.app import ListenApp

    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()
    app.provider = Model("- Usually 500-700 CHF new.\n- Prices change; my knowledge may be out of date.")

    class NoAgent:
        def run(self, task):
            raise AssertionError("the PC must not be touched for a question")

    app.agent = NoAgent()
    app._kinds = {"is 400 francs a good price for a fox fork": "question"}
    app.kill = None
    shown, notes, states = [], [], []
    app.show = lambda s, d="": states.append((s, d))
    app.show_answer = lambda q, t: shown.append((q, t))
    app.show_note = lambda t, x: notes.append((t, x))
    assert app._preview_unless_question("is 400 francs a good price for a fox fork", lambda: False)
    out = app.run_task("is 400 francs a good price for a fox fork", lambda: False)
    assert out.startswith("Answered: ") and shown and "500-700" in shown[0][1]
    out = app.run_task("show me that as a note", lambda: False)
    assert notes and "pinned" in out
