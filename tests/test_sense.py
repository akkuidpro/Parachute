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
