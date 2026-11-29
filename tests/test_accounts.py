"""Account registry on the native Hermes credential pool: labels, selection, typed errors."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
from acct_support import PROVIDER  # noqa: E402


def _add(*labels):
    for label in labels:
        accounts.register_account(label)


def _switch(label):
    import types

    from hermes_cli import auth_commands as ac

    ac.auth_priority_command(types.SimpleNamespace(provider=PROVIDER, target=label, priority=0))


@pytest.mark.parametrize("label", ["a", "work", "Jane.Doe", "x_y-z", "a" * 64, "0"])
def test_valid_labels(label):
    assert accounts.validate_label(label) == label


@pytest.mark.parametrize(
    "label",
    ["", " ", "a b", "a/b", "../x", "..", ".", ".hidden", "a\\b", "a" * 65, "é", "a\x00b", "a\nb", None, 5],
)
def test_invalid_labels_are_rejected(label):
    with pytest.raises(accounts.InvalidLabel):
        accounts.validate_label(label)


def test_home_is_derived_only_from_the_validated_label(acct_env):
    assert accounts.accounts_root() == acct_env.accounts_dir
    assert accounts.account_home("a") == acct_env.accounts_dir / "a"
    assert accounts.account_config_dir("a") == acct_env.accounts_dir / "a" / ".gemini" / "antigravity-cli"
    with pytest.raises(accounts.InvalidLabel):
        accounts.account_home("../../root")


def test_accounts_dir_override(acct_env, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNTS_DIR", str(acct_env.tmp / "elsewhere"))
    assert accounts.account_home("a") == acct_env.tmp / "elsewhere" / "a"


def test_ensure_account_home_is_private(acct_env):
    home = accounts.ensure_account_home("a")
    assert home.is_dir()
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert stat.S_IMODE(accounts.accounts_root().stat().st_mode) == 0o700


def test_no_rows_means_upstream_single_account_behaviour(acct_env):
    assert accounts.resolve_selected() is None
    assert accounts.list_accounts() == []


def test_priority_zero_row_is_the_selected_account(acct_env):
    _add("alpha", "beta")
    assert [a.label for a in accounts.list_accounts()] == ["alpha", "beta"]
    assert accounts.resolve_selected().label == "alpha"
    _switch("beta")
    assert accounts.resolve_selected().label == "beta"
    assert accounts.get_active().label == "beta"


def test_env_override_selects_only_a_registered_label(acct_env, monkeypatch):
    _add("alpha", "beta")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "beta")
    assert accounts.resolve_selected().label == "beta"
    assert accounts.get_active().label == "alpha"  # the persisted choice is untouched


@pytest.mark.parametrize("value", ["ghost", "../alpha", "ALPHA ", "a b"])
def test_env_override_with_unknown_label_errors_and_never_falls_back(acct_env, monkeypatch, value):
    _add("alpha")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", value)
    with pytest.raises(accounts.AccountError):
        accounts.resolve_selected()


def test_env_override_with_zero_registered_accounts_errors(acct_env, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "ghost")
    with pytest.raises(accounts.UnknownAccount):
        accounts.resolve_selected()


def test_explicit_config_dir_wins_and_ignores_the_registry(acct_env, monkeypatch):
    _add("alpha")
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "explicit"))
    assert accounts.resolve_selected() is None


def test_a_tampered_home_in_the_row_is_never_used(acct_env):
    _add("alpha")
    import json

    auth = acct_env.hermes_home / "auth.json"
    data = json.loads(auth.read_text())
    data["credential_pool"][PROVIDER][0]["home"] = "/root"
    auth.write_text(json.dumps(data))
    assert accounts.resolve_selected().home == acct_env.accounts_dir / "alpha"


def test_an_invalid_head_row_errors_instead_of_picking_the_next_row(acct_env):
    _add("alpha", "beta")
    import json

    auth = acct_env.hermes_home / "auth.json"
    data = json.loads(auth.read_text())
    data["credential_pool"][PROVIDER][0]["label"] = "../evil"
    auth.write_text(json.dumps(data))
    with pytest.raises(accounts.NoAccountSelected):
        accounts.resolve_selected()


def test_rows_from_other_sources_are_not_accounts(acct_env):
    import uuid

    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    load_pool(PROVIDER).add_entry(
        PooledCredential(
            provider=PROVIDER, id=uuid.uuid4().hex[:6], label="stray", auth_type=AUTH_TYPE_API_KEY,
            priority=0, source="manual", access_token="x",
        )
    )
    assert accounts.list_accounts() == []
    assert accounts.resolve_selected() is None


def test_register_account_adds_one_private_row_without_secrets(acct_env):
    account, first = accounts.register_account("alpha")
    assert first is True and account.label == "alpha"
    assert account.home.is_dir()
    again, first_again = accounts.register_account("alpha")
    assert first_again is False and again.label == "alpha"
    _, second_first = accounts.register_account("beta")
    assert second_first is False
    from agent.credential_pool import load_pool

    rows = load_pool(PROVIDER).entries()
    assert [r.label for r in rows] == ["alpha", "beta"]
    assert all(r.access_token == f"{PROVIDER}:{r.label}" for r in rows)  # own placeholder, never a credential
    assert not any("mail" in k for r in rows for k in r.extra)


def test_register_account_rejects_labels_that_differ_only_by_case(acct_env):
    accounts.register_account("Alpha")
    with pytest.raises(accounts.InvalidLabel):
        accounts.register_account("alpha")


def test_register_account_rejects_a_bad_label_before_touching_disk(acct_env):
    with pytest.raises(accounts.InvalidLabel):
        accounts.register_account("../x")
    assert not acct_env.accounts_dir.exists()


def test_an_unreadable_pool_fails_closed(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    def boom(*_a, **_k):
        raise OSError("disk on fire")

    monkeypatch.setattr(auth_mod, "read_credential_pool", boom)
    with pytest.raises(accounts.AccountPoolError):
        accounts.resolve_selected()
