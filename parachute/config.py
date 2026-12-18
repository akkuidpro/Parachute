"""Load, validate and save config.toml.

The file on disk is checked strictly: unknown keys, wrong types and bad values
are reported with the section and key name so they are easy to fix.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import re
import os
import tempfile
import tomllib
from dataclasses import dataclass, field, fields
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import tomli_w

from parachute import paths


class ConfigError(ValueError):
    """Raised with a plain message the user can act on."""


@dataclass
class ProviderConfig:
    kind: str = "auto"
    base_url: str = ""
    model: str = ""
    codex_path: str = ""


@dataclass
class ListeningConfig:
    mode: str = "wake"
    wake_phrase: str = "hey sky"
    wake_alternates: str = "hi sky, hey guy, a sky, this guy, hey skype"
    pause_phrase: str = "pause listening"
    pause_hotkey: str = "ctrl+alt+p"
    start_paused: bool = True
    confirm_delay_seconds: float = 4.0
    vad_aggressiveness: int = 2
    whisper_model: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "int8"
    whisper_beam_size: int = 5
    language: str = ""
    languages: str = "en, de"
    sense_check: bool = True
    microphone: str = ""
    wake_model: str = "tiny"  # tiny speech model only for spotting the wake phrase fast ("" = off)


@dataclass
class ScreenConfig:
    monitor: int = 1
    max_width: int = 1280
    jpeg_quality: int = 80


@dataclass
class AgentConfig:
    max_steps: int = 25
    dry_run: bool = False
    max_retries: int = 5
    minimize_console: bool = True


@dataclass
class SafetyConfig:
    kill_switch_window_seconds: float = 0.6
    confirm_risky_actions: bool = True
    confirm_level: str = "important"


@dataclass
class PrivacyConfig:
    consent_given: bool = False
    save_screenshots: bool = False
    share_app_names: bool = True
    # Off by default. On: questions may be looked up on the web through OpenAI's own search
    # (Codex "cached" web search, an index kept by OpenAI). Nothing else goes anywhere new.
    web_search: bool = False


@dataclass
class LoggingConfig:
    level: str = "INFO"


@dataclass
class DebugConfig:
    # Off by default. Only on this PC, never sent anywhere: when a task fails, the last
    # 3 screenshots of that task are saved with the click points drawn on them.
    save_failed_task_screenshots: bool = False


@dataclass
class VoiceConfig:
    # Spoken replies with the Windows voices on this PC (nothing downloaded, nothing sent).
    enabled: bool = False
    speed: str = "normal"   # slow | normal | fast
    volume: int = 90        # 0-100
    name: str = ""          # a Windows voice name; "" = pick one in the language you spoke


@dataclass
class UIConfig:
    show_indicator_dot: bool = True
    indicator_position: str = "top-right"


@dataclass
class Config:
    provider: ProviderConfig = field(default_factory=ProviderConfig)
    listening: ListeningConfig = field(default_factory=ListeningConfig)
    screen: ScreenConfig = field(default_factory=ScreenConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    debug: DebugConfig = field(default_factory=DebugConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return dataclasses.asdict(self)


PROVIDER_KINDS = {"auto", "codex", "chatgpt", "api_key", "local"}
LISTEN_MODES = {"wake", "open"}
LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
POSITIONS = {"top-left", "top-right", "bottom-left", "bottom-right"}
HOTKEY_MODIFIERS = {"ctrl", "alt", "shift", "win"}


def default_config_text() -> str:
    return resources.files("parachute").joinpath("default_config.toml").read_text(encoding="utf-8")


def _coerce(section: str, key: str, value: Any, expected: type) -> Any:
    where = f"[{section}] {key}"
    if expected is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{where} must be true or false, got {value!r}.")
        return value
    if expected is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{where} must be a whole number, got {value!r}.")
        return value
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{where} must be a number, got {value!r}.")
        return float(value)
    if expected is str:
        if not isinstance(value, str):
            raise ConfigError(f"{where} must be text in quotes, got {value!r}.")
        return value
    raise ConfigError(f"{where} has an unsupported type.")  # pragma: no cover


def from_dict(data: dict[str, Any]) -> Config:
    cfg = Config()
    section_fields = {f.name: f for f in fields(Config)}
    for section, values in data.items():
        if section not in section_fields:
            raise ConfigError(
                f"Unknown section [{section}]. Allowed: {', '.join(sorted(section_fields))}."
            )
        if not isinstance(values, dict):
            raise ConfigError(f"[{section}] must be a table of settings.")
        target = getattr(cfg, section)
        types = {f.name: f.type for f in fields(target)}
        for key, value in values.items():
            if key not in types:
                raise ConfigError(
                    f"Unknown setting [{section}] {key}. Allowed: {', '.join(sorted(types))}."
                )
            expected = {"bool": bool, "int": int, "float": float, "str": str}[types[key]]
            setattr(target, key, _coerce(section, key, value, expected))
    validate(cfg)
    return cfg


def _is_local_host(host: str) -> bool:
    if host in {"localhost"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def validate(cfg: Config) -> None:
    p = cfg.provider
    if p.kind not in PROVIDER_KINDS:
        raise ConfigError(f"[provider] kind must be one of {sorted(PROVIDER_KINDS)}, got {p.kind!r}.")
    if p.base_url:
        u = urlparse(p.base_url)
        if u.scheme not in {"http", "https"} or not u.hostname:
            raise ConfigError(f"[provider] base_url must look like http://127.0.0.1:11434/v1, got {p.base_url!r}.")
        if not _is_local_host(u.hostname):
            raise ConfigError(
                "[provider] base_url must point to this PC or your private network "
                f"(localhost, 127.x, 10.x, 192.168.x, 172.16-31.x), got host {u.hostname!r}."
            )
    if p.kind == "local" and not p.base_url:
        raise ConfigError('[provider] kind = "local" needs base_url to be set.')
    if p.kind in {"api_key", "local"} and not p.model:
        raise ConfigError(f'[provider] kind = "{p.kind}" needs model to be set.')

    li = cfg.listening
    if li.mode not in LISTEN_MODES:
        raise ConfigError(f'[listening] mode must be "wake" or "open", got {li.mode!r}.')
    if li.mode == "wake" and not li.wake_phrase.strip():
        raise ConfigError("[listening] wake_phrase cannot be empty in wake mode.")
    if not li.pause_phrase.strip():
        raise ConfigError("[listening] pause_phrase cannot be empty.")
    parse_hotkey(li.pause_hotkey)
    if not 0 <= li.vad_aggressiveness <= 3:
        raise ConfigError(f"[listening] vad_aggressiveness must be 0 to 3, got {li.vad_aggressiveness}.")
    if not 0 <= li.confirm_delay_seconds <= 30:
        raise ConfigError("[listening] confirm_delay_seconds must be between 0 and 30.")

    if cfg.screen.monitor < 0:
        raise ConfigError("[screen] monitor must be 0 (all monitors) or 1, 2, ... for one monitor.")
    if not 640 <= cfg.screen.max_width <= 3840:
        raise ConfigError("[screen] max_width must be between 640 and 3840.")
    if not 30 <= cfg.screen.jpeg_quality <= 95:
        raise ConfigError("[screen] jpeg_quality must be between 30 and 95.")
    if not 1 <= cfg.agent.max_steps <= 25:
        raise ConfigError(f"[agent] max_steps must be 1 to 25, got {cfg.agent.max_steps}.")
    if not 0 <= cfg.agent.max_retries <= 10:
        raise ConfigError(f"[agent] max_retries must be 0 to 10, got {cfg.agent.max_retries}.")
    if not 0.2 <= cfg.safety.kill_switch_window_seconds <= 2.0:
        raise ConfigError("[safety] kill_switch_window_seconds must be between 0.2 and 2.0.")
    if cfg.safety.confirm_level not in {"big", "important", "strict", "off"}:
        raise ConfigError('[safety] confirm_level must be "big", "important", "strict" or "off".')
    if cfg.logging.level.upper() not in LOG_LEVELS:
        raise ConfigError(f"[logging] level must be one of {sorted(LOG_LEVELS)}, got {cfg.logging.level!r}.")
    cfg.logging.level = cfg.logging.level.upper()
    if cfg.ui.indicator_position not in POSITIONS:
        raise ConfigError(f"[ui] indicator_position must be one of {sorted(POSITIONS)}.")


def parse_hotkey(text: str) -> tuple[frozenset[str], str]:
    """'ctrl+alt+p' -> ({'ctrl','alt'}, 'p'). Needs at least one modifier."""
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    if len(parts) < 2:
        raise ConfigError(f"[listening] pause_hotkey needs a modifier and a key, like ctrl+alt+p, got {text!r}.")
    *mods, key = parts
    bad = [m for m in mods if m not in HOTKEY_MODIFIERS]
    if bad or key in HOTKEY_MODIFIERS or len(key) != 1 and not (key.startswith("f") and key[1:].isdigit()):
        raise ConfigError(f"[listening] pause_hotkey {text!r} is not valid. Use e.g. ctrl+alt+p or ctrl+shift+f9.")
    return frozenset(mods), key


def load(path: Path | None = None, *, create: bool = True) -> tuple[Config, Path, bool]:
    """Return (config, path, created). Writes the commented default file on first run."""
    path = path or paths.config_file()
    if not path.exists():
        if not create:
            return Config(), path, False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(default_config_text(), encoding="utf-8")
        created = True
    else:
        created = False
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None
    return from_dict(data), path, created


def save(cfg: Config, path: Path | None = None) -> Path:
    """Write the config atomically (used by the tray to switch modes).

    Note: this rewrites the file without the explanatory comments.
    """
    validate(cfg)
    path = path or paths.config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".toml")
    try:
        with os.fdopen(fd, "wb") as f:
            tomli_w.dump(cfg.to_dict(), f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def set_value(section: str, key: str, value: Any, path: Path | None = None) -> Path:
    """Change one setting in place and keep the file's comments (used by the tray)."""
    path = path or paths.config_file()
    if not path.exists():
        load(path)
    text = path.read_text(encoding="utf-8")
    new_line = tomli_w.dumps({key: value}).strip()
    lines = text.splitlines(keepends=True)
    current, changed = None, False
    for i, line in enumerate(lines):
        stripped = line.strip()
        header = re.match(r"^\[([^\]]+)\]\s*(#.*)?$", stripped)
        if header:
            current = header.group(1).strip()
            continue
        if current == section and re.match(rf"^{re.escape(key)}\s*=", stripped):
            ending = "\r\n" if line.endswith("\r\n") else "\n"
            lines[i] = new_line + ending
            changed = True
            break
    if not changed:  # add the line (and the section if needed) without losing comments
        ending = "\r\n" if text.endswith("\r\n") else "\n"
        idx = next((i for i, line in enumerate(lines)
                    if re.match(rf"^\[{re.escape(section)}\]\s*(#.*)?$", line.strip())), None)
        if idx is None:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += ending
            lines += [ending, f"[{section}]{ending}", new_line + ending]
        else:
            lines.insert(idx + 1, new_line + ending)
    new_text = "".join(lines)
    from_dict(tomllib.loads(new_text))  # refuse to write an invalid file
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
