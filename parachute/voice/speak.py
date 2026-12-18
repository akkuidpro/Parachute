"""Parachute talks back: short spoken replies with the voices built into Windows.

The speech is made on this PC by Windows (System.Speech, the same voices as Narrator), so nothing
is downloaded and nothing is sent anywhere. Only short things are spoken: "On it", a one-sentence
result, a question Parachute needs answered, and the first sentence of an answer.
The microphone is closed while Parachute speaks, so it never hears itself.
Speech stops at once on Esc twice, on a click on a note, or when a new task starts.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading

log = logging.getLogger("parachute.voice")

MAX_CHARS = 220
RATES = {"slow": -2, "normal": 0, "fast": 2}

# Text is read from stdin, never put into the command line (no quoting problems, no injection).
SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.Rate = {rate}
$s.Volume = {volume}
$name = '{name}'
$culture = '{culture}'
if ($name) {{ $s.SelectVoice($name) }}
elseif ($culture) {{
  $v = $s.GetInstalledVoices() | Where-Object {{ $_.Enabled -and $_.VoiceInfo.Culture.Name -like ($culture + '*') }} | Select-Object -First 1
  if ($v) {{ $s.SelectVoice($v.VoiceInfo.Name) }}
}}
$t = [Console]::In.ReadToEnd()
$s.Speak($t)
"""

LIST_SCRIPT = r"""
Add-Type -AssemblyName System.Speech
(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() |
  Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture.Name }
"""

GERMAN_HINTS = re.compile(r"[äöüß]|\b(ich|ist|und|nicht|der|die|das|bitte|kannst|mach|öffne|wie|was)\b", re.I)
SECRETISH = re.compile(r"\b\d[\d \-]{7,}\d\b|\b(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{20,}\b")

PHRASES = {
    "start": {"en": "On it.", "de": "Mach ich."},
    "need": {"en": "I need you.", "de": "Ich brauche dich."},
}


def guess_language(text: str, heard: str = "") -> str:
    """'de' or 'en': the language you spoke (from speech recognition) or of the text."""
    if heard in ("de", "en"):
        return heard
    return "de" if GERMAN_HINTS.search(text or "") else "en"


def short(text: str, limit: int = MAX_CHARS) -> str:
    """The first sentence or line, without list marks, and never anything that looks secret."""
    t = (text or "").strip()
    t = re.sub(r"^(done|failed|stopped|needs you|answered)[^:]{0,30}:\s*", "", t, flags=re.I)
    first = re.split(r"(?<=[.!?])\s+|\n", t, maxsplit=1)[0]
    first = re.sub(r"^[\-•*\s]+", "", first).strip()
    first = SECRETISH.sub("", first)
    first = re.sub(r"https?://\S+", "", first)
    first = " ".join(first.split())
    if len(first) > limit:
        first = first[: limit - 1].rsplit(" ", 1)[0] + "…"
    return first


class Speaker:
    def __init__(self, enabled: bool = False, speed: str = "normal", volume: int = 90, voice: str = "",
                 runner=None):
        self.enabled = enabled
        self.speed = speed if speed in RATES else "normal"
        self.volume = max(0, min(100, int(volume)))
        self.voice = voice
        self._proc = None
        self._lock = threading.Lock()
        self.runner = runner or self._run_windows  # tests replace this

    @classmethod
    def from_config(cls, cfg) -> "Speaker":
        v = cfg.voice
        return cls(v.enabled, v.speed, v.volume, v.name)

    def say(self, text: str, language: str = "en") -> None:
        """Speaks and waits until done (or stopped). Does nothing when the voice is off."""
        text = short(text)
        if not self.enabled or not text:
            return
        self.stop()
        log.info("Speaking %d characters (%s)", len(text), language)
        try:
            self.runner(text, language)
        except Exception as e:
            log.info("Speaking failed: %s", e.__class__.__name__)

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def _run_windows(self, text: str, language: str) -> None:
        if sys.platform != "win32":
            print(f"[voice]     {text}", flush=True)
            return
        culture = {"de": "de", "en": "en"}.get(language, "")
        script = SCRIPT.format(rate=RATES[self.speed], volume=self.volume,
                               name=self.voice.replace("'", "''"), culture=culture)
        proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self._lock:
            self._proc = proc
        try:
            _, err = proc.communicate(text.encode("utf-8"), timeout=60)
            if proc.returncode not in (0, None) and err:
                log.info("Windows voice problem: %s", err.decode("utf-8", "replace").strip()[:200])
        except subprocess.TimeoutExpired:
            proc.kill()
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None


def installed_voices() -> list[tuple[str, str]]:
    """(name, culture) of the Windows voices on this PC, e.g. ("Microsoft Hedda Desktop", "de-DE")."""
    if sys.platform != "win32":
        return []
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", LIST_SCRIPT],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:
        return []
    voices = []
    for line in out.splitlines():
        if "|" in line:
            name, culture = line.strip().split("|", 1)
            voices.append((name, culture))
    return voices
