import pytest

from parachute import apps, cli
from parachute.agent.loop import instructions
from parachute.voice.correct import Corrector, learn, load_vocabulary, skeleton

APPS = ["Zen", "Zen Private Browsing", "Firefox", "Windows Sandbox", "Zen Browser", "Notepad", "Notepad++", "Google Chrome", "Microsoft Edge", "File Explorer",
        "Spotify", "Discord", "Steam", "Settings", "Calculator", "Word", "Visual Studio Code"]


@pytest.fixture
def fix():
    return Corrector(apps=APPS).correct


@pytest.mark.parametrize("heard,meant", [
    ("open sand browser", "open Zen browser"),
    ("open send browser", "open Zen browser"),
    ("open sent browser and go to youtube", "open Zen browser and go to youtube"),
    ("open fire fox", "open Firefox"),
    ("open crome, then search cats", "open Google Chrome, then search cats"),
    ("open setting", "open Settings"),
    ("open world", "open Word"),
    ("open sand browser and type Hello, World!", "open Zen browser and type Hello, World!"),
])
def test_misheard_app_names_are_fixed(fix, heard, meant):
    assert fix(heard) == meant


@pytest.mark.parametrize("text", [
    "open notepad and type hello",
    "open Notepad",
    "open zen browser",
    "open Zen",
    "open sandbox",
    "open web browser",
    "open the browser",
    "open a new tab",
    "close the window",
    "type hello in notepad",
    "open spotify",
    "search for sand castles",  # not after open/start/... so never touched
])
def test_correct_text_is_left_alone(fix, text):
    assert fix(text) == text


def test_skeleton_merges_similar_sounds():
    assert skeleton("sand browser")[:2] == skeleton("zen browser")[:2]
    assert skeleton("Zen") == skeleton("sen")


def test_zen_is_preferred_over_longer_names():
    c = Corrector(apps=["Zen Private Browsing", "Zen"])
    assert c.correct("open sand browser") == "open Zen browser"


def test_vocabulary_file_and_learning(tmp_path):
    path = tmp_path / "vocabulary.txt"
    assert load_vocabulary(path) == {}  # creates the commented file
    assert learn("Sand", "Zen", path) is True
    assert learn("sand", "Zen", path) is False  # known already
    path.write_text(path.read_text(encoding="utf-8") + "broken line\n", encoding="utf-8")
    vocab = load_vocabulary(path)
    assert vocab == {"sand": "Zen"}
    c = Corrector(apps=[], vocabulary=vocab)
    assert c.correct("please open sand now") == "please open Zen now"
    assert c.fixes[0].source == "learned"
    assert c.correct("search sand castles") == "search sand castles"  # only where an app is expected


def test_unsure_match_is_passed_to_the_model():
    c = Corrector(apps=["Discord", "Notepad"])
    text = c.correct("open this cord")
    assert text.startswith("open this cord")  # not replaced
    c2 = Corrector(apps=["Spotify", "Notepad"])
    c2.threshold = 0.99  # force a fair-only match
    out = c2.correct("open spotifi")
    assert "may mean: Spotify" in out and c2.fixes[0].source == "hint"


def test_app_list_cleanup():
    raw = ["Zen Browser", "zen browser", "Uninstall Zen", "Notepad", "", "  Steam  ", "Python 3.12 Documentation"]
    assert apps._clean(raw) == ["Notepad", "Steam", "Zen Browser"]


def test_prompt_list_is_capped():
    text = apps.prompt_list([f"App number {i}" for i in range(2000)])
    assert len(text) <= apps.MAX_PROMPT_CHARS + 5
    assert text.endswith("...")


def test_agent_instructions_list_app_names():
    text = instructions(1280, 800, "Notepad, Zen Browser")
    assert "Zen Browser" in text and "misheard" in text
    assert "Zen Browser" not in instructions(1280, 800)


def test_voice_fix_command(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_APPS", APPS)
    assert cli.main(["voice", "fix", "open", "sand", "browser"]) == 0
    assert '"open Zen browser"' in capsys.readouterr().out
