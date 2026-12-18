"""`python -m parachute listen`: microphone, tray icon, status dot and hotkey together."""

from __future__ import annotations

import logging
import re
import math
import signal
import sys
import threading
import time

from parachute import config
from parachute.voice.listener import ACTING, LISTENING, PAUSED, Listener, wait_for_cancel

log = logging.getLogger("parachute.voice")

RESULT_LABELS = {"done": "Done", "ask_user": "Needs you", "stopped": "Stopped", "failed": "Failed",
                 "step_limit": "Step limit reached"}


def mic_device(setting: str) -> int | str | None:
    setting = setting.strip()
    if not setting:
        return None
    return int(setting) if setting.isdigit() else setting


def describe_device(device: int | str | None) -> str:
    """Name of the microphone Parachute will open."""
    import sounddevice as sd

    try:
        info = sd.query_devices(device, "input")
    except Exception as e:  # unknown number, or a name matching several devices
        return f"not usable ({e})"
    return f"{info.get('index', device)}  {info['name']}" + ("  (Windows default)" if device is None else "")


def list_devices() -> list[str]:
    import sounddevice as sd

    try:
        default_in = sd.query_devices(None, "input").get("index")
    except Exception:
        default_in = None
    lines = []
    devices = list(sd.query_devices())
    # The same microphone shows up once per Windows audio driver. Show it once: through the
    # driver of the Windows default microphone.
    api = devices[default_in].get("hostapi") if default_in is not None and default_in < len(devices) else None
    for i, d in enumerate(devices):
        if d.get("max_input_channels", 0) > 0 and (api is None or d.get("hostapi") == api):
            mark = "  <- Windows default" if i == default_in else ""
            lines.append(f"{i:3}  {d['name']}{mark}")
    return lines


def hotwords(cfg: config.Config, vocabulary: dict[str, str], apps: list[str]) -> str:
    words = [cfg.listening.wake_phrase] + list(dict.fromkeys(vocabulary.values())) + apps
    return ", ".join(w for w in words if w)


def make_corrector(apps: list[str]):
    from parachute.voice.correct import Corrector, load_vocabulary

    return Corrector(apps=apps, vocabulary=load_vocabulary())


def load_transcriber(cfg: config.Config, hot: str = ""):
    from parachute.voice.transcribe import Transcriber

    li = cfg.listening
    print(f"Loading the speech model '{li.whisper_model}' on this PC ...", flush=True)
    started = time.monotonic()
    t = Transcriber(li.whisper_model, li.whisper_device, li.whisper_compute_type, li.language, hotwords=hot,
                    beam_size=li.whisper_beam_size, languages=li.languages)
    log.info("Whisper model loaded in %.1fs", time.monotonic() - started)
    return t


def build_segmenter(cfg: config.Config):
    from parachute.voice.vad import Segmenter, webrtc_detector

    return Segmenter(webrtc_detector(cfg.listening.vad_aggressiveness))


RECOMMENDED_HINT = "python -m parachute voice download large-v3-turbo  (1.6 GB, one time)"


def voice_test(cfg: config.Config, apps: list[str]) -> int:
    """Microphone -> VAD -> local transcript -> what Parachute would do. Never acts."""
    from parachute.voice.commands import CommandFilter
    from parachute.voice.mic import Microphone

    corrector = make_corrector(apps)
    transcribe = load_transcriber(cfg, hotwords(cfg, corrector.vocabulary, apps))
    li = cfg.listening
    filt = CommandFilter(li.mode, li.wake_phrase, li.pause_phrase, alternates=li.wake_alternates)
    mic = Microphone(mic_device(li.microphone))
    seg = build_segmenter(cfg)
    print(f"Speech model: {li.whisper_model} on {getattr(transcribe, 'device', '?')}  "
          f"(better: {RECOMMENDED_HINT})" if li.whisper_model != "large-v3-turbo" else
          f"Speech model: {li.whisper_model} on {getattr(transcribe, 'device', '?')}")
    print(f"Microphone: {describe_device(mic.device)}")
    print(f"Microphone on. Mode: {li.mode}. Speak, e.g. \"{li.wake_phrase} open notepad\". "
          "Nothing is executed and no audio is saved. Ctrl+C stops.\n")
    mic.open()
    try:
        while True:
            frame = mic.read(0.2)
            if frame is None:
                continue
            audio = seg.push(frame)
            if audio is None:
                continue
            seconds = len(audio) / 32000
            started = time.monotonic()
            text = transcribe(audio)
            del audio
            took = time.monotonic() - started
            d = filt.decide(text)
            fixed = corrector.correct(d.text) if d.kind == "command" else d.text
            meaning = {"command": f'COMMAND -> "{fixed}"' + (f'   (heard "{d.text}")' if fixed != d.text else ""), "pause": "PAUSE LISTENING",
                       "wake_only": "wake phrase only, next sentence is the command",
                       "discard": "ignored"}[d.kind]
            info = getattr(transcribe, "last", {}) or {}
            extra = (f", language {info.get('language', '?')}, sure {info.get('confidence', 0):.0%}"
                     if info else "")
            print(f"[{seconds:4.1f}s speech, {took:3.1f}s to transcribe{extra}] {text or '(nothing)'!r}\n    => {meaning}")
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    finally:
        mic.close()
        print("Microphone closed.")


INFO_ASK = re.compile(
    r"\b(tell me|let me know|show me|how much|how many|what is|what's|whats|which|is it|is the|is this|are the|"
    r"check (?:if|whether|how|what)|find out|compare|price|cost|costs|good deal|worth|summar|"
    r"sag mir|zeig mir|wie viel|wieviel|was kostet|ob |preis|lohnt)\b", re.I)


def wants_information(command: str, result: str) -> bool:
    """The task asked to find something out: keep the result on screen (a note), not just a toast."""
    return bool(INFO_ASK.search(command)) or len(result) > 140


class ListenApp:
    def __init__(self, cfg: config.Config, agent, provider, config_path=None, apps: list[str] | None = None):
        from parachute.voice.commands import CommandFilter
        from parachute.voice.mic import Microphone

        from parachute.voice.speak import Speaker

        apps = apps or []
        self.speaker = Speaker.from_config(cfg)
        self.corrector = make_corrector(apps)
        self._heard: dict[str, str] = {}
        self._fixes: dict[str, list] = {}

        self.cfg = cfg
        self.agent = agent
        self.provider = provider
        self.config_path = config_path
        li = cfg.listening
        self.filter = CommandFilter(li.mode, li.wake_phrase, li.pause_phrase, alternates=li.wake_alternates)
        self.transcribe = load_transcriber(cfg, hotwords(cfg, self.corrector.vocabulary, apps))
        self.indicator = None
        self.tray = None
        self.hotkey = None
        self._last = (PAUSED, "")
        self.listener = Listener(
            mic=Microphone(mic_device(li.microphone)),
            segmenter=build_segmenter(cfg),
            transcribe=self.transcribe,
            command_filter=self.filter,
            run_task=self.run_task,
            preview=self._preview_unless_question,
            on_state=self.on_state,
            notify=self.notify,
            correct=self.correct,
            start_listening=not li.start_paused,
            spotter=self._spotter(),
        )
        self.kill = getattr(agent, "kill", None)
        if self.kill:
            self.kill.on_kill(self._killed)

    # --- callbacks from the listener thread --------------------------------

    def text_for(self, state: str, detail: str) -> str:
        from parachute.ui.indicator import label_for

        li = self.cfg.listening
        return label_for(state, detail, mode=self.filter.mode, wake_phrase=li.wake_phrase, hotkey=li.pause_hotkey)

    def show(self, state: str, detail: str = "") -> None:
        self._last = (state, detail)
        text = self.text_for(state, detail)
        if self.indicator:
            self.indicator.set(state, text)
        if self.tray:
            self.tray.set(state, text)

    def on_state(self, state: str, detail: str) -> None:
        self.show(state, detail)
        if state == PAUSED:
            print("[paused]    microphone closed", flush=True)
        elif state == LISTENING and not detail:
            print(f"[listening] {self.text_for(state, '')}", flush=True)
        elif state == LISTENING:
            print(f"[listening] {detail}", flush=True)

    def notify(self, message: str) -> None:
        print(f"[parachute] {message}", flush=True)
        if self.tray:
            self.tray.notify(message)

    def _spotter(self):
        try:
            from parachute.voice.wake import load_spotter

            return load_spotter(self.cfg.listening.whisper_model, self.transcribe, self.filter,
                                preferred=self.cfg.listening.wake_model)
        except Exception as e:
            log.warning("Quick wake check not available: %s", e)
            return None

    def correct(self, text: str) -> str:
        fixed = self.corrector.correct(text)
        fixes = list(self.corrector.fixes)
        self.checking(fixed)  # "Understanding…" with what was heard under it
        from parachute.voice import sense

        kind = "question" if sense.looks_like_question(fixed) else "task"
        if self.cfg.listening.sense_check and sense.needs_check(fixed):
            started = time.monotonic()
            fixed, _, kind = sense.review(self.provider, fixed, (getattr(self.agent, "apps", "") or "")[:1500])
            log.info("Sense check took %.1fs (%s)", time.monotonic() - started, kind)
        self._kinds = {fixed: kind}
        self._heard = {fixed: text} if fixed != text else {}
        self._fixes = {fixed: fixes}
        return fixed

    def checking(self, command: str) -> None:
        """Shown as soon as the sentence is transcribed, while it is checked (a second or two)."""
        print(f"[checking]  \"{command}\"", flush=True)

    # --- questions and notes ------------------------------------------------------
    NOTE_PHRASES = ("as a note", "als notiz", "pin it", "pin that", "make a note of that", "keep that")

    def kind_of(self, command: str) -> str:
        from parachute.voice import sense

        if any(p in command.lower() for p in self.NOTE_PHRASES) and getattr(self, "_last_answer", None):
            return "note"
        kinds = getattr(self, "_kinds", {})
        if command in kinds:
            return kinds[command]
        return "question" if sense.looks_like_question(command) else "task"  # typed commands

    def _preview_unless_question(self, command: str, stopped) -> bool:
        if self.kind_of(command) in {"question", "note"}:
            return True  # nothing is done on the PC, so there is nothing to cancel
        return self.preview(command, stopped)

    def answer_question(self, command: str) -> str:
        from parachute.agent.answer import answer

        self.show(ACTING, f"Thinking about: {command}")
        text = answer(self.provider, command, web_search=bool(self.cfg.privacy.web_search))
        self._last_answer = (command, text)
        self.show_answer(command, text)
        return "Answered: " + text

    def show_answer(self, question: str, text: str) -> None:
        print(f"\n[answer]    {question}\n{text}\n", flush=True)

    def show_note(self, title: str, text: str) -> None:
        print(f"[note]      {title}: {text}", flush=True)

    def preview(self, command: str, stopped) -> bool:
        from parachute.ui.keys import EscWatcher

        delay = self.cfg.listening.confirm_delay_seconds
        heard = self._heard.pop(command, "")
        learned = [f for f in self._fixes.get(command, []) if f.source == "learned"]
        note = f'   (heard "{heard}"' + (", learned fix" if learned else "") + ")" if heard else ""
        print(f'[heard]     "{command}"{note}  runs in {delay:g}s, press Esc to cancel', flush=True)
        with EscWatcher() as esc:
            cancelled = lambda: esc.pressed or stopped()  # noqa: E731
            remaining = delay
            while remaining > 0:
                self.show(ACTING, f'Running in {math.ceil(remaining)}s: "{command}"{note}  (Esc cancels)')
                chunk = min(1.0, remaining)
                if not wait_for_cancel(chunk, cancelled):
                    return False
                remaining -= chunk
            return not cancelled()

    def _capture_without_dot(self) -> None:
        """The model must never see Parachute's own status dot (it took it as proof of progress)."""
        screen = self.agent.screen
        original = screen.capture

        def capture(*args, **kwargs):
            if self.indicator:
                with self.indicator.hidden():
                    return original(*args, **kwargs)
            return original(*args, **kwargs)

        screen.capture = capture

    def _learn(self, fixes, outcome: str) -> None:
        """After a confirmed success, remember the fixes so they are instant next time."""
        from parachute.voice.correct import learn

        for f in fixes:
            meant = f.meant
            if f.source == "hint":  # the model chose; learn it only if its result names one candidate
                named = [c for c in f.meant.split("|") if c.lower() in outcome.lower()]
                if len(named) != 1:
                    continue
                meant = named[0]
            elif f.source != "auto":
                continue
            if learn(f.heard, meant):
                self.corrector.vocabulary[f.heard] = meant
                print(f'[learned]   "{f.heard}" = {meant}  (saved in vocabulary.txt)', flush=True)

    def on_step(self, n: int, text: str) -> None:
        print(f"  {n:2}. {text}", flush=True)

    def on_phase(self, n: int, text: str, command: str) -> None:
        """Live progress (the GUI shows it in the bar)."""

    def _killed(self) -> None:
        speaker = getattr(self, "speaker", None)
        if speaker is not None:
            speaker.stop()  # Esc twice also silences Parachute at once
        was = self.listener.state
        self.listener.set_listening(False, "kill switch")
        if was == ACTING:
            self.notify("Stopped: Esc pressed twice. Listening is paused.")
        else:
            print("[kill]      Esc pressed twice: listening paused", flush=True)

    def say(self, text: str, command: str = "") -> None:
        """Short spoken reply (if the voice is on). The microphone is closed during tasks, so
        Parachute never hears itself."""
        speaker = getattr(self, "speaker", None)
        if speaker is None or not speaker.enabled:
            return
        from parachute.voice.speak import guess_language

        heard = (getattr(self.transcribe, "last", None) or {}).get("language", "") if hasattr(self, "transcribe") else ""
        speaker.say(text, guess_language(command or text, heard))

    def run_task(self, command: str, stopped) -> str:
        summary = self._run_task(command, stopped)
        if not stopped() and not (self.kill and self.kill.triggered):
            self.say(summary, command)
        return summary

    def _run_task(self, command: str, stopped) -> str:
        speaker = getattr(self, "speaker", None)
        if speaker is not None:
            speaker.stop()
        kind = self.kind_of(command)
        getattr(self, "_kinds", {}).pop(command, None)
        if kind == "question":
            log.info("This is a question: answered without touching the PC")
            return self.answer_question(command)
        if kind == "note":
            question, text = self._last_answer
            self.show_note(question[:80], text)
            return "Done: the answer is pinned as a note."
        self.agent.show_note = self.show_note
        self.show(ACTING, f"Acting: {command}")
        from parachute.voice.speak import PHRASES, guess_language

        self.say(PHRASES["start"][guess_language(command)], command)
        kill = self.kill
        if kill:
            kill.reset()
        self.agent.should_stop = lambda: stopped() or bool(kill and kill.triggered)
        self.agent.on_step = self.on_step
        self.agent.on_phase = lambda n, text: self.on_phase(n, text, command)
        self.recent = ([command] + [c for c in getattr(self, "recent", []) if c != command])[:3]
        result = self.agent.run(command)
        if kill and kill.triggered:
            return f"Stopped by the kill switch after {result.steps} step(s). Listening is paused."
        if result.status == "done":
            self._learn(self._fixes.pop(command, []), result.message)
            if wants_information(command, result.message):
                # "tell me if the Öhlins is a good price": the findings stay on screen as a note
                self._last_answer = (command, result.message)
                self.show_answer(command, result.message)
        label = RESULT_LABELS.get(result.status, result.status)
        if result.status == "ask_user":
            return f"Needs you: {result.message} Say the command again with that detail."
        return f"{label} after {result.steps} step(s): {result.message}"

    # --- controls ----------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        self.filter.mode = mode
        self.cfg.listening.mode = mode
        try:
            config.set_value("listening", "mode", mode, self.config_path)
        except Exception as e:
            log.warning("Could not save mode: %s", e)
        log.info("Mode switched to %s", mode)
        print(f"[mode]      {mode} mode" + ("  WARNING: everything you say is a command" if mode == "open" else ""))
        self.show(*self._last)

    def quit(self) -> None:
        self.listener.quit()

    # --- main --------------------------------------------------------------

    def run(self) -> int:
        from parachute.ui.keys import Hotkey
        from parachute.ui.tray import Tray

        li = self.cfg.listening
        self._capture_without_dot()
        worker = threading.Thread(target=self.listener.run, name="listener", daemon=True)
        self.tray = Tray(
            is_listening=lambda: self.listener.listening_wanted,
            toggle=lambda: self.listener.toggle("tray"),
            get_mode=lambda: self.filter.mode,
            set_mode=self.set_mode,
            quit=self.quit,
            wake_phrase=li.wake_phrase,
            hotkey=li.pause_hotkey,
        )
        self.tray.start()
        self.hotkey = Hotkey(li.pause_hotkey, lambda: self.listener.toggle("hotkey"))
        self.hotkey.start()
        previous = signal.signal(signal.SIGINT, lambda *a: self.quit())

        print(f"\nMicrophone: {describe_device(mic_device(li.microphone))}")
        print("Parachute is running. Tray icon: green = listening, grey = paused, orange = acting.")
        print(f"  {li.pause_hotkey} or the tray icon turns listening on and off; saying "
              f"\"{li.pause_phrase}\" pauses it.")
        if self.filter.mode == "open":
            print("  WARNING: open mode. Everything the microphone hears is a command, "
                  "including TV, calls and other people.")
            self.notify("Open mode: everything you say is a command, including TV, calls and other people.")
        if li.start_paused:
            print(f"  Started PAUSED with the microphone closed. Press {li.pause_hotkey} to start listening.")
        print("  Esc twice quickly stops a running task at once and pauses listening.")
        print("  Ctrl+C here or Quit in the tray menu stops Parachute.\n", flush=True)

        worker.start()
        try:
            if self.cfg.ui.show_indicator_dot:
                from parachute.ui.indicator import Indicator

                self.indicator = Indicator(self.cfg.ui.indicator_position)
                self.show(*self._last)

                def tick() -> None:
                    if self.listener.quitting:
                        self.indicator.root.quit()

                self.indicator.every_tick(tick)
                self.indicator.run()
            else:
                while not self.listener.quitting:
                    time.sleep(0.2)
        finally:
            self.listener.quit()
            worker.join(timeout=15)
            self.hotkey.stop()
            self.tray.stop()
            if self.indicator:
                self.indicator.close()
            signal.signal(signal.SIGINT, previous)
            print("Parachute stopped. Microphone closed.")
        return 0


def listen(cfg: config.Config, agent, provider, config_path=None, apps: list[str] | None = None) -> int:
    if sys.platform != "win32":
        print("Note: the tray, dot and hotkey are built for Windows.", file=sys.stderr)
    app = ListenApp(cfg, agent, provider, config_path, apps)
    return app.run()

