import logging

import pytest

from parachute import logging_setup, paths
from parachute.logging_setup import REDACTED, redact

JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlLXBhcnQ"


@pytest.mark.parametrize(
    "text, secret",
    [
        (f"Authorization: Bearer {JWT}", JWT),
        ("Authorization: Bearer opaque_token_abc123xyz", "opaque_token_abc123xyz"),
        ("key is sk-proj-AbCdEf1234567890", "sk-proj-AbCdEf1234567890"),
        ('{"refresh_token": "rt_secret_value", "x": 1}', "rt_secret_value"),
        ("GET /auth/callback?code=ac_123456&state=s1", "ac_123456"),
        ("code_verifier=abcdefghijk", "abcdefghijk"),
        ("password=hunter2", "hunter2"),
        ("card 4111 1111 1111 1111 entered", "4111 1111 1111 1111"),
        (f"id token {JWT}", JWT),
    ],
)
def test_redact(text, secret):
    out = redact(text)
    assert secret not in out
    assert REDACTED in out


def test_plain_text_untouched():
    msg = "Transcribed: open notepad and type hello"
    assert redact(msg) == msg


def test_file_log_is_redacted_including_args_and_tracebacks():
    log = logging_setup.setup("DEBUG", paths.log_file(), console=False)
    log.info("token response %s", {"access_token": JWT})
    try:
        raise RuntimeError(f"failed with Bearer {JWT}")
    except RuntimeError:
        log.exception("refresh failed")
    logging.getLogger("httpx").debug("HTTP Request: POST https://x?code=leak123")
    for h in logging.getLogger().handlers:
        h.flush()
    text = paths.log_file().read_text(encoding="utf-8")
    assert JWT not in text
    assert "leak123" not in text  # httpx DEBUG is silenced
    assert "refresh failed" in text and REDACTED in text
