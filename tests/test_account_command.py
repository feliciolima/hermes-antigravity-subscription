"""`/antigravity list` and `/antigravity use <label>`: the in-app account switch (logic in the main plugin)."""

from __future__ import annotations

import copy
import sys
import threading
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import account_command  # noqa: E402
import accounts  # noqa: E402
import client as client_mod  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402
from client import AntigravityClient  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)


@pytest.fixture
def made():
    clients = []
    yield clients
    for c in clients:
        c.close()


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _rows():
    from hermes_cli.auth import read_credential_pool

    return copy.deepcopy(read_credential_pool(PROVIDER))


def _auth_json():
    from hermes_cli.auth import _auth_file_path

    return Path(_auth_file_path()).read_bytes()


def _native(command, **kw):
    from hermes_cli import auth_commands as ac

    getattr(ac, command)(types.SimpleNamespace(provider=PROVIDER, **kw))


def _marker():
    import json

    path = accounts.selection_marker_path()
    return json.loads(path.read_text()) if path.exists() else None


# --- list ----------------------------------------------------------------------------------


def test_list_shows_every_account_with_the_marker_exactly_as_it_is_served(acct_env):
    _signed_in("a", "b", "c")
    accounts.register_account("unsigned")
    text = account_command.handle("list")
    rows = {ln.split()[0]: ln for ln in text.splitlines() if ln.split() and ln.split()[0] in ("a", "b", "c", "unsigned")}
    assert "default" in rows["a"] and "default" not in rows["b"] and "default" not in rows["c"]
    assert "signed in" in rows["a"] and "50%" in rows["a"]  # quota summary from the fake agy
    assert "not signed in" in rows["unsigned"]
    assert "/antigravity use <label>" in text
    assert "fake-token-body" not in text and str(acct_env.home) not in text


def test_list_marks_what_the_session_override_would_serve(acct_env, monkeypatch):
    _signed_in("a", "b")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    rows = {ln.split()[0]: ln for ln in account_command.handle("list").splitlines() if ln.split() and ln.split()[0] in ("a", "b")}
    assert "default" in rows["b"] and "default" not in rows["a"]


def test_list_says_when_a_selection_is_required_and_marks_nobody(acct_env):
    _signed_in("a", "b")
    _native("auth_remove_command", target="a")
    text = account_command.handle("list")
    assert "selection" in text.lower() and "/antigravity use" in text
    assert not any("default" in ln for ln in text.splitlines() if ln.split() and ln.split()[0] == "b")


def test_list_with_no_accounts_points_at_hermes_auth_add(acct_env):
    text = account_command.handle("list")
    assert f"hermes auth add {PROVIDER} --label" in text


def test_a_bare_command_lists(acct_env):
    _signed_in("a")
    assert account_command.handle("") == account_command.handle("list")


# --- use -----------------------------------------------------------------------------------


def test_use_moves_the_account_to_priority_zero_exactly_like_hermes_auth_priority(acct_env):
    _signed_in("a", "b", "c")
    start = _rows()
    _native("auth_priority_command", target="c", priority=0)
    expected = _rows()
    from hermes_cli.auth import write_credential_pool

    write_credential_pool(PROVIDER, start)  # back to where we started
    assert _rows() == start
    account_command.handle("use c")
    assert _rows() == expected
    assert [r["label"] for r in _rows()] == ["c", "a", "b"]


def test_use_confirms_the_choice_like_hermes_auth_refresh(acct_env):
    _signed_in("a", "b")
    account_command.handle("use b")
    assert accounts.resolve_selected().label == "b"
    assert _marker() == {"selected": "b", "known": ["a", "b"]}  # labels only


def test_use_clears_a_pending_removal_because_naming_a_label_is_a_choice(acct_env):
    _signed_in("a", "b", "c")
    _native("auth_remove_command", target="c")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()
    text = account_command.handle("use b")
    assert "Error" not in text
    assert accounts.resolve_selected().label == "b"
    assert _marker() == {"selected": "b", "known": ["a", "b"]}


def test_use_of_the_account_already_active_is_a_clean_confirmation(acct_env):
    _signed_in("a", "b")
    before = _rows()
    text = account_command.handle("use a")
    assert "Error" not in text and _rows() == before
    assert accounts.resolve_selected().label == "a"


@pytest.mark.parametrize("raw", ["use ghost", "use ../x", "use -x", "use", "use a b", "use unsigned"])
def test_use_with_a_bad_label_errors_and_changes_nothing(acct_env, raw):
    _signed_in("a", "b")
    accounts.register_account("unsigned")  # registered, never signed in
    store, marker = _auth_json(), accounts.selection_marker_path().read_bytes()
    text = account_command.handle(raw)
    assert text.startswith("Error") or text.startswith("Usage"), text
    assert _auth_json() == store and accounts.selection_marker_path().read_bytes() == marker


def test_use_of_an_unsigned_account_says_how_to_sign_in(acct_env):
    _signed_in("a")
    accounts.register_account("fresh")
    text = account_command.handle("use fresh")
    assert f"hermes auth add {PROVIDER} --label fresh" in text


def test_use_never_picks_a_row_that_is_not_an_account(acct_env):
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential
    from hermes_cli.auth import write_credential_pool

    _signed_in("a")
    rows = _rows()
    rows.append(
        PooledCredential(
            provider=PROVIDER, id="oth1", label="other", auth_type=AUTH_TYPE_API_KEY, priority=1,
            source="manual", access_token="x",
        ).to_dict()
    )
    write_credential_pool(PROVIDER, rows)
    before = _auth_json()
    assert account_command.handle("use other").startswith("Error")
    assert _auth_json() == before


def test_use_matches_the_label_exactly_not_an_entry_id(acct_env):
    """Core's own target lookup tries the entry id first; a label that looks like another row's id must not pick it."""
    _signed_in("a")
    a_id = next(r["id"] for r in _rows() if r["label"] == "a")
    _signed_in(a_id)  # an account whose label is a's entry id
    account_command.handle(f"use {a_id}")
    assert [r["label"] for r in _rows()][0] == a_id  # the labelled row moved, not the row that owns that id
    assert accounts.resolve_selected().label == a_id
    _signed_in("c")
    before = _auth_json()
    c_id = next(r["id"] for r in _rows() if r["label"] == "c")
    assert account_command.handle(f"use {c_id}").startswith("Error")  # an entry id that is not a label
    assert _auth_json() == before


def test_use_waits_for_the_same_lock_as_every_other_marker_write(acct_env):
    _signed_in("a", "b")
    done = threading.Event()
    result = []

    def run():
        result.append(account_command.handle("use b"))
        done.set()

    with accounts._marker_lock():
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert not done.wait(0.4), "use did not wait for the lock"
    assert done.wait(5)
    thread.join()
    assert "Error" not in result[0] and accounts.resolve_selected().label == "b"


def test_use_survives_a_lock_that_cannot_be_opened_by_changing_nothing(acct_env):
    _signed_in("a", "b")
    lock = accounts.selection_marker_path().with_suffix(".lock")
    lock.unlink()
    lock.mkdir()
    before = _auth_json()
    text = account_command.handle("use b")
    assert text.startswith("Error") and _auth_json() == before


def test_the_rest_of_the_fail_closed_rules_are_unchanged(acct_env):
    _signed_in("a", "b")
    account_command.handle("use b")
    _native("auth_remove_command", target="b")  # the active one goes: a must not be promoted
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


# --- open chats ----------------------------------------------------------------------------


def test_the_reply_says_what_happens_to_chats_on_a_bare_model_and_on_an_account_model(acct_env):
    _signed_in("a", "b")
    text = account_command.handle("use b")
    assert text.startswith("Now serving b")
    assert 'without "@"' in text and "next message" in text and "history is then sent" in text
    assert "<model>@<label>" in text and "keep their account" in text


def test_a_live_client_follows_the_default_for_bare_ids_and_keeps_an_account_named_in_the_model(acct_env, made):
    _signed_in("a", "b")
    live = AntigravityClient()
    made.append(live)
    assert live._account.label == "a"
    account_command.handle("use b")
    assert live._account.label == "a"  # nothing moves until the next request
    for model, expected in (("a-flash@a", "a"), ("b-flash", "b"), ("a-flash@a", "a")):
        try:
            live.chat.completions.create(model=model, messages=[{"role": "user", "content": "hi"}])
        except (RuntimeError, OSError):
            pass  # the fake agy ends the turn at once; the binding is what is checked
        assert live._account.label == expected, model


# --- the command surface -------------------------------------------------------------------


def test_unknown_subcommands_get_the_usage_text(acct_env):
    text = account_command.handle("frobnicate")
    assert "/antigravity list" in text and "/antigravity use <label>" in text


def test_the_profile_exposes_the_command_for_the_companion(acct_env):
    from providers import get_provider_profile

    _signed_in("a", "b")
    profile = get_provider_profile(PROVIDER)
    assert profile.accounts_command("use b").startswith("Now serving")
    assert accounts.resolve_selected().label == "b"


def test_core_reuses_one_client_for_the_whole_session_and_the_account_follows_each_request(acct_env, made):
    """Core's own per-request client slot (agent/client_lifecycle.py) hands the same client back every turn.

    The client no longer fixes its account for life: each request resolves it from its model id, so the same
    client object serves a bare id with the default account of the moment and `m@label` with that label.
    """
    from agent.client_lifecycle import ClientLifecycleMixin
    from providers import get_provider_profile

    _signed_in("a", "b")
    profile = get_provider_profile(PROVIDER)

    class Session(ClientLifecycleMixin):
        provider = PROVIDER

        def __init__(self):
            self._client_kwargs = {"base_url": "agy://local", "api_key": accounts.placeholder_for("a")}

        def _ensure_primary_openai_client(self, reason):
            return object()

        def _create_openai_client(self, kwargs, reason, shared):
            client = profile.create_client(**kwargs)
            made.append(client)
            return client

    chat = Session()
    turn1 = chat._create_request_openai_client(reason="request_complete", api_kwargs={})
    assert turn1._account.label == "a"
    chat._close_request_openai_client(turn1, reason="request_complete")  # a clean finish keeps it cached

    account_command.handle("use b")  # the user switches in the middle of the chat

    turn2 = chat._create_request_openai_client(reason="request_complete", api_kwargs={})
    assert turn2 is turn1  # core reuses the client for the session
    try:
        turn2.chat.completions.create(model="b-flash", messages=[{"role": "user", "content": "hi"}])
    except (RuntimeError, OSError):
        pass
    assert turn2._account.label == "b"  # the bare id followed the new default at this request
    chat._close_request_openai_client(turn2, reason="request_complete")

    new_chat = Session()  # /new
    assert new_chat._create_request_openai_client(reason="request_complete", api_kwargs={})._account.label == "b"


# --- what will actually be served ----------------------------------------------------------


def test_use_says_when_a_session_override_wins(acct_env, monkeypatch):
    _signed_in("a", "b", "c")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    text = account_command.handle("use c")
    assert not text.startswith("Now serving c")
    assert "ANTIGRAVITY_ACCOUNT" in text and "b" in text and "wins" in text
    assert [r["label"] for r in _rows()][0] == "c"  # the stored choice did change
    assert accounts.resolve_selected().label == "b"  # and the text matches what is served


def test_use_says_when_the_config_dir_wins(acct_env, monkeypatch):
    _signed_in("a", "b")
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "custom"))
    text = account_command.handle("use b")
    assert not text.startswith("Now serving")
    assert "ANTIGRAVITY_CONFIG_DIR" in text and "wins" in text and "host" in text.lower()


def test_use_with_an_override_for_the_same_account_is_a_plain_confirmation(acct_env, monkeypatch):
    _signed_in("a", "b")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    assert account_command.handle("use b").startswith("Now serving b")


def test_use_ignores_a_non_account_row_that_shares_the_label(acct_env):
    """Only account rows may be matched (a registered-label check alone would not catch a lookalike)."""
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential
    from hermes_cli.auth import write_credential_pool

    _signed_in("a", "b")
    rows = _rows()
    rows.append(
        PooledCredential(
            provider=PROVIDER, id="dup001", label="b", auth_type=AUTH_TYPE_API_KEY, priority=len(rows),
            source="manual", access_token="x",
        ).to_dict()
    )
    write_credential_pool(PROVIDER, rows)
    text = account_command.handle("use b")
    assert text.startswith("Now serving b"), text
    first = _rows()[0]
    assert first["label"] == "b" and first["source"] == accounts.ACCOUNT_SOURCE  # the account row moved
