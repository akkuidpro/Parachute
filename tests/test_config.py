import tomllib

import pytest

from parachute import config, paths


def test_default_file_matches_dataclass_defaults():
    data = tomllib.loads(config.default_config_text())
    assert config.from_dict(data) == config.Config()


def test_first_load_creates_file_and_uses_safe_defaults():
    cfg, path, created = config.load()
    assert created and path == paths.config_file() and path.exists()
    assert cfg.listening.mode == "wake"
    assert cfg.listening.start_paused is True
    assert cfg.listening.pause_hotkey == "ctrl+alt+p"
    assert cfg.agent.max_steps == 25
    assert cfg.privacy.consent_given is False
    assert cfg.privacy.save_screenshots is False
    _, _, created_again = config.load()
    assert created_again is False


def test_save_roundtrip():
    cfg = config.Config()
    cfg.listening.mode = "open"
    cfg.listening.wake_phrase = "hey parachute"
    path = config.save(cfg)
    loaded, _, _ = config.load(path)
    assert loaded == cfg


@pytest.mark.parametrize(
    "data, fragment",
    [
        ({"listening": {"mode": "always"}}, "[listening] mode"),
        ({"listening": {"wake_phrase": "  "}}, "wake_phrase cannot be empty"),
        ({"listening": {"start_paused": "yes"}}, "true or false"),
        ({"listening": {"pause_hotkey": "p"}}, "pause_hotkey"),
        ({"listening": {"pause_hotkey": "ctrl+meta+p"}}, "pause_hotkey"),
        ({"agent": {"max_steps": 100}}, "max_steps must be 1 to 25"),
        ({"agent": {"max_steps": 2.5}}, "whole number"),
        ({"provider": {"kind": "gemini"}}, "[provider] kind"),
        ({"provider": {"kind": "local"}}, "needs base_url"),
        ({"provider": {"kind": "api_key"}}, "needs model"),
        ({"provider": {"base_url": "https://example.com/v1"}}, "this PC or your private network"),
        ({"provider": {"base_url": "ftp://127.0.0.1"}}, "must look like"),
        ({"logging": {"level": "LOUD"}}, "[logging] level"),
        ({"nope": {}}, "Unknown section [nope]"),
        ({"agent": {"turbo": True}}, "Unknown setting [agent] turbo"),
    ],
)
def test_invalid_values_give_plain_messages(data, fragment):
    with pytest.raises(config.ConfigError) as e:
        config.from_dict(data)
    assert fragment in str(e.value)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://192.168.1.20:8080/v1", "http://[::1]:8000/v1"]
)
def test_local_base_urls_allowed(url):
    cfg = config.from_dict({"provider": {"kind": "local", "base_url": url, "model": "llama3"}})
    assert cfg.provider.base_url == url


def test_hotkey_parsing():
    assert config.parse_hotkey("Ctrl+Alt+P") == (frozenset({"ctrl", "alt"}), "p")
    assert config.parse_hotkey("ctrl+shift+f9") == (frozenset({"ctrl", "shift"}), "f9")


def test_broken_toml_reported(tmp_path):
    bad = tmp_path / "c.toml"
    bad.write_text("[agent\nmax_steps = 3", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="not valid TOML"):
        config.load(bad)
