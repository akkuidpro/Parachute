from parachute import config
from parachute.voice import speak


def test_only_short_safe_text_is_spoken():
    assert speak.short("Done after 4 step(s): The cart shows 5.99 EUR shipping. More text.") == \
        "The cart shows 5.99 EUR shipping."
    assert "4111" not in speak.short("Your card 4111 1111 1111 1111 was used.")
    assert "sk-" not in speak.short("token abcdefghij1234567890XYZ here")
    assert len(speak.short("word " * 200)) <= speak.MAX_CHARS
    assert speak.short("- Usually 500-700 CHF\n- more") == "Usually 500-700 CHF"


def test_language_follows_what_you_spoke():
    assert speak.guess_language("open notepad") == "en"
    assert speak.guess_language("öffne bitte den Browser") == "de"
    assert speak.guess_language("open notepad", heard="de") == "de"


def test_voice_is_on_by_default_and_silent_when_switched_off():
    said = []
    cfg = config.Config()
    assert cfg.voice.enabled
    cfg.voice.enabled = False
    s = speak.Speaker.from_config(cfg)
    s.runner = lambda t, lang: said.append(t)
    s.say("hello there")
    assert said == []
    s.enabled = True
    s.say("hello there", "en")
    assert said == ["hello there"]


def test_task_start_and_result_are_spoken_and_kill_switch_silences(monkeypatch):
    from parachute.voice.app import ListenApp

    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()
    said = []
    app.speaker = speak.Speaker(True, runner=lambda t, lang: said.append((t, lang)))
    app.kill = None
    app.show = lambda *a: None

    class Agent:
        max_steps = 25

        def run(self, task):
            from parachute.agent.loop import TaskResult
            return TaskResult("done", "Notepad is open.", 2)

    app.agent = Agent()
    app._kinds = {}
    app._fixes = {}
    app._learn = lambda *a: None
    out = app.run_task("open notepad", lambda: False)
    assert out.startswith("Done") and said == [("On it.", "en"), ("Notepad is open.", "en")]
    stopped = []
    app.speaker.stop = lambda: stopped.append(1)
    app.listener = type("L", (), {"state": "listening", "set_listening": lambda *a, **k: None})()
    app._killed()
    assert stopped


def test_findings_of_a_task_stay_on_screen_as_a_note():
    from parachute.agent.loop import TaskResult
    from parachute.voice.app import ListenApp, wants_information

    assert wants_information("go to bike24 and tell me if the öhlins dh38 is a good price", "x")
    assert not wants_information("open notepad", "Notepad is open.")
    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()
    app.speaker = speak.Speaker(False)
    app.kill = None
    app.show = lambda *a: None
    app._kinds, app._fixes = {}, {}
    app._learn = lambda *a: None
    answers = []
    app.show_answer = lambda q, t: answers.append((q, t))

    class Agent:
        max_steps = 25

        def run(self, task):
            return TaskResult("done", "The Öhlins DH38 M.1 Coil is 1,089 EUR, about 4% off.", 8)

    app.agent = Agent()
    app.run_task("look on bike24 and tell me if the öhlins dh38 is a good price", lambda: False)
    assert answers and "1,089" in answers[0][1]
