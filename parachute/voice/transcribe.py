"""Local speech-to-text with faster-whisper. Audio never leaves this PC.

The model is downloaded once (python -m parachute voice download) into
%LOCALAPPDATA%\\Parachute\\whisper and afterwards loaded offline only.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from parachute import paths

log = logging.getLogger("parachute.voice")

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")


class TranscriberError(RuntimeError):
    pass


def model_dir(name: str) -> Path:
    p = Path(name)
    if p.is_absolute() or p.exists():
        return p  # the user pointed at their own model folder
    return paths.data_dir() / "whisper" / name


def is_downloaded(name: str) -> bool:
    return (model_dir(name) / "model.bin").exists()


def download(name: str) -> Path:
    """The one network call of the voice part, run only when you ask for it."""
    from faster_whisper import download_model

    log.info("Downloading speech model %s (%s)", name, size_of(name))

    target = model_dir(name)
    target.mkdir(parents=True, exist_ok=True)
    path = download_model(name, output_dir=str(target))
    log.info("Whisper model %s downloaded", name)
    return Path(path)


# Approximate one-time download sizes, for the messages.
SIZES = {"tiny": "75 MB", "base": "145 MB", "small": "480 MB", "medium": "1.5 GB",
         "large-v3-turbo": "1.6 GB", "turbo": "1.6 GB", "large-v3": "3 GB"}
RECOMMENDED = "large-v3-turbo"  # multilingual (English + German), much better than small, still quick


SHORT_CLIP_S = 1.6  # clips shorter than this (mostly the wake phrase alone) are decoded quickly


def size_of(name: str) -> str:
    return SIZES.get(name, "a few hundred MB to a few GB")


def _pick_device(device: str, compute_type: str) -> tuple[str, str]:
    """'auto' uses an NVIDIA graphics card when one works, otherwise the CPU."""
    if device != "auto":
        return device, compute_type
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", compute_type


class Transcriber:
    def __init__(self, name: str, device: str = "auto", compute_type: str = "int8", language: str = "",
                 hotwords: str = "", beam_size: int = 5, languages: str = "en, de"):
        if not is_downloaded(name):
            raise TranscriberError(
                f"The speech model '{name}' is not on this PC yet. Run once: python -m parachute voice download {name}"
            )
        os.environ["HF_HUB_OFFLINE"] = "1"  # never fetch anything while listening
        from faster_whisper import WhisperModel

        self.name = name
        threads = min(8, os.cpu_count() or 4)
        dev, ct = _pick_device(device, compute_type)
        try:
            self.model = WhisperModel(str(model_dir(name)), device=dev, compute_type=ct, cpu_threads=threads,
                                      local_files_only=True)
        except Exception as e:
            if dev == "cpu":
                raise
            log.warning("Graphics card not usable for speech (%s); using the CPU", e)
            dev, ct = "cpu", compute_type
            self.model = WhisperModel(str(model_dir(name)), device=dev, compute_type=ct, cpu_threads=threads,
                                      local_files_only=True)
        self.device = f"{dev}/{ct}"
        log.info("Speech model %s on %s", name, self.device)
        self.language = language or None
        # When language is empty: Whisper guesses, but only between these (stops "Dutch" guesses).
        self.languages = [x.strip() for x in languages.split(",") if x.strip()]
        self.beam_size = max(1, beam_size)
        # Words Whisper should expect (wake phrase, your vocabulary, app names). Kept short:
        # Whisper only reads about 220 tokens of it.
        self.hotwords = hotwords[:400] or None
        self.last: dict = {}

    def _pick_language(self, audio) -> str | None:
        if self.language:
            return self.language
        if len(self.languages) == 1:
            return self.languages[0]
        if not self.languages:
            return None
        try:
            _, _, probs = self.model.detect_language(audio)
            allowed = [(lang, p) for lang, p in probs if lang in self.languages]
            if allowed:
                return max(allowed, key=lambda lp: lp[1])[0]
        except Exception as e:
            log.debug("Language detection failed: %s", e)
        return None

    def __call__(self, pcm16: bytes) -> str:
        import math
        import time

        import numpy as np

        started = time.monotonic()
        audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
        audio = normalise(audio)
        short = audio.size < SHORT_CLIP_S * 16000 and not getattr(self, "_careful", False)  # "hey sky": fast
        if short and not self.language:
            lang = getattr(self, "_last_lang", None) or (self.languages[0] if self.languages else None)
        else:
            lang = self._pick_language(audio)
        self._last_lang = lang or getattr(self, "_last_lang", None)
        segments, info = self.model.transcribe(
            audio, language=lang, beam_size=1 if short else self.beam_size, temperature=[0.0, 0.2, 0.4, 0.6],
            vad_filter=False, condition_on_previous_text=False, without_timestamps=True,
            no_speech_threshold=0.6, hotwords=self.hotwords,
        )
        # Skip parts Whisper itself thinks were not speech (noise, music, silence).
        segments = list(segments)
        kept = [s for s in segments if s.no_speech_prob < 0.6]
        if getattr(self, "_careful", False) and len(kept) < len(segments):
            kept = segments  # second reading: keep parts Whisper was unsure about, too
        text = " ".join(s.text.strip() for s in kept).strip()
        conf = math.exp(sum(s.avg_logprob for s in kept) / len(kept)) if kept else 0.0
        self.last = {"text": text, "language": lang or getattr(info, "language", "?"), "confidence": conf,
                     "seconds": time.monotonic() - started, "model": self.name, "device": self.device}
        return text


def _again(self, pcm16: bytes) -> str:
    """Read the same audio once more, carefully: full beam search and a fresh language guess
    (no quick path). Used when a long sentence came out as only "hey sky"."""
    keep = getattr(self, "_last_lang", None)
    try:
        self._careful, self._last_lang = True, None
        return self(pcm16)
    finally:
        self._careful = False
        self._last_lang = keep


Transcriber.again = _again


def normalise(audio):
    """Quiet microphones: raise the level (at most 8x) so Whisper hears the words clearly."""
    import numpy as np

    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if 0.0 < peak < 0.3:
        audio = audio * min(8.0, 0.6 / peak)
    return np.clip(audio, -1.0, 1.0)
