"""Fix misheard app names in a spoken command, e.g. "open sand browser" -> "open Zen Browser".

Only words in an app position are looked at: right after "open", "start", "close", "switch to",
"in", ... Exact app names are never changed, and nothing else in the sentence is touched.
1. Fixes learned earlier (vocabulary.txt next to config.toml). Parachute adds to it by itself
   after a corrected command finished successfully; you can edit it but never have to.
2. Spelling + sound-alike matching against the apps installed on this PC, ignoring generic
   words ("sand browser" -> Zen). Clear matches are replaced; fair or tied ones are passed
   to the model as a hint with the candidates instead.
"""

from __future__ import annotations

import difflib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from parachute import paths
from parachute.voice.commands import normalize

log = logging.getLogger("parachute.voice")

TRIGGERS = {"open", "start", "launch", "run", "close", "quit", "exit", "minimize", "maximize",
            "show", "to", "in", "with", "using", "use", "into", "from"}
STOP_START = {"the", "a", "an", "my", "this", "that", "new", "it", "me", "and", "all", "some", "then"}
VENDORS = {"google", "microsoft", "mozilla", "adobe", "apple", "windows", "the"}
# Words that describe the kind of app, not its name ("zen browser" means the app "Zen").
GENERIC = {"browser", "browsers", "app", "apps", "application", "editor", "player", "program", "window"}
BROWSERS = {"zen", "firefox", "chrome", "edge", "opera", "brave", "vivaldi", "librewolf", "floorp",
            "waterfox", "chromium", "tor", "arc", "mullvad", "thorium", "ungoogled"}
AMBIGUOUS_MARGIN = 0.04


@dataclass
class Fix:
    heard: str
    meant: str
    source: str  # learned | auto | hint (hint: meant lists candidates)

VOCABULARY_HEADER = """\
# Parachute vocabulary: app names the speech recognition got wrong.
# Parachute adds lines here by itself when a corrected command worked. You never have to
# edit this file, but you can (restart Parachute afterwards). One per line:
#   what it hears = the app you meant
# Example:   sand = Zen
# They are only used where an app name is expected ("open sand" -> "open Zen").
"""


def vocabulary_file() -> Path:
    return paths.config_dir() / "vocabulary.txt"


def load_vocabulary(path: Path | None = None) -> dict[str, str]:
    path = path or vocabulary_file()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(VOCABULARY_HEADER, encoding="utf-8")
        return {}
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        heard, meant = (s.strip() for s in line.split("=", 1))
        if normalize(heard) and meant:
            out[normalize(heard)] = meant
    return out


def learn(heard: str, meant: str, path: Path | None = None) -> bool:
    """Remember a fix for next time. Returns False if it was known already."""
    path = path or vocabulary_file()
    vocab = load_vocabulary(path)
    key = normalize(heard)
    if not key or vocab.get(key) == meant or key == normalize(meant):
        return False
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{key} = {meant}\n")
    log.info("Learned speech fix %r -> %r", key, meant)
    return True


def skeleton(text: str) -> str:
    """Rough sound-alike key: consonants only, similar sounds merged (s/z/c, d/t, b/p, ...)."""
    t = normalize(text).replace("'", "")
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "kw"), ("x", "ks"), ("wh", "w"), ("th", "t")):
        t = t.replace(a, b)
    t = re.sub(r"c(?=[eiy])", "s", t)
    t = t.translate(str.maketrans("zcqdbvg", "skktpfk"))
    words = []
    for w in t.split():
        w = re.sub(r"[aeiouy]", "", w) or w[:1]
        w = re.sub(r"(.)\1+", r"\1", w)
        words.append(w)
    return " ".join(words)


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class Target:
    name: str  # display name, e.g. "Google Chrome"
    words: list[str]  # name words without vendor/generic words, e.g. ["chrome"]
    skel: str
    browser: bool


@dataclass
class Corrector:
    apps: list[str] = field(default_factory=list)
    vocabulary: dict[str, str] = field(default_factory=dict)
    threshold: float = 0.78

    def __post_init__(self):
        self.targets: list[Target] = []
        self.hints: list[str] = []
        self.fixes: list[Fix] = []
        self.vocabulary = {normalize(k): v for k, v in self.vocabulary.items()}
        for name in self.apps:
            words = normalize(name).split()
            if not words:
                continue
            browser = any(w in BROWSERS or w.startswith("brows") for w in words)
            variants = [words]
            core = [w for w in words if w not in GENERIC]
            if core and core != words:
                variants.append(core)  # "Zen Browser" is also "zen"
            if len(core) > 1 and core[0] in VENDORS:
                variants.append(core[1:])  # "Google Chrome" is also "chrome"
            for v in variants:
                self.targets.append(Target(name, v, skeleton(" ".join(v)), browser))
        self.exact = {" ".join(t.words) for t in self.targets}

    def _candidates(self, words: list[str], i: int) -> list[tuple[float, int, Target, bool]]:
        """Scored (score, word count, target, strong) for app names that could start at words[i]."""
        found = []
        for n in (1, 2, 3):
            gram_words = words[i:i + n]
            if len(gram_words) < n or any(w in GENERIC or w in STOP_START for w in gram_words):
                break
            gram = " ".join(gram_words)
            if len(gram.replace(" ", "")) < 3:
                continue
            # "<something> browser": the user wants a browser, so compare by sound with browsers only.
            browser_ctx = i + n < len(words) and words[i + n] in {"browser", "browsers"}
            gram_skel = skeleton(gram)
            for t in self.targets:
                if browser_ctx and not t.browser:
                    continue
                if abs(len(t.words) - n) > (0 if browser_ctx else 1):
                    continue
                plain = _ratio(gram, " ".join(t.words))
                sound = _ratio(gram_skel, t.skel)
                if browser_ctx:
                    score = 0.7 * sound + 0.3 * plain
                    strong = sound >= 0.66 and score >= 0.6
                    fair = sound >= 0.5 and score >= 0.5
                else:
                    score = (plain + sound) / 2
                    strong = sound >= 0.8 and plain >= 0.5 and score >= self.threshold
                    fair = sound >= 0.7 and plain >= 0.4 and score >= 0.65
                if strong or fair:
                    found.append((score, n, t, strong))
        # Best first; on a tie prefer the shorter, main app ("Zen" over "Zen Private Browsing").
        found.sort(key=lambda c: (-round(c[0], 2), len(c[2].name)))
        return found

    def correct(self, text: str) -> str:
        """Return the command with misheard app names replaced; other words keep their
        original spelling, case and punctuation (they may be text to type). If two apps fit
        about equally well, nothing is replaced and a hint for the model is added instead."""
        self.hints, self.fixes = [], []
        if not self.targets and not self.vocabulary:
            return text
        tokens = text.split()
        keep = [k for k, tok in enumerate(tokens) if normalize(tok)]
        words = [normalize(tokens[k]).replace(" ", "") for k in keep]
        replaced: dict[int, tuple[int, str]] = {}  # first word index -> (count, app name)
        i = 0
        while i < len(words):
            after_trigger = i > 0 and words[i - 1] in TRIGGERS
            if not after_trigger or words[i] in STOP_START or words[i] in GENERIC:
                i += 1
                continue
            learned = next((n for n in (3, 2, 1) if i + n <= len(words) and " ".join(words[i:i + n]) in self.vocabulary), 0)
            if learned:
                heard = " ".join(words[i:i + learned])
                replaced[i] = (learned, self.vocabulary[heard])
                self.fixes.append(Fix(heard, self.vocabulary[heard], "learned"))
                i += learned
                continue
            exact = next((n for n in (3, 2, 1) if " ".join(words[i:i + n]) in self.exact), 0)
            if exact:
                i += exact  # already an exact app name
                continue
            found = self._candidates(words, i)
            if not found:
                i += 1
                continue
            score, n, target, strong = found[0]
            heard = " ".join(words[i:i + n])
            rivals = [c for c in found[1:] if c[2].name != target.name and score - c[0] < AMBIGUOUS_MARGIN
                      and not c[2].name.lower().startswith(target.name.lower())]
            if rivals or not strong:
                # Not sure enough to replace: let the model pick from the candidates.
                names = list(dict.fromkeys([target.name] + [c[2].name for c in found[1:4]]))[:4]
                self.hints.append(f'"{heard}" may mean: {", ".join(names)}')
                self.fixes.append(Fix(heard, "|".join(names), "hint"))
                i += n
                continue
            replaced[i] = (n, target.name)
            self.fixes.append(Fix(heard, target.name, "auto"))
            i += n
        if self.hints:
            text = text + "  [speech recognition unsure: " + "; ".join(self.hints) + "]"
        if not replaced:
            return text
        out, k = [], 0
        while k < len(tokens):
            if k in keep and keep.index(k) in replaced:
                n, name = replaced[keep.index(k)]
                last = keep[keep.index(k) + n - 1]
                tail = re.match(r".*?([^\w']*)$", tokens[last]).group(1)  # keep a trailing comma etc.
                out.append(name + tail)
                k = last + 1
                continue
            out.append(tokens[k])
            k += 1
        return " ".join(out)
