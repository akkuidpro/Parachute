import json
import logging
import sys
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError


class MemoryKeyring(KeyringBackend):
    """Stands in for Windows Credential Manager, including its size limit."""

    priority = 1
    MAX_CHARS = 1280  # 2560-byte blob, UTF-16

    def __init__(self):
        super().__init__()
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        if len(password) > self.MAX_CHARS:
            raise ValueError("credential too large for Windows Credential Manager")
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.data:
            raise PasswordDeleteError(username)
        del self.data[(service, username)]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep every test away from the real %APPDATA%, logs and Credential Manager."""
    monkeypatch.setenv("PARACHUTE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    # Never start a real Codex CLI from tests: use the fake app-server.
    fake = Path(__file__).with_name("fake_codex.py")
    monkeypatch.setenv("PARACHUTE_CODEX_CMD", json.dumps([sys.executable, str(fake)]))
    monkeypatch.setenv("FAKE_CODEX_STATE", str(tmp_path / "fake_codex_state.json"))
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield tmp_path / "home"
    keyring.set_keyring(previous)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()


@pytest.fixture
def vault():
    return keyring.get_keyring()


@pytest.fixture
def consented(isolated_home):
    """The first-run consent was given (stage 6)."""
    from parachute import config

    config.load()
    config.set_value("privacy", "consent_given", True)
