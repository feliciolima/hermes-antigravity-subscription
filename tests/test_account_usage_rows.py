"""Per-account quota for the desktop picker: core asks the plugin once per pool row, with that row's token."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)
    import agent.account_usage_cache as cache

    monkeypatch.setattr(cache, "_snapshots", {})
    monkeypatch.setattr(cache, "_started", {})
    monkeypatch.setattr(cache, "refresh_account_usage_entries_async", lambda requests: [])
    monkeypatch.setattr(cache, "refresh_account_usage_async", lambda wanted: [])


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _profile():
    from providers import get_provider_profile

    return get_provider_profile(PROVIDER)


def _who(snapshot):
    return snapshot.raw["command"]["data"]["groups"][0]["description"]


def _usage_spawns(env):
    return [c for c in env.agy_calls() if c["argv"][:1] == ["-p"]]


def test_the_hook_answers_for_the_account_named_by_the_incoming_key(acct_env):
    _signed_in("a", "b")  # a is active
    snap = _profile().fetch_account_usage(api_key=accounts.placeholder_for("b"))
    assert _who(snap) == "b"
    assert snap.title == "Antigravity subscription (b)"
    assert snap.identity is None  # core files a per-row snapshot under the row's own id only if we set none


def test_the_hook_never_answers_a_named_but_unusable_account_with_another_one(acct_env):
    _signed_in("a")
    accounts.register_account("unsigned")  # registered, no sign-in
    plant_token(accounts.account_config_dir("ghost"), "ghost")  # a sign-in on disk, but never registered
    before = len(_usage_spawns(acct_env))
    assert _profile().fetch_account_usage(api_key=accounts.placeholder_for("unsigned")) is None
    assert _profile().fetch_account_usage(api_key=accounts.placeholder_for("ghost")) is None
    assert len(_usage_spawns(acct_env)) == before  # nothing was spawned for either


def test_a_key_that_names_no_account_keeps_todays_behaviour_for_the_active_account(acct_env):
    _signed_in("a", "b")
    for key in (None, PROVIDER, "something-else"):
        snap = _profile().fetch_account_usage(api_key=key)
        assert _who(snap) == "a" and snap.title == "Antigravity subscription (a)"
        assert snap.identity == "antigravity-account:a"


def test_usage_for_the_active_account_is_labelled_and_filed_under_the_legacy_slot(acct_env):
    from agent.account_usage import fetch_account_usage
    from agent.account_usage_cache import cached_account_usage

    _signed_in("a", "b")
    snap = fetch_account_usage(PROVIDER, api_key=accounts.placeholder_for("a"))  # the /usage path: no identity_id
    assert snap.title == "Antigravity subscription (a)"
    assert cached_account_usage(PROVIDER) is snap


def test_core_fills_each_picker_row_with_its_own_account_quota(acct_env):
    """The per-row refresh core runs (agent.account_usage_cache._refresh_entries), end to end."""
    from agent.account_usage import fetch_account_usage
    from agent.account_usage_cache import _identity_id_for, cached_account_usage
    from agent.credential_pool import load_pool

    _signed_in("a", "b", "c")
    assert accounts.migrate_placeholders() == 0  # new rows already carry their own token
    entries = load_pool(PROVIDER).entries()
    ids = {}
    for entry in entries:
        identity_id = _identity_id_for(PROVIDER, entry)
        ids[entry.label] = identity_id
        fetch_account_usage(
            PROVIDER, api_key=entry.runtime_api_key, read_only=True, identity_id=identity_id
        )
    assert len(set(ids.values())) == 3
    for label, identity_id in ids.items():
        assert _who(cached_account_usage(PROVIDER, identity_id=identity_id)) == label

    from hermes_cli.inventory import _apply_usage

    rows = [{"slug": PROVIDER, "authenticated": True}]
    _apply_usage(rows)
    shown = rows[0]["usage"]["accounts"]
    assert [(a["label"], a["state"]) for a in shown] == [("a", "ready"), ("b", "ready"), ("c", "ready")]
    assert all(a["windows"] for a in shown)


def test_one_usage_query_per_account_and_the_sixty_second_cache_holds(acct_env):
    _signed_in("a", "b")
    for _ in range(3):
        for label in ("a", "b"):
            assert _profile().fetch_account_usage(api_key=accounts.placeholder_for(label)) is not None
    assert len(_usage_spawns(acct_env)) == 2


def test_the_row_hook_is_read_only_it_never_touches_the_pool_or_the_marker(acct_env):
    from hermes_cli.auth import read_credential_pool

    _signed_in("a", "b")
    pool_before = read_credential_pool(PROVIDER)
    marker_before = accounts.selection_marker_path().read_bytes()
    _profile().fetch_account_usage(api_key=accounts.placeholder_for("b"))
    assert read_credential_pool(PROVIDER) == pool_before
    assert accounts.selection_marker_path().read_bytes() == marker_before
