"""Fast wake-phrase check while you are still speaking.

A small speech model looks at the first second or two of what you say. As soon as it hears
"hey sky" (or another variant), the bar shows "Listening…" — while the rest of the sentence keeps
being recorded into the same in-memory buffer. The big model then reads the whole sentence.
Audio stays in memory only, like everywhere else.
"""

from __future__ import annotations

import logging
import time

from parachute.voice.commands import CommandFilter, normalize

log = logging.getLogger("parachute.voice")

# Smallest first. Only models already on this PC are used: nothing is downloaded for this.
WAKE_MODELS = ("tiny", "base", "small")


class WakeSpotter:
    def __init__(self, transcribe, command_filter: CommandFilter):
        self.transcribe = transcribe  # quick model: pcm16 bytes -> text
        self.filter = command_filter
        self.last_seconds = 0.0

    def text(self, pcm16: bytes) -> str | None:
        """What the quick model hears, or None when it failed."""
        started = time.monotonic()
        try:
            return self.transcribe(pcm16)
        except Exception as e:
            log.debug("Wake check failed: %s", e)
            return None
        finally:
            self.last_seconds = time.monotonic() - started

    def heard_wake(self, pcm16: bytes) -> bool:
        text = self.text(pcm16)
        words = normalize(text or "").split()
        return bool(words) and self.filter._strip_wake(words) is not None


class QuickTranscriber:
    """A small model tuned for speed: greedy, English, no language detection."""

    def __init__(self, name: str, threads: int = 4):
        import os

        from faster_whisper import WhisperModel

        from parachute.voice.transcribe import model_dir

        os.environ["HF_HUB_OFFLINE"] = "1"
        self.name = name
        self.model = WhisperModel(str(model_dir(name)), device="cpu", compute_type="int8", cpu_threads=threads,
                                  local_files_only=True)

    def __call__(self, pcm16: bytes) -> str:
        import numpy as np

        from parachute.voice.transcribe import normalise

        audio = normalise(np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0)
        segments, _ = self.model.transcribe(audio, language="en", beam_size=1, temperature=0.0,
                                            condition_on_previous_text=False, without_timestamps=True,
                                            vad_filter=False)
        return " ".join(s.text.strip() for s in segments).strip()


def load_spotter(main_model: str, main_transcriber, command_filter: CommandFilter, preferred: str = "tiny"):
    """Use the fastest speech model on this PC for the wake check (tiny if it is there).

    The main model is reused only when nothing smaller is on disk. Nothing is downloaded here.
    """
    from parachute.voice.transcribe import is_downloaded

    order = list(WAKE_MODELS)
    if preferred and preferred in order:
        order.remove(preferred)
        order.insert(0, preferred)
    for name in order:
        if name == main_model:
            break  # nothing smaller than the main model: reuse it below
        if not is_downloaded(name):
            continue
        try:
            started = time.monotonic()
            quick = QuickTranscriber(name)
            log.info("Quick wake check uses the %s model (loaded in %.1fs)", name, time.monotonic() - started)
            return WakeSpotter(quick, command_filter)
        except Exception as e:
            log.warning("Quick wake model %s not usable: %s", name, e)
    if main_model in WAKE_MODELS:
        log.info("Quick wake check uses the main %s model", main_model)
        return WakeSpotter(main_transcriber, command_filter)
    log.info("No small speech model on this PC: the wake phrase is found after you stop speaking")
    return None


def wants_download(wake_model: str, main_model: str) -> bool:
    """True when the tiny wake model is wanted but not on this PC yet (we then ask once)."""
    from parachute.voice.transcribe import is_downloaded

    return bool(wake_model) and wake_model in WAKE_MODELS and wake_model != main_model and not is_downloaded(wake_model)
