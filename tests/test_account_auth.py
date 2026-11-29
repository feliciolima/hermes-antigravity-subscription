"""``hermes auth add|status|logout|refresh`` for this provider (the auth_handler)."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import account_auth  # noqa: E402
import accounts  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(usage, "_cached_usage", None)
    monkeypatch.setattr(usage, "_account_usage_cache", {}, raising=False)


def _args(**kw):
    return types.SimpleNamespace(provider=PROVIDER, **kw)


def _agy_signin_calls(env):
    return [c for c in env.agy_calls() if c["argv"][:1] == ["-p"]]


def _add(label, monkeypatch=None, marker=None):
    if monkeypatch is not None:
        monkeypatch.setenv("FAKE_AGY_SIGNIN", marker or label)
    return account_auth.auth_handler("add", _args(label=label))


def test_the_profile_ships_the_handler_and_hermes_dispatches_to_it(acct_env, monkeypatch, capsys):
    import __init__ as plugin_module
    from hermes_cli import auth_commands as ac
    from hermes_cli.auth_plugin_providers import plugin_auth_handler

    assert plugin_module.antigravity_profile.auth_handler is not None
    assert plugin_auth_handler(PROVIDER) is not None
    monkeypatch.setenv("FAKE_AGY_SIGNIN", "alpha")
    ac.auth_add_command(_args(label="alpha"))  # the real `hermes auth add ... --label alpha` entry point
    assert [a.label for a in accounts.list_accounts()] == ["alpha"]
    assert accounts.has_token(accounts.Account("alpha"))


def test_add_requires_a_label_and_touches_nothing(acct_env):
    with pytest.raises(SystemExit, match="--label"):
        account_auth.auth_handler("add", _args(label=None))
    assert acct_env.agy_calls() == [] and not acct_env.accounts_dir.exists()


@pytest.mark.parametrize("label", ["../x", "a/b", ".hidden", "a b", "x" * 65])
def test_add_rejects_an_invalid_label_before_touching_disk(acct_env, label):
    with pytest.raises(SystemExit):
        account_auth.auth_handler("add", _args(label=label))
    assert acct_env.agy_calls() == [] and not acct_env.accounts_dir.exists()


def test_add_signs_in_inside_the_account_home_and_registers_it(acct_env, monkeypatch, capsys):
    assert _add("alpha", monkeypatch) is True
    (call,) = _agy_signin_calls(acct_env)
    assert call["argv"] == ["-p", "/usage", "--output-format", "json"]
    assert call["HOME"] == str(accounts.account_home("alpha"))  # agy writes its own token there
    assert call["SSH_CONNECTION"] and call["DBUS"] is None and call["AUTO_UPDATE_OFF"] == "true"
    assert accounts.has_token(accounts.Account("alpha"))
    out = capsys.readouterr().out
    assert "alpha" in out and "default" in out.lower()  # first account: it says it is now the default
    assert "fake-token-body" not in out


def test_add_success_is_the_token_file_not_the_exit_code(acct_env, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_EXIT", "3")  # agy exits non-zero after writing its token
    assert _add("alpha", monkeypatch) is True
    assert [a.label for a in accounts.list_accounts()] == ["alpha"]


def test_add_fails_without_a_token_even_if_agy_exits_zero(acct_env, monkeypatch):
    monkeypatch.setenv("FAKE_AGY_EXIT0_NO_TOKEN", "1")
    with pytest.raises(SystemExit, match="no sign-in|token"):
        account_auth.auth_handler("add", _args(label="alpha"))
    assert accounts.list_accounts() == []  # nothing registered
    assert len(_agy_signin_calls(acct_env)) == 1  # one attempt, no retry loop


def test_add_with_a_token_in_an_unexpected_place_registers_nothing_and_names_the_files(acct_env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_AGY_FILE_NAME", "some-other-token-name")
    with pytest.raises(SystemExit) as exc:
        _add("alpha", monkeypatch)
    assert accounts.list_accounts() == []
    assert "some-other-token-name" in str(exc.value)  # file names only, to diagnose
    assert "fake-token-body" not in str(exc.value)


def test_second_account_is_registered_but_does_not_take_over(acct_env, monkeypatch, capsys):
    _add("alpha", monkeypatch)
    capsys.readouterr()
    _add("beta", monkeypatch)
    out = capsys.readouterr().out
    assert accounts.get_active().label == "alpha"
    assert "priority" in out and "beta" in out  # tells how to switch


def test_adding_a_label_that_differs_only_by_case_is_refused_before_signing_in(acct_env, monkeypatch):
    _add("Alpha", monkeypatch)
    before = len(_agy_signin_calls(acct_env))
    with pytest.raises(SystemExit):
        _add("alpha", monkeypatch)
    assert len(_agy_signin_calls(acct_env)) == before


def test_readding_a_signed_in_account_does_not_spawn_agy_again(acct_env, monkeypatch):
    _add("alpha", monkeypatch)
    n = len(acct_env.agy_calls())
    assert account_auth.auth_handler("add", _args(label="alpha")) is True
    assert len(acct_env.agy_calls()) == n
    assert [a.label for a in accounts.list_accounts()] == ["alpha"]


def test_status_lists_accounts_active_marker_token_and_quota(acct_env, capsys):
    for label in ("alpha", "beta"):
        accounts.register_account(label)
    plant_token(accounts.account_config_dir("alpha"), "alpha")  # beta stays signed out
    assert account_auth.auth_handler("status", _args()) is True
    out = capsys.readouterr().out
    lines = {ln.split()[0]: ln for ln in out.splitlines() if ln.split() and ln.split()[0] in ("alpha", "beta")}
    assert "default" in lines["alpha"] and "signed in" in lines["alpha"] and "50%" in lines["alpha"]
    assert "default" not in lines["beta"] and "not signed in" in lines["beta"]
    assert "fake-token-body" not in out and str(acct_env.home) not in out


def test_status_with_no_accounts_says_upstream_behaviour(acct_env, capsys):
    assert account_auth.auth_handler("status", _args()) is True
    out = capsys.readouterr().out.lower()
    assert "no antigravity accounts" in out and "--label" in out


def test_status_reports_the_session_override_and_flags_an_unknown_one(acct_env, monkeypatch, capsys):
    accounts.register_account("alpha")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "ghost")
    account_auth.auth_handler("status", _args())
    out = capsys.readouterr().out
    assert "ANTIGRAVITY_ACCOUNT" in out and "ghost" in out and "not registered" in out


def test_logout_and_refresh_are_owned_and_delete_nothing(acct_env, monkeypatch, capsys):
    _add("alpha", monkeypatch)
    n = len(acct_env.agy_calls())
    assert account_auth.auth_handler("logout", _args()) is True
    assert account_auth.auth_handler("refresh", _args()) is True
    out = capsys.readouterr().out
    assert "hermes auth remove" in out
    assert accounts.has_token(accounts.Account("alpha")) and [a.label for a in accounts.list_accounts()] == ["alpha"]
    assert len(acct_env.agy_calls()) == n


def test_unknown_actions_are_declined(acct_env):
    assert account_auth.auth_handler("frobnicate", _args()) is False
