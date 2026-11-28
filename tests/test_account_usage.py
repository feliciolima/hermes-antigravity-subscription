"""Quota is read, cached and labelled per account."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_usage_state(monkeypatch):
    monkeypatch.setattr(usage, "_cached_usage", None)
    monkeypatch.setattr(usage, "_cached_timestamp", 0.0)
    monkeypatch.setattr(usage, "_account_usage_cache", {}, raising=False)


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _who(snapshot):
    return snapshot.raw["command"]["data"]["groups"][0]["description"]


def test_each_account_gets_its_own_labelled_snapshot(acct_env):
    _signed_in("alpha", "beta")
    a = usage.get_account_usage_snapshot(account=accounts.Account("alpha"))
    b = usage.get_account_usage_snapshot(account=accounts.Account("beta"))
    assert _who(a) == "alpha" and _who(b) == "beta"
    assert "alpha" in a.title and "beta" in b.title and a.title != b.title
    assert a.identity and b.identity and a.identity != b.identity
    assert a.provider == PROVIDER


def test_the_cache_is_per_account(acct_env):
    _signed_in("alpha", "beta")
    alpha, beta = accounts.Account("alpha"), accounts.Account("beta")
    usage.fetch_subscription_usage(account=alpha)
    usage.fetch_subscription_usage(account=alpha)  # served from cache
    assert len(acct_env.agy_calls()) == 1
    usage.fetch_subscription_usage(account=beta)  # a different account is never served alpha's cache
    assert len(acct_env.agy_calls()) == 2
    usage.fetch_subscription_usage(account=alpha, force_refresh=True)
    assert len(acct_env.agy_calls()) == 3


def test_the_account_cache_does_not_touch_the_default_slot(acct_env):
    _signed_in("alpha")
    usage.fetch_subscription_usage(account=accounts.Account("alpha"))
    assert usage._cached_usage is None and usage._cached_timestamp == 0.0


def test_the_usage_query_runs_with_the_account_environment(acct_env):
    _signed_in("alpha")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    usage.fetch_subscription_usage(account=accounts.Account("alpha"))
    (call,) = acct_env.agy_calls()
    assert call["argv"] == ["-p", "/usage", "--output-format", "json"]
    assert call["HOME"] not in (str(acct_env.home), str(accounts.account_home("alpha")))
    assert call["SSH_CONNECTION"] and call["DBUS"] is None
    assert call["AUTO_UPDATE_OFF"] == "true"


def test_a_tokenless_account_reports_no_usage_and_spawns_nothing(acct_env):
    accounts.register_account("alpha")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    assert usage.get_account_usage_snapshot(account=accounts.Account("alpha")) is None
    assert acct_env.agy_calls() == []


def test_ambient_selection_switches_with_the_pool(acct_env):
    import types

    from hermes_cli import auth_commands as ac

    _signed_in("alpha", "beta")
    assert _who(usage.get_account_usage_snapshot()) == "alpha"
    ac.auth_priority_command(types.SimpleNamespace(provider=PROVIDER, target="beta", priority=0))
    assert _who(usage.get_account_usage_snapshot()) == "beta"


def test_a_blocked_selection_reports_no_usage_and_spawns_nothing(acct_env, monkeypatch):
    _signed_in("alpha")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "ghost")
    assert usage.get_account_usage_snapshot() is None
    assert acct_env.agy_calls() == []


def test_without_accounts_the_snapshot_is_the_upstream_one(acct_env):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    snap = usage.get_account_usage_snapshot()
    assert snap.title == "Antigravity subscription" and snap.identity is None
    assert usage._cached_usage is not None
