"""Where Parachute keeps its files. Nothing secret is ever stored here.

Windows:
  config  %APPDATA%\\Parachute\\config.toml
  logs    %LOCALAPPDATA%\\Parachute\\Logs\\parachute.log
"""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir, user_log_dir

from parachute import APP_NAME

# Lets tests (and power users) relocate everything without touching real folders.
HOME_OVERRIDE_ENV = "PARACHUTE_HOME"


def config_dir() -> Path:
    override = os.environ.get(HOME_OVERRIDE_ENV)
    if override:
        return Path(override) / "config"
    return Path(user_config_dir(APP_NAME, appauthor=False, roaming=True))


def log_dir() -> Path:
    override = os.environ.get(HOME_OVERRIDE_ENV)
    if override:
        return Path(override) / "logs"
    return Path(user_log_dir(APP_NAME, appauthor=False))


def data_dir() -> Path:
    override = os.environ.get(HOME_OVERRIDE_ENV)
    if override:
        return Path(override) / "data"
    return Path(user_data_dir(APP_NAME, appauthor=False, roaming=False))


def codex_home() -> Path:
    """Parachute's own Codex folder, separate from any Codex you use yourself."""
    return data_dir() / "codex"


def config_file() -> Path:
    return config_dir() / "config.toml"


def log_file() -> Path:
    return log_dir() / "parachute.log"
