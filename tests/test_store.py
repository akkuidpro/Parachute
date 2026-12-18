import json

import pytest

from parachute.auth import store
from parachute.auth.store import Profile, TokenSet


def big_tokens(n=3000):
    return TokenSet(
        access_token="a" * n, refresh_token="r" * 200, id_token="i" * n, expires_at=1.0, scope=["openid"]
    )


def test_host_id_is_stable_urn_uuid():
    first = store.host_id()
    assert first.startswith("urn:uuid:") and len(first) == len("urn:uuid:") + 36
    assert store.host_id() == first


def test_large_tokens_are_chunked_and_round_trip(vault):
    tokens = big_tokens()
    store.save_tokens(tokens)
    assert store.load_tokens() == tokens
    assert all(len(v) <= vault.MAX_CHARS for v in vault.data.values())
    assert len([k for _, k in vault.data if k.startswith("tokens.")]) > 3


def test_new_generation_replaces_old_chunks(vault):
    store.save_tokens(big_tokens())
    store.save_tokens(big_tokens(100))
    ptr = json.loads(vault.data[(store.SERVICE, "tokens")])
    assert ptr["gen"] == 2
    assert not [k for _, k in vault.data if k.startswith("tokens.1.")]
    assert store.load_tokens().access_token == "a" * 100


def test_delete_tokens_keeps_profile_and_host(vault):
    host = store.host_id()
    store.save_profile(Profile(client_id="oaiapp_1", sub="u1", email="a@b.c"))
    store.save_tokens(big_tokens())
    store.delete_tokens()
    assert store.load_tokens() is None
    assert store.load_profile().client_id == "oaiapp_1"
    assert store.host_id() == host
    assert set(k for _, k in vault.data) == {"host_id", "profile"}


def test_refuses_dynamic_client_as_issued_id():
    with pytest.raises(store.StoreError):
        store.save_profile(Profile(client_id="dynamic_agent_client", sub="x"))


def test_no_files_written(isolated_home):
    store.save_tokens(big_tokens())
    assert not isolated_home.exists() or not any(isolated_home.rglob("*"))
