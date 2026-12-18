"""What to do with a transcript: wake phrase, open mode, pause phrase."""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass


def normalize(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^\w\s']", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_prefix(words: list[str], phrase: list[str], cutoff: float) -> list[str] | None:
    """If words start with phrase (allowing small transcription errors), return the rest."""
    n = len(phrase)
    if len(words) < n:
        return None
    head = " ".join(words[:n])
    if head == " ".join(phrase) or difflib.SequenceMatcher(None, head, " ".join(phrase)).ratio() >= cutoff:
        return words[n:]
    return None


def _close(word: str, name: str) -> bool:
    word = word.removesuffix("'s")
    return word == name or difflib.SequenceMatcher(None, word, name).ratio() >= 0.75


# Phrases Whisper tends to invent from noise or silence. Never treated as commands.
NOISE_PHRASES = {
    "you", "thank you", "thanks", "thank you for watching", "thanks for watching", "bye",
    "okay", "ok", "uh", "um", "hmm", "so", "yeah", "the", "music", "applause",
    "danke", "vielen dank", "tschüss", "untertitel im auftrag des zdf",
}


GREETINGS = ("hey", "hello", "hi", "hallo")
# How Whisper sometimes writes those greetings. Ordinary words ("the sky") never count.
GREETING_SPELLINGS = set(GREETINGS) | {"hay", "hei", "hej", "high", "halo", "helo", "hullo", "ey", "heya", "hy"}


def assistant_name(wake_phrase: str) -> str:
    """'hey sky' -> 'sky'. The name is the last word of the wake phrase."""
    words = normalize(wake_phrase).split()
    return words[-1] if words else ""


def wake_variants(wake_phrase: str) -> list[list[str]]:
    """'hey sky' -> hey sky, hello sky, hi sky, hallo sky and plain 'sky' (longest first)."""
    name = assistant_name(wake_phrase)
    phrases = [normalize(wake_phrase)] + [f"{g} {name}" for g in GREETINGS] + [name]
    out = []
    for ph in phrases:
        words = ph.split()
        if words and words not in out:
            out.append(words)
    return sorted(out, key=len, reverse=True)


@dataclass
class Decision:
    kind: str  # command | pause | wake_only | discard
    text: str = ""


class CommandFilter:
    """Wake mode: only speech starting with the wake phrase counts. A bare wake phrase
    opens a short window in which the next utterance is the command.
    Open mode: everything counts. "pause listening" pauses in both modes."""

    def __init__(self, mode: str, wake_phrase: str, pause_phrase: str, *, alternates: str = "",
                 follow_up_s: float = 12.0, clock=time.monotonic):
        self.mode = mode
        self.wake = normalize(wake_phrase).split()
        self.wakes = wake_variants(wake_phrase)
        # Common mishearings of the wake phrase. They count only when a command follows,
        # and must match exactly, so ordinary speech doesn't wake Parachute.
        self.alternates = [normalize(a).split() for a in alternates.split(",") if normalize(a)]
        self.pause = normalize(pause_phrase)
        self.follow_up_s = follow_up_s
        self.clock = clock
        self._armed_until = 0.0

    @property
    def armed(self) -> bool:
        """A bare wake phrase was heard a moment ago: the next sentence is the command."""
        return self.clock() < self._armed_until

    def maybe_wake(self, text: str) -> bool:
        """Lenient pre-check on the quick model's text: could this sentence hold the wake phrase
        (or the pause phrase)? Near misses count, so the big model can still decide."""
        words = normalize(text).split()
        if not words:
            return False
        if self._strip_wake(words) is not None:
            return True
        if self.pause and self.pause.split()[0] in words:
            return True
        name = self.wakes[-1][0] if self.wakes else ""
        head = words[:4]
        if any(w == name or difflib.SequenceMatcher(None, w.removesuffix("'s"), name).ratio() >= 0.6 for w in head):
            return True
        for alt in self.alternates:
            if " ".join(alt) in " ".join(words[: len(alt) + 2]):
                return True
        return any(len(p) > 1 and p[0] not in GREETING_SPELLINGS and _strip_prefix(words, p, 0.6) is not None
                   for p in self.wakes)

    def after_heard_wake(self, transcript: str) -> Decision:
        """The quick model heard the wake phrase: drop the first one or two words if they look
        like a greeting or the name, and keep the rest as the command."""
        words = normalize(transcript).split()
        name = self.wakes[-1][0] if self.wakes else ""
        def like_name(word: str, cutoff: float) -> bool:
            return difflib.SequenceMatcher(None, word.removesuffix("'s"), name).ratio() >= cutoff \
                or any(word in alt for alt in self.alternates)

        rest = words
        if rest and rest[0] in GREETING_SPELLINGS:
            rest = rest[1:]
            if rest and like_name(rest[0], 0.3):  # "hey guy", "hey skye": the name, written oddly
                rest = rest[1:]
        elif rest and like_name(rest[0], 0.5):
            rest = rest[1:]
        body = " ".join(rest)
        if not body or body in NOISE_PHRASES:
            self._armed_until = self.clock() + self.follow_up_s
            return Decision("wake_only")
        if body == self.pause or body.startswith(self.pause + " "):
            return Decision("pause")
        self._armed_until = 0.0
        return Decision("command", body)

    def _strip_wake(self, words: list[str]) -> list[str] | None:
        name = self.wakes[-1][0] if self.wakes else ""
        if len(words) >= 2 and words[0] in GREETING_SPELLINGS and _close(words[1], name):
            return words[2:]  # hey / hello / hi / hallo + name (small mishearings of the name allowed)
        if words and words[0] == name:  # the bare name: only exactly, as the first word
            return words[1:]
        for phrase in self.wakes:  # a custom wake phrase like "okay computer"
            if len(phrase) > 1 and phrase[0] not in GREETING_SPELLINGS:
                rest = _strip_prefix(words, phrase, 0.8)
                if rest is not None:
                    return rest
        return None

    def decide(self, transcript: str) -> Decision:
        words = normalize(transcript).split()
        if not words or " ".join(words) in NOISE_PHRASES:
            return Decision("discard")
        rest = self._strip_wake(words)
        if rest is None:
            for alt in self.alternates:
                if len(words) > len(alt) and words[: len(alt)] == alt:
                    rest = words[len(alt):]
                    break
        body = " ".join(rest if rest is not None else words)
        if body == self.pause or body.startswith(self.pause + " ") or " ".join(words) == self.pause:
            return Decision("pause")
        if self.mode == "open":
            if not body or body in NOISE_PHRASES:
                return Decision("discard")
            return Decision("command", body)
        if rest is not None:
            if rest and " ".join(rest) not in NOISE_PHRASES:
                self._armed_until = 0.0
                return Decision("command", " ".join(rest))
            self._armed_until = self.clock() + self.follow_up_s
            return Decision("wake_only")
        if self.clock() < self._armed_until:
            self._armed_until = 0.0
            return Decision("command", " ".join(words))
        return Decision("discard")
