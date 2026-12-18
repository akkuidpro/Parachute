import threading
import time

import pytest

from parachute import config
from parachute.ui.keys import to_pynput
from parachute.voice.commands import CommandFilter
from parachute.voice.listener import ACTING, LISTENING, PAUSED, Listener, wait_for_cancel
from parachute.voice.vad import FRAME_BYTES, Segmenter

SPEECH = b"\x01" * FRAME_BYTES
QUIET = b"\x00" * FRAME_BYTES


def is_speech(frame: bytes) -> bool:
    return frame == SPEECH


# --- VAD segmenter -----------------------------------------------------------

def test_segmenter_returns_utterance_after_silence():
    seg = Segmenter(is_speech, end_silence_ms=300)
    out = [seg.push(f) for f in [QUIET] * 5 + [SPEECH] * 30 + [QUIET] * 10]
    done = [o for o in out if o]
    assert len(done) == 1
    assert done[0].count(SPEECH) == 30  # the start of the first word is kept
    assert not seg.active


def test_segmenter_ignores_short_noise_and_wrong_frame_sizes():
    seg = Segmenter(is_speech, end_silence_ms=300, min_ms=600)
    out = [seg.push(f) for f in [SPEECH] * 9 + [QUIET] * 12]
    assert not any(out)
    assert seg.push(b"\x01" * 10) is None


def test_segmenter_cuts_very_long_speech():
    seg = Segmenter(is_speech, max_ms=900)
    out = [seg.push(SPEECH) for _ in range(60)]
    assert sum(1 for o in out if o) >= 1


# --- wake / open / pause decisions --------------------------------------------

class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_wake_mode_needs_wake_phrase():
    f = CommandFilter("wake", "hey sky", "pause listening")
    assert f.decide("Hey Sky, open Notepad.").text == "open notepad"
    assert f.decide("Hey Sky, open Notepad.").kind == "command"
    assert f.decide("open notepad").kind == "discard"
    assert f.decide("").kind == "discard"


def test_wake_phrase_tolerates_small_transcription_errors():
    f = CommandFilter("wake", "hey sky", "pause listening")
    assert f.decide("Hey Skye open the browser").text == "open the browser"


def test_wake_alternates_need_a_command_after_them():
    f = CommandFilter("wake", "hey sky", "pause listening", alternates="this guy, hi sky")
    assert f.decide("This guy open notepad.").text == "open notepad"
    assert f.decide("Hi Sky, open Notepad!").text == "open notepad"
    assert f.decide("this guy").kind == "discard"  # alone never wakes
    assert f.decide("look at this guy open the door").kind == "discard"  # must be at the start
    assert CommandFilter("wake", "hey sky", "pause listening").decide("this guy open notepad").kind == "discard"


def test_bare_wake_phrase_arms_follow_up_window():
    clock = Clock()
    f = CommandFilter("wake", "hey sky", "pause listening", follow_up_s=8, clock=clock)
    assert f.decide("Hey sky.").kind == "wake_only"
    clock.t += 3
    assert f.decide("open notepad").text == "open notepad"
    assert f.decide("open notepad").kind == "discard"  # window used up
    f.decide("hey sky")
    clock.t += 9
    assert f.decide("open notepad").kind == "discard"  # window expired


def test_open_mode_takes_everything_but_noise():
    f = CommandFilter("open", "hey sky", "pause listening")
    assert f.decide("open notepad").text == "open notepad"
    assert f.decide("hey sky open notepad").text == "open notepad"
    assert f.decide("Thank you.").kind == "discard"
    assert f.decide("you").kind == "discard"


def test_pause_phrase_in_both_modes():
    assert CommandFilter("wake", "hey sky", "pause listening").decide("Pause listening.").kind == "pause"
    assert CommandFilter("wake", "hey sky", "pause listening").decide("hey sky pause listening").kind == "pause"
    assert CommandFilter("open", "hey sky", "pause listening").decide("pause listening please").kind == "pause"


# --- hotkey text ---------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("ctrl+alt+p", "<ctrl>+<alt>+p"),
    ("alt+ctrl+P", "<ctrl>+<alt>+p"),
    ("ctrl+shift+f9", "<ctrl>+<shift>+<f9>"),
    ("win+shift+l", "<shift>+<cmd>+l"),
])
def test_hotkey_conversion(text, expected):
    assert to_pynput(text) == expected


def test_bad_hotkey_rejected():
    with pytest.raises(config.ConfigError):
        to_pynput("p")


# --- config.set_value keeps comments --------------------------------------------

def test_set_value_keeps_comments(tmp_path):
    path = tmp_path / "config.toml"
    config.load(path)
    config.set_value("listening", "mode", "open", path)
    text = path.read_text(encoding="utf-8")
    assert 'mode = "open"' in text
    assert "# Parachute configuration" in text
    assert config.load(path)[0].listening.mode == "open"
    with pytest.raises(config.ConfigError):
        config.set_value("listening", "mode", "shout", path)
    assert config.load(path)[0].listening.mode == "open"  # file unchanged


# --- listener state machine -------------------------------------------------------

class FakeMic:
    def __init__(self, frames):
        self.frames = list(frames)
        self.is_open = False
        self.opened = 0
        self.closed_while_acting = None
        self.lock = threading.Lock()

    def open(self):
        self.is_open = True
        self.opened += 1

    def close(self):
        self.is_open = False

    def read(self, timeout=0.2):
        with self.lock:
            if self.is_open and self.frames:
                return self.frames.pop(0)
        time.sleep(0.005)
        return None


class Harness:
    def __init__(self, utterances, mode="wake", start_listening=True, preview_ok=True, task=None):
        frames = []
        for _ in utterances:
            frames += [SPEECH] * 12 + [QUIET] * 12
        self.texts = list(utterances)
        self.mic = FakeMic(frames)
        self.states = []
        self.notes = []
        self.tasks = []
        self.previews = []
        self.preview_ok = preview_ok
        self.task = task
        self.listener = Listener(
            mic=self.mic,
            segmenter=Segmenter(is_speech, end_silence_ms=300),
            transcribe=self.transcribe,
            command_filter=CommandFilter(mode, "hey sky", "pause listening"),
            run_task=self.run_task,
            preview=self.preview,
            on_state=lambda s, d: self.states.append((s, d)),
            notify=self.notes.append,
            correct=lambda t: t.replace("sand browser", "Zen Browser"),
            start_listening=start_listening,
        )
        self.thread = threading.Thread(target=self.listener.run, daemon=True)

    def transcribe(self, audio):
        return self.texts.pop(0)

    def preview(self, text, stopped):
        self.previews.append(text)
        assert not self.mic.is_open  # nothing is heard while a command is shown
        return self.preview_ok

    def run_task(self, text, stopped):
        assert not self.mic.is_open
        self.tasks.append(text)
        if self.task:
            return self.task(stopped)
        return "Done after 1 step(s): ok"

    def run_until(self, cond, timeout=3.0):
        self.thread.start()
        end = time.monotonic() + timeout
        while time.monotonic() < end and not cond():
            time.sleep(0.01)
        self.listener.quit()
        self.thread.join(2)
        assert not self.thread.is_alive()


def test_listener_runs_wake_commands_and_ignores_other_speech():
    h = Harness(["what's for dinner", "hey sky open notepad"])
    h.run_until(lambda: h.tasks)
    assert h.tasks == ["open notepad"]
    assert h.previews == ["open notepad"]
    assert (ACTING, "open notepad") in h.states
    assert h.notes[-1].startswith("Done")
    assert not h.mic.is_open


def test_listener_starts_paused_with_mic_closed():
    h = Harness(["hey sky open notepad"], start_listening=False)
    h.run_until(lambda: False, timeout=0.3)
    assert h.mic.opened == 0
    assert h.states[0] == (PAUSED, "")
    assert h.tasks == []


def test_toggle_opens_and_closes_microphone():
    h = Harness([], start_listening=False)
    h.thread.start()
    time.sleep(0.1)
    h.listener.toggle("hotkey")
    deadline = time.monotonic() + 2
    while not h.mic.is_open and time.monotonic() < deadline:
        time.sleep(0.01)
    assert h.mic.is_open and (LISTENING, "") in h.states
    h.listener.toggle("hotkey")
    deadline = time.monotonic() + 2
    while h.mic.is_open and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not h.mic.is_open
    assert h.states[-1] == (PAUSED, "")
    h.listener.quit()
    h.thread.join(2)


def test_voice_pause_closes_microphone():
    h = Harness(["pause listening", "hey sky open notepad"])
    h.run_until(lambda: h.states and h.states[-1][0] == PAUSED and h.mic.opened)
    assert not h.listener.listening_wanted
    assert not h.mic.is_open
    assert h.tasks == []
    assert "paused" in h.notes[0].lower()


def test_cancelled_preview_does_not_run():
    h = Harness(["hey sky delete everything"], preview_ok=False)
    h.run_until(lambda: h.notes)
    assert h.tasks == []
    assert h.notes == ["Cancelled."]


def test_open_mode_runs_plain_speech():
    h = Harness(["open notepad"], mode="open")
    h.run_until(lambda: h.tasks)
    assert h.tasks == ["open notepad"]


def test_pausing_stops_a_running_task():
    seen = {}

    def task(stopped):
        h.listener.set_listening(False, "hotkey")
        seen["stopped"] = stopped()
        return "Stopped after 1 step(s): Stopped."

    h = Harness(["hey sky open notepad"], task=task)
    h.run_until(lambda: h.notes)
    assert seen["stopped"] is True
    assert not h.listener.listening_wanted


def test_microphone_error_tells_user_and_keeps_trying(monkeypatch):
    from parachute.voice import listener as lmod

    monkeypatch.setattr(lmod, "MIC_RETRY_S", 0.01)
    h = Harness([])
    tries = []

    def broken():
        tries.append(1)
        raise OSError("no input device")

    h.mic.open = broken
    h.run_until(lambda: len(tries) >= 3)
    assert len(h.notes) == 1 and "Microphone could not be opened" in h.notes[0]  # told once
    assert h.listener.listening_wanted  # still listening: it keeps trying


def test_wait_for_cancel():
    assert wait_for_cancel(0.05, lambda: False) is True
    assert wait_for_cancel(5, lambda: True) is False


def test_listener_corrects_command_before_preview():
    h = Harness(["hey sky open sand browser"])
    h.run_until(lambda: h.tasks)
    assert h.previews == ["open Zen Browser"]
    assert h.tasks == ["open Zen Browser"]


def test_segmenter_keeps_a_bit_of_audio_before_speech():
    from parachute.voice.vad import FRAME_BYTES, Segmenter

    seg = Segmenter(lambda f: f[0] == 1, start_frames=4, start_ratio=0.75, end_silence_ms=90, min_ms=30,
                    pre_roll_ms=90)
    quiet, loud = bytes([0]) * FRAME_BYTES, bytes([1]) * FRAME_BYTES
    for _ in range(10):
        seg.push(quiet)
    out = None
    for f in [loud] * 6 + [quiet] * 4:
        out = seg.push(f) or out
    assert out is not None
    frames = [out[i:i + FRAME_BYTES][0] for i in range(0, len(out), FRAME_BYTES)]
    assert frames[:3] == [0, 0, 0]  # pre-roll: quiet frames from just before the speech


def test_quiet_audio_is_raised_but_never_clipped_hard():
    import numpy as np

    from parachute.voice.transcribe import normalise

    quiet = np.array([0.0, 0.05, -0.05], dtype=np.float32)
    louder = normalise(quiet)
    assert abs(float(np.max(np.abs(louder))) - 0.4) < 1e-6  # 8x at most
    normal = np.array([0.5, -0.5], dtype=np.float32)
    assert (normalise(normal) == normal).all()


class _FakeModel:
    def __init__(self, probs):
        self.probs = probs
        self.used = None

    def detect_language(self, audio):
        return self.probs[0][0], self.probs[0][1], self.probs

    def transcribe(self, audio, **kw):
        from types import SimpleNamespace

        self.used = kw
        seg = SimpleNamespace(text=" open zen browser", no_speech_prob=0.1, avg_logprob=-0.1)
        return iter([seg]), SimpleNamespace(language=kw["language"])


def test_language_is_chosen_only_between_english_and_german():
    from parachute.voice.transcribe import Transcriber

    t = Transcriber.__new__(Transcriber)
    t.model = _FakeModel([("nl", 0.5), ("de", 0.3), ("en", 0.2)])
    t.name, t.device, t.language, t.languages, t.beam_size, t.hotwords, t.last = "x", "cpu", None, ["en", "de"], 5, None, {}
    assert t(b"\x00\x10" * 48000) == "open zen browser"
    assert t.model.used["language"] == "de" and t.model.used["beam_size"] == 5
    assert t.model.used["condition_on_previous_text"] is False
    assert t.last["language"] == "de" and 0.85 < t.last["confidence"] < 0.95


@pytest.mark.parametrize("said", ["hey sky open notepad", "Hello Sky, open notepad.", "hi sky open notepad",
                                  "Sky, open notepad", "hallo sky open notepad"])
def test_all_wake_variants_work(said):
    from parachute.voice.commands import CommandFilter

    f = CommandFilter("wake", "hey sky", "pause listening")
    d = f.decide(said)
    assert d.kind == "command" and d.text == "open notepad"


def test_bare_name_must_be_exact_and_first():
    from parachute.voice.commands import CommandFilter

    f = CommandFilter("wake", "hey sky", "pause listening")
    assert f.decide("the sky is blue today").kind == "discard"
    assert f.decide("skies are open").kind == "discard"
    assert f.decide("Sky.").kind == "wake_only"


def test_other_name_gets_the_same_variants():
    from parachute.voice.commands import CommandFilter

    f = CommandFilter("wake", "hey nova", "pause listening")
    assert f.decide("hello nova open notepad").text == "open notepad"
    assert f.decide("nova open notepad").text == "open notepad"
    assert f.decide("hey sky open notepad").kind == "discard"


def test_short_wake_phrase_is_decoded_quickly():
    from parachute.voice.transcribe import Transcriber

    t = Transcriber.__new__(Transcriber)
    t.model = _FakeModel([("de", 0.6), ("en", 0.4)])
    t.name, t.device, t.language, t.languages, t.beam_size, t.hotwords, t.last = "x", "cpu", None, ["en", "de"], 5, None, {}
    t(b"\x00\x10" * 8000)  # 0.5 s
    assert t.model.used["beam_size"] == 1 and t.model.used["language"] == "en"
    t(b"\x00\x10" * 48000)  # 3 s: full quality
    assert t.model.used["beam_size"] == 5 and t.model.used["language"] == "de"


class _Seg:
    """Segmenter stand-in: speech starts, keeps going, then ends."""

    def __init__(self, frames_until_end):
        self.active = False
        self.frames = []
        self.left = frames_until_end

    def push(self, frame):
        self.active = True
        self.frames.append(frame)
        self.left -= 1
        if self.left == 0:
            audio = b"".join(self.frames)
            self.active, self.frames = False, []
            return audio
        return None

    def reset(self):
        self.active, self.frames = False, []


def test_listening_shows_while_still_speaking_and_command_is_kept():
    from parachute.voice.commands import CommandFilter
    from parachute.voice.listener import HEARD_YOU, LISTENING, UNDERSTANDING, Listener
    from parachute.voice.wake import WakeSpotter

    states, ran, checks = [], [], []

    class Mic:
        is_open = False
        n = 0

        def open(self):
            self.is_open = True

        def close(self):
            self.is_open = False

        def read(self, timeout):
            self.n += 1
            if self.n > 120:
                listener.quit()
                return None
            return b"\x01\x00" * 480

    def quick(pcm):
        checks.append(len(pcm))
        return "hey sky"  # the quick model hears the wake phrase in the first second

    filt = CommandFilter("wake", "hey sky", "pause listening")
    listener = Listener(mic=Mic(), segmenter=_Seg(100), transcribe=lambda a: "hey sky open notepad",
                        command_filter=filt, run_task=lambda c, s: ran.append(c) or "Done",
                        preview=lambda c, s: True, on_state=lambda st, d: states.append((st, d)),
                        start_listening=True, spotter=WakeSpotter(quick, filt))
    listener.run()
    i_heard = states.index((LISTENING, HEARD_YOU))
    i_understanding = states.index((LISTENING, UNDERSTANDING))
    assert i_heard < i_understanding  # "Listening…" came while speaking, before the end
    assert checks and checks[0] <= 12800  # a quick check within the first 0.4 s of speech
    assert ran == ["open notepad"]  # nothing of the sentence was lost


def test_quick_check_ignores_speech_without_wake_phrase():
    from parachute.voice.commands import CommandFilter
    from parachute.voice.wake import WakeSpotter

    s = WakeSpotter(lambda pcm: "the sky is blue", CommandFilter("wake", "hey sky", "pause listening"))
    assert not s.heard_wake(b"")
    s = WakeSpotter(lambda pcm: "Hello, Sky!", CommandFilter("wake", "hey sky", "pause listening"))
    assert s.heard_wake(b"")


def test_wake_check_prefers_tiny_model_over_the_main_model(monkeypatch):
    from parachute.voice import transcribe, wake

    on_disk = {"tiny", "small"}
    monkeypatch.setattr(transcribe, "is_downloaded", lambda n: n in on_disk)
    loaded = []

    class Quick:
        def __init__(self, name):
            loaded.append(name)

    monkeypatch.setattr(wake, "QuickTranscriber", Quick)
    main = object()
    s = wake.load_spotter("small", main, None)
    assert loaded == ["tiny"] and s.transcribe is not main
    on_disk.discard("tiny")
    loaded.clear()
    s = wake.load_spotter("small", main, None)
    assert loaded == [] and s.transcribe is main  # nothing smaller: reuse the main model
    assert wake.wants_download("tiny", "small") is True
    assert wake.wants_download("", "small") is False
    on_disk.add("tiny")
    assert wake.wants_download("tiny", "small") is False


def test_wake_is_checked_early_and_often():
    from parachute.voice import listener

    assert listener.WAKE_FIRST_S <= 0.4 and listener.WAKE_EVERY_S <= 0.25


def test_five_tasks_in_a_row_keep_listening():
    said = [f"hey sky task number {i}" for i in range(5)]
    h = Harness(said)
    h.run_until(lambda: len(h.tasks) == 5)
    assert h.tasks == [f"task number {i}" for i in range(5)]
    assert h.mic.opened >= 5  # the microphone came back after every task


def test_a_crash_while_listening_does_not_stop_listening():
    h = Harness(["hey sky first", "hey sky second"])
    original = h.listener.handle
    crashed = []

    def handle(audio):
        if not crashed:
            crashed.append(1)
            h.texts.pop(0)
            raise RuntimeError("boom")  # an unexpected error anywhere in handling a sentence
        original(audio)

    h.listener.handle = handle
    h.run_until(lambda: h.tasks, timeout=5)
    assert h.tasks == ["second"]
    assert h.listener.restarts == 1


def test_a_silent_microphone_is_restarted(monkeypatch):
    from parachute.voice import listener as lmod

    monkeypatch.setattr(lmod, "SILENT_MIC_S", 0.05)
    h = Harness([])
    h.run_until(lambda: h.mic.opened >= 3)
    assert h.listener.restarts >= 2 and h.listener.listening_wanted
    assert any(d == lmod.RESTARTING for _, d in h.states)


def test_quick_check_skips_the_slow_model_for_other_speech():
    from parachute.voice.wake import WakeSpotter

    h = Harness(["what's for dinner", "hey sky open notepad"])
    quick_texts = ["what's for dinner", "hey sky open notepad"]
    big = []
    real = h.transcribe

    def counting(audio):
        big.append(1)
        return real(audio)

    h.listener.transcribe = counting
    h.texts = ["hey sky open notepad"]  # the big model only ever sees the real command
    h.listener.spotter = WakeSpotter(lambda pcm: quick_texts.pop(0) if quick_texts else "", h.listener.filter)
    h.listener._early_wake = lambda: None  # only the end-of-sentence check here
    h.run_until(lambda: h.tasks)
    assert h.tasks == ["open notepad"] and len(big) == 1


@pytest.mark.parametrize("text,ok", [
    ("hey sky open zen", True), ("hey skye open zen", True), ("sky open zen", True), ("hey ski open", True),
    ("this guy open zen", True), ("pause listening", True),
    ("what's for dinner tonight", False), ("the weather is nice", False), ("", False),
])
def test_lenient_wake_precheck(text, ok):
    from parachute.voice.commands import CommandFilter

    f = CommandFilter("wake", "hey sky", "pause listening", alternates="this guy, hey guy")
    assert f.maybe_wake(text) is ok


@pytest.mark.parametrize("big_model_wrote", ["hey skye open notepad", "hey guy, open notepad", "Hay Sky. Open Notepad.",
                                             "hey sky open notepad"])
def test_wake_heard_while_speaking_is_never_dropped_later(big_model_wrote):
    """Regression: the quick check showed "Listening", then the big model wrote the name
    differently, the sentence was dropped and only the blue line came back."""
    from parachute.voice.commands import CommandFilter
    from parachute.voice.wake import WakeSpotter

    h = Harness([big_model_wrote])
    h.listener.spotter = WakeSpotter(lambda pcm: "hey sky", h.listener.filter)
    h.run_until(lambda: h.tasks)
    assert [t.lower().strip(". ") for t in h.tasks] == ["open notepad"]
    f = CommandFilter("wake", "hey sky", "pause listening")
    assert f.after_heard_wake("hey skye").kind == "wake_only"


def test_a_failing_check_runs_the_command_as_heard():
    h = Harness(["hey sky open notepad"])

    def broken(text):
        raise RuntimeError("sense check exploded")

    h.listener.correct = broken
    h.run_until(lambda: h.tasks)
    assert h.tasks == ["open notepad"]


@pytest.mark.parametrize("sense_on,voice_on,level", [(True, True, "big"), (False, False, "important"),
                                                     (True, False, "strict"), (False, True, "big")])
def test_full_path_wake_understanding_card_working_done(sense_on, voice_on, level):
    """wake -> Understanding -> command card -> Working -> Done, with the new features on and off."""
    from parachute import config
    from parachute.agent.loop import TaskResult
    from parachute.voice import speak
    from parachute.voice.app import ListenApp
    from parachute.voice.listener import ACTING, LISTENING, UNDERSTANDING

    app = ListenApp.__new__(ListenApp)
    app.cfg = config.Config()
    app.cfg.listening.sense_check = sense_on
    app.cfg.safety.confirm_level = level

    class P:
        def complete(self, *, instructions, input, tools=None):
            from parachute.providers.base import Done
            return Done(text='{"command": "open notepad", "changed": false, "kind": "task"}')

    app.provider = P()

    class C:
        fixes = []
        vocabulary = {}

        def correct(self, t):
            return t

    app.corrector = C()
    ran, cards, said = [], [], []

    class Agent:
        apps = ""
        max_steps = 25

        def run(self, task):
            ran.append(task)
            return TaskResult("done", "Notepad is open.", 2)

    app.agent = Agent()
    app.kill = None
    app.show = lambda *a: None
    app._learn = lambda *a: None
    app.speaker = speak.Speaker(voice_on, runner=lambda t, lang: said.append(t))
    app.checking = lambda c: None
    app.preview = lambda c, s: cards.append(c) or True
    h = Harness(["hey sky open notepad"])
    h.listener.correct = app.correct
    h.listener.preview = app._preview_unless_question
    h.listener.run_task = lambda c, s: h.tasks.append(c) or app.run_task(c, s)
    h.run_until(lambda: h.notes)
    assert cards == ["open notepad"] and ran == ["open notepad"]
    assert h.notes and h.notes[-1].startswith("Done")
    assert (ACTING, "open notepad") in h.states
    assert bool(said) is voice_on
    assert not any(d == UNDERSTANDING for s, d in h.states) or (LISTENING, UNDERSTANDING) in h.states


def test_hey_sky_pause_then_command_runs_the_command():
    """Recorded timing: "hey sky" (pause) "close whatsapp" a few seconds later."""
    h = Harness(["hey sky", "close whatsapp"])
    h.run_until(lambda: h.tasks)
    assert h.tasks == ["close whatsapp"]


def test_two_and_five_commands_in_a_row_with_pauses_between():
    said = ["hey sky close whatsapp", "hey sky", "open notepad", "hey sky open zen", "hey sky", "type hello"]
    h = Harness(said)
    h.run_until(lambda: len(h.tasks) == 4, timeout=5)
    assert h.tasks == ["close whatsapp", "open notepad", "open zen", "type hello"]


def test_long_sentence_with_only_the_wake_phrase_is_read_again():
    from parachute.voice import listener as lmod
    from parachute.voice.wake import WakeSpotter

    h = Harness(["hey sky"])
    h.listener.spotter = WakeSpotter(lambda pcm: "hey sky", h.listener.filter)

    class T:
        last = {"language": "de"}

        def __call__(self, pcm):
            return "hey sky"

        def again(self, pcm):
            return "hey sky close whatsapp"

    h.listener.transcribe = T()
    old = lmod.LONG_FOR_WAKE_S
    lmod.LONG_FOR_WAKE_S = 0.1
    try:
        h.run_until(lambda: h.tasks)
    finally:
        lmod.LONG_FOR_WAKE_S = old
    assert h.tasks == ["close whatsapp"]


def test_every_sentence_after_the_wake_phrase_has_a_logged_outcome(caplog):
    import logging

    from parachute.voice.wake import WakeSpotter

    caplog.set_level(logging.INFO, logger="parachute.voice")
    h = Harness(["hey sky", "hmm", "hey sky open notepad"])
    h.listener.spotter = WakeSpotter(lambda pcm: "hey sky", h.listener.filter)
    h.run_until(lambda: h.tasks)
    text = caplog.text
    assert text.count("Heard for Parachute") >= 3
    assert "Only the wake phrase was heard" in text
    assert "Task #1: showing the command card" in text and "Task #1: running" in text
