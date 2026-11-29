"""The model catalog and its probe are account-scoped: one account never sees another's models."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import models  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_catalog_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(models, "_catalog_warned_at", float("-inf"))


def _signed_in(acct_env, *labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _switch(label):
    import types

    from hermes_cli import auth_commands as ac

    ac.auth_priority_command(types.SimpleNamespace(provider=PROVIDER, target=label, priority=0))


def test_two_accounts_never_see_each_others_catalog(acct_env):
    _signed_in(acct_env, "alpha", "beta")
    a = models.load_catalog(account=accounts.Account("alpha"))
    b = models.load_catalog(account=accounts.Account("beta"))
    assert set(a) == {"alpha-flash"} and set(b) == {"beta-flash"}
    assert set(models._cached_catalog(account=accounts.Account("alpha"))) == {"alpha-flash"}
    assert set(models._cached_catalog(account=accounts.Account("beta"))) == {"beta-flash"}


def test_the_account_cache_does_not_leak_into_the_default_scope(acct_env):
    _signed_in(acct_env, "alpha")
    models.load_catalog(account=accounts.Account("alpha"))
    assert models._catalog_cache is None  # the upstream single-account slot is untouched


def test_the_probe_runs_in_an_isolated_home_with_the_account_environment(acct_env):
    _signed_in(acct_env, "alpha")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # a different host login
    models.load_catalog(account=accounts.Account("alpha"))
    (call,) = acct_env.agy_calls()
    assert call["argv"] == ["models"]
    assert call["HOME"] not in (str(acct_env.home), str(accounts.account_home("alpha")))  # isolated temp HOME
    assert call["SSH_CONNECTION"]  # file storage, never the keyring
    assert call["DBUS"] is None
    assert call["AUTO_UPDATE_OFF"] == "true"


def test_a_tokenless_account_gets_no_catalog_and_spawns_nothing(acct_env):
    accounts.register_account("alpha")  # registered, never signed in
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # a host login that must not leak
    assert models.load_catalog(account=accounts.Account("alpha")) == {}
    assert acct_env.agy_calls() == []


def test_ambient_selection_follows_the_pool_but_caches_stay_per_account(acct_env):
    _signed_in(acct_env, "alpha", "beta")
    assert set(models.load_catalog()) == {"alpha-flash"}
    assert set(models._cached_catalog()) == {"alpha-flash"}
    _switch("beta")
    assert models._cached_catalog() is None  # alpha's snapshot is not served for beta
    assert set(models.load_catalog()) == {"beta-flash"}


def test_a_blocked_selection_yields_no_catalog_and_no_probe(acct_env, monkeypatch):
    _signed_in(acct_env, "alpha")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "ghost")
    assert models.load_catalog() == {}
    assert models._cached_catalog() is None
    assert acct_env.agy_calls() == []


def test_resolve_model_and_effort_uses_the_given_accounts_catalog(acct_env):
    _signed_in(acct_env, "alpha", "beta")
    alpha, beta = accounts.Account("alpha"), accounts.Account("beta")
    model, effort = models.resolve_model_and_effort("alpha-flash", "high", account=alpha)
    assert (model, effort) == ("alpha-flash-high", "high")
    # beta's catalog does not know alpha-flash: it is not resolved from alpha's snapshot.
    assert models._cached_catalog(account=beta) is None


def test_without_accounts_the_upstream_probe_is_unchanged(acct_env):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    assert set(models.load_catalog()) == {"host-flash"}
    assert models._catalog_cache is not None
    (call,) = acct_env.agy_calls()
    assert call["HOME"] == str(acct_env.home)  # upstream: the real HOME, no env override
