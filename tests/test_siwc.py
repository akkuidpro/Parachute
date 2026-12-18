import threading
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from parachute import logging_setup, paths
from parachute.auth import siwc, store
from tests.fake_openai import FakeListener, FakeOpenAI, ok_reply


@pytest.fixture
def fake():
    return FakeOpenAI()


def make_auth(fake, listener=None):
    return siwc.ChatGPTAuth(
        http_factory=fake.client_factory(),
        open_browser=listener.browser if listener else (lambda u: True),
        clock=lambda: fake.now,
        sleep=lambda s: None,
    )


def sign_in(fake, reply=None, **kw):
    listener = FakeListener(fake, reply or ok_reply())
    auth = make_auth(fake, listener)
    st = auth.sign_in(listener_factory=listener.factory, **kw)
    return auth, listener, st


def test_first_sign_in_registers_dynamically(fake):
    auth, listener, st = sign_in(fake)
    q = listener.query
    assert listener.url.startswith("https://auth.openai.com/api/accounts/authorize?")
    assert q["client_id"] == "dynamic_agent_client"
    assert q["agent_name_hint"] == "Parachute"
    assert q["ext_agent_host_id"] == store.host_id() and q["ext_agent_host_id"].startswith("urn:uuid:")
    assert q["response_type"] == "code"
    assert q["redirect_uri"] == "http://127.0.0.1:1455/auth/callback"
    assert q["scope"] == "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
    assert q["resource"] == "https://api.openai.com/v1"
    assert q["code_challenge_method"] == "S256"
    assert "id_token_hint" not in q and "login_hint" not in q

    exchange = fake.token_calls[0]
    assert exchange["client_id"] == "oaiapp_test123"  # the issued id, not dynamic
    assert exchange["redirect_uri"] == q["redirect_uri"]
    assert exchange["resource"] == "https://api.openai.com/v1"

    assert st.signed_in and st.plan_usage_enabled and st.email == "user@example.com"
    assert store.load_profile().client_id == "oaiapp_test123"
    assert store.load_tokens().refresh_token == "refresh-1"


def test_fresh_state_nonce_and_pkce_each_attempt(fake):
    _, first, _ = sign_in(fake)
    _, second, _ = sign_in(fake)
    for key in ("state", "nonce", "code_challenge"):
        assert first.query[key] != second.query[key]


def test_returning_sign_in_reuses_issued_client(fake):
    sign_in(fake)
    _, listener, _ = sign_in(fake, reply=ok_reply(client_id=None))
    q = listener.query
    assert q["client_id"] == "oaiapp_test123"
    assert "agent_name_hint" not in q
    assert q["login_hint"] == "user@example.com"
    assert q["id_token_hint"]
    assert q["ext_agent_host_id"] == store.host_id()


def test_state_mismatch_rejected(fake):
    with pytest.raises(siwc.AuthError, match="did not match"):
        sign_in(fake, reply=lambda q: {"code": "the-code", "state": "evil", "client_id": "oaiapp_x"})
    assert store.load_tokens() is None


def test_access_denied_is_cancel(fake):
    with pytest.raises(siwc.SignInCancelled):
        sign_in(fake, reply=lambda q: {"error": "access_denied", "state": q["state"]})
    assert not fake.token_calls


def test_new_registration_without_client_id_says_unavailable(fake):
    with pytest.raises(siwc.AuthError, match="may not be available"):
        sign_in(fake, reply=ok_reply(client_id=None))


def test_returning_with_other_client_id_rejected(fake):
    sign_in(fake)
    with pytest.raises(siwc.AuthError, match="different app registration"):
        sign_in(fake, reply=ok_reply(client_id="oaiapp_other"))


def test_wrong_nonce_rejected(fake):
    fake.id_overrides = {"nonce": "not-the-nonce"}
    with pytest.raises(siwc.AuthError, match="nonce"):
        sign_in(fake)
    assert store.load_tokens() is None


def test_wrong_issuer_rejected(fake):
    fake.id_overrides = {"iss": "https://evil.example"}
    with pytest.raises(siwc.AuthError, match="failed verification"):
        sign_in(fake)


def test_different_account_on_returning_sign_in_keeps_old_tokens(fake):
    sign_in(fake)
    before = store.load_tokens()
    fake.sub = "someone-else"
    with pytest.raises(siwc.AuthError, match="--new-account"):
        sign_in(fake)
    assert store.load_tokens() == before


def test_new_account_switch(fake):
    sign_in(fake)
    fake.sub, fake.email = "user-2", "second@example.com"
    _, listener, st = sign_in(fake, reply=ok_reply("oaiapp_second"), new_account=True)
    assert listener.query["client_id"] == "dynamic_agent_client"
    assert st.email == "second@example.com"
    assert store.load_profile().client_id == "oaiapp_second"


def test_without_plan_scope_no_inference(fake):
    fake.grant_scope = "openid profile email offline_access"
    auth, _, st = sign_in(fake)
    assert st.signed_in and not st.plan_usage_enabled
    with pytest.raises(siwc.AuthError, match="plan usage was not allowed"):
        auth.access_token()


def test_refresh_near_expiry_rotates_tokens(fake):
    auth, _, _ = sign_in(fake)
    assert auth.access_token() == "access-1"
    fake.now += 3600 - 60  # inside the refresh margin
    assert auth.access_token() == "access-2"
    call = fake.token_calls[-1]
    assert call == {
        "grant_type": "refresh_token",
        "client_id": "oaiapp_test123",
        "refresh_token": "refresh-1",
        "resource": "https://api.openai.com/v1",
    }  # no scope parameter
    t = store.load_tokens()
    assert t.refresh_token == "refresh-2" and t.access_token == "access-2" and t.id_token


def test_earliest_refresh_at_respected(fake):
    auth, _, _ = sign_in(fake)
    t = store.load_tokens()
    t.earliest_refresh_at = fake.now + 3500
    store.save_tokens(t)
    fake.now += 3600 - 200  # in margin, but before earliest_refresh_at
    assert auth.access_token() == "access-1"


@pytest.mark.parametrize("code", sorted(siwc.TERMINAL_REFRESH_ERRORS))
def test_terminal_refresh_error_clears_tokens(fake, code):
    auth, _, _ = sign_in(fake)
    fake.refresh_error = (400, code)
    fake.now += 4000
    with pytest.raises(siwc.SignInRequired, match="signin"):
        auth.access_token()
    assert store.load_tokens() is None
    assert store.load_profile() is not None


def test_temporary_refresh_error_keeps_tokens(fake):
    auth, _, _ = sign_in(fake)
    fake.refresh_error = (503, "server_error")
    fake.now += 4000
    with pytest.raises(siwc.TemporaryAuthError):
        auth.access_token()
    assert store.load_tokens() is not None


def test_concurrent_refresh_happens_once(fake):
    auth, _, _ = sign_in(fake)
    fake.now += 4000
    results = []
    threads = [threading.Thread(target=lambda: results.append(auth.access_token())) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert set(results) == {"access-2"}
    assert sum(1 for c in fake.token_calls if c["grant_type"] == "refresh_token") == 1


def test_sign_out_revokes_then_deletes(fake):
    auth, _, _ = sign_in(fake)
    host = store.host_id()
    assert auth.sign_out() == (True, True)
    assert fake.revoke_calls == [
        {"token": "refresh-1", "token_type_hint": "refresh_token", "client_id": "oaiapp_test123"}
    ]
    assert store.load_tokens() is None
    assert store.load_profile().client_id == "oaiapp_test123"
    assert store.host_id() == host
    assert auth.sign_out() == (False, False)


def test_sign_out_when_revoke_fails_still_deletes(fake):
    auth, _, _ = sign_in(fake)
    fake.revoke_status = 503
    assert auth.sign_out() == (True, False)
    assert len(fake.revoke_calls) == 3
    assert store.load_tokens() is None


def test_tokens_never_reach_the_log(fake):
    logging_setup.setup("DEBUG", paths.log_file(), console=False)
    auth, _, _ = sign_in(fake)
    fake.now += 4000
    auth.access_token()
    auth.sign_out()
    text = paths.log_file().read_text(encoding="utf-8")
    assert "Signed in" in text
    for secret in ("refresh-1", "refresh-2", "access-1", "access-2", "the-code", "eyJ"):
        assert secret not in text


def test_real_loopback_listener():
    listener = siwc.CallbackListener(port=0)
    try:
        assert listener.redirect_uri.startswith("http://127.0.0.1:")
        assert urlparse(listener.redirect_uri).path == "/auth/callback"
        base = listener.redirect_uri.rsplit("/auth/callback", 1)[0]
        assert httpx.get(base + "/other").status_code == 404
        r = httpx.get(listener.redirect_uri + "?code=abc&state=xyz")
        assert r.status_code == 200 and "Signed in" in r.text
        assert listener.wait(1) == {"code": "abc", "state": "xyz"}
    finally:
        listener.close()


def test_listener_falls_back_when_port_busy():
    first = siwc.CallbackListener(port=0)
    try:
        second = siwc.CallbackListener(port=first.port)
        try:
            assert second.port != first.port
        finally:
            second.close()
    finally:
        first.close()


def test_pkce_challenge_is_s256_of_verifier():
    import base64
    import hashlib

    verifier, challenge = siwc.make_pkce()
    assert 43 <= len(verifier) <= 128
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def test_authorize_url_is_url_encoded():
    p = siwc.PendingSignIn("dynamic_agent_client", True, "http://127.0.0.1:1455/auth/callback", "s", "n", "v")
    url = siwc.build_authorize_url(p, "c", "urn:uuid:1")
    assert "redirect_uri=http%3A%2F%2F127.0.0.1%3A1455%2Fauth%2Fcallback" in url
    assert parse_qs(urlparse(url).query)["scope"][0].split()[-1] == "chatgpt.tokens.use.direct"


def test_invalid_grant_keeps_registration_for_next_attempt(fake):
    def bad_code(q):
        return {"code": "wrong-code", "state": q["state"], "client_id": "oaiapp_test123"}

    with pytest.raises(siwc.AuthError) as e:
        sign_in(fake, reply=bad_code)
    assert "invalid_grant" in str(e.value)
    assert store.load_tokens() is None
    assert store.load_profile().client_id == "oaiapp_test123"

    _, listener, st = sign_in(fake, reply=ok_reply(client_id=None))
    assert listener.query["client_id"] == "oaiapp_test123"  # reused, not dynamic again
    assert "agent_name_hint" not in listener.query
    assert st.signed_in and store.load_profile().sub == "user-sub-1"


def test_listener_counts_duplicate_replies():
    listener = siwc.CallbackListener(port=0)
    try:
        httpx.get(listener.redirect_uri + "?code=one&state=s")
        httpx.get(listener.redirect_uri + "?code=two&state=s")
        assert listener.wait(1) == {"code": "one", "state": "s"}  # first reply wins
        assert listener.hits == 2
    finally:
        listener.close()


def test_debug_output_shows_shapes_not_secrets(fake):
    logging_setup.setup("DEBUG", paths.log_file(), console=False)
    sign_in(fake)
    text = paths.log_file().read_text(encoding="utf-8")
    assert "challenge sent matches verifier: True" in text
    assert "redirect_uri identical to authorize request: True" in text
    assert "auth code shape: len=8" in text
    assert "the-code" not in text
    assert "body field names=['client_id', 'code', 'code_verifier', 'grant_type', 'redirect_uri', 'resource']" in text
