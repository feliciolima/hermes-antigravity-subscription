"""The client binds one account at creation and never serves another (fail closed)."""

from __future__ import annotations

import logging
import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import client as client_mod  # noqa: E402
import models  # noqa: E402
import process  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402
from client import AntigravityClient  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)


@pytest.fixture
def made():
    clients: list[AntigravityClient] = []
    yield clients
    for c in clients:
        c.close()


def _signed_in(*labels):
    out = {}
    for label in labels:
        accounts.register_account(label)
        out[label] = plant_token(accounts.account_config_dir(label), label)
    return out


def _switch(label):
    from hermes_cli import auth_commands as ac

    ac.auth_priority_command(types.SimpleNamespace(provider=PROVIDER, target=label, priority=0))


def _linked_token(client):
    link = next((client._isolated_gemini_dir).iterdir())
    return link.resolve()


def test_client_binds_the_selected_account_and_links_only_its_token(acct_env, made):
    tokens = _signed_in("alpha", "beta")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    c = AntigravityClient()
    made.append(c)
    assert c._account.label == "alpha"
    assert _linked_token(c) == tokens["alpha"].resolve()


def test_a_later_switch_never_rebinds_a_live_client(acct_env, made, monkeypatch):
    tokens = _signed_in("alpha", "beta")
    a = AntigravityClient()
    made.append(a)
    _switch("beta")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "beta")
    # Two spawns (the second changes the model, so it respawns and re-syncs the token).
    a._get_or_spawn_worker("m1", None)
    a._get_or_spawn_worker("m2", None)
    assert a._account.label == "alpha"
    assert _linked_token(a) == tokens["alpha"].resolve()
    b = AntigravityClient()
    made.append(b)
    assert b._account.label == "beta"
    assert _linked_token(b) == tokens["beta"].resolve()


def test_workers_are_per_client_and_never_cross_accounts(acct_env, made, monkeypatch):
    tokens = _signed_in("alpha", "beta")
    a = AntigravityClient()
    made.append(a)
    _switch("beta")
    b = AntigravityClient()
    made.append(b)
    pa = a._get_or_spawn_worker("m", None)
    pb = b._get_or_spawn_worker("m", None)
    assert pa.pid != pb.pid and a._worker_proc is not b._worker_proc
    pa.wait(timeout=10)  # the fake agy logs how it was started, then exits
    pb.wait(timeout=10)
    calls = acct_env.agy_calls()
    homes = {c["HOME"] for c in calls if c["argv"][:2] == ["--input-format", "stream-json"]}
    assert len(homes) == 2
    assert _linked_token(a) == tokens["alpha"].resolve()
    assert _linked_token(b) == tokens["beta"].resolve()


def test_worker_spawn_uses_the_account_environment(acct_env, made):
    _signed_in("alpha")
    monkey_dbus = "unix:path=/run/user/1/bus"
    import os

    os.environ["DBUS_SESSION_BUS_ADDRESS"] = monkey_dbus
    try:
        c = AntigravityClient()
        made.append(c)
        c._get_or_spawn_worker("m", None).wait(timeout=10)
    finally:
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
    (call,) = [x for x in acct_env.agy_calls() if x["argv"][:2] == ["--input-format", "stream-json"]]
    assert call["HOME"] == str(c._isolated_home)
    assert call["SSH_CONNECTION"] and call["DBUS"] is None
    assert call["AUTO_UPDATE_OFF"] == "true"


def test_the_one_shot_spawn_uses_the_account_environment(acct_env, made):
    _signed_in("alpha")
    c = AntigravityClient()
    made.append(c)
    env = c._child_env()
    assert env["SSH_CONNECTION"] and "DBUS_SESSION_BUS_ADDRESS" not in env and env["HOME"] == str(c._isolated_home)


def test_tokenless_selected_account_is_never_served_by_a_host_login(acct_env, made, monkeypatch):
    """Selected account has no token; a token sits in the fake ~/.gemini; a keyring login is 'available'."""
    accounts.register_account("alpha")  # registered, never signed in
    host_cfg = acct_env.home / ".gemini" / "antigravity-cli"
    plant_token(host_cfg, "host")
    plant_token(acct_env.tmp / "fake-root" / ".gemini" / "antigravity-cli", "root")  # stands for /root
    keyring_calls: list[str] = []
    for name in ("_linux_keyring_present", "_macos_keychain_present", "_windows_credential_present"):
        monkeypatch.setattr(process, name, lambda n=name: keyring_calls.append(n) or True)
    probed: list[Path] = []
    real = process._is_existing_file
    monkeypatch.setattr(process, "_is_existing_file", lambda p: probed.append(Path(p)) or real(p))

    c = AntigravityClient()
    made.append(c)
    with pytest.raises(accounts.AccountNotSignedIn):
        c.chat.completions.create(model="gemini-3.8-flash", messages=[{"role": "user", "content": "hi"}])

    assert acct_env.agy_calls() == [], "agy must not be spawned"
    assert keyring_calls == [], "no keyring probe in account mode"
    tokens = [p for p in probed if p.name in process._TOKEN_FILENAMES]
    assert tokens, "the account's own token location must have been checked"
    outside = [p for p in tokens if p.parent != accounts.account_config_dir("alpha")]
    assert outside == [], f"only the account's own directory may be probed: {outside}"
    assert list(c._isolated_gemini_dir.iterdir()) == []  # nothing was linked into the client's HOME


def test_a_token_removed_after_creation_fails_the_next_request(acct_env, made):
    tokens = _signed_in("alpha")
    c = AntigravityClient()
    made.append(c)
    tokens["alpha"].unlink()
    with pytest.raises(accounts.AccountNotSignedIn):
        c.chat.completions.create(model="gemini-3.8-flash", messages=[{"role": "user", "content": "hi"}])
    assert [x for x in acct_env.agy_calls() if x["argv"][:2] == ["--input-format", "stream-json"]] == []


def test_unknown_account_fails_the_request_with_a_typed_error(acct_env, monkeypatch, made):
    _signed_in("alpha")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "ghost")
    c = AntigravityClient()  # creation does not resolve an account any more
    made.append(c)
    with pytest.raises(accounts.UnknownAccount):
        c.chat.completions.create(model="alpha-flash", messages=[{"role": "user", "content": "hi"}])
    assert acct_env.agy_calls() == []


def test_creation_logs_the_label_but_not_paths(acct_env, made, caplog):
    _signed_in("alpha")
    with caplog.at_level(logging.INFO, logger=client_mod.logger.name):
        c = AntigravityClient()
        made.append(c)
    lines = [r.getMessage() for r in caplog.records if "alpha" in r.getMessage()]
    assert lines, "one info line naming the account label"
    assert all(str(acct_env.home) not in line and "agy-accounts" not in line for line in lines)


def test_model_resolution_uses_the_clients_account_catalog(acct_env, made):
    _signed_in("alpha", "beta")
    a = AntigravityClient()
    made.append(a)
    _switch("beta")
    b = AntigravityClient()
    made.append(b)
    assert a._resolve_model_and_effort("flash")[0].startswith("alpha-flash")
    assert b._resolve_model_and_effort("flash")[0].startswith("beta-flash")


def test_without_accounts_the_client_is_upstream(acct_env, made):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    c = AntigravityClient()
    made.append(c)
    assert c._account is None
    assert _linked_token(c) == (acct_env.home / ".gemini" / "antigravity-cli" / "jetski-standalone-oauth-token").resolve()
