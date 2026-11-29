"""`hermes auth status` marks only the account a request would actually be served by."""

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


def _status(capsys):
    assert account_auth.auth_handler("status", types.SimpleNamespace(provider=PROVIDER)) is True
    out = capsys.readouterr().out
    rows = {ln.split()[0]: ln for ln in out.splitlines() if ln.split() and ln.split()[0] in ("a", "b", "c")}
    return out, rows


def _three_accounts():
    for label in ("a", "b", "c"):
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def test_without_an_override_the_priority_zero_account_is_marked(acct_env, capsys):
    _three_accounts()
    _, rows = _status(capsys)
    assert "default" in rows["a"] and "default" not in rows["b"] and "default" not in rows["c"]


def test_an_invalid_override_marks_nobody(acct_env, monkeypatch, capsys):
    _three_accounts()
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "nao-existe")
    out, rows = _status(capsys)
    assert not any("default" in row for row in rows.values())
    assert 'ANTIGRAVITY_ACCOUNT="nao-existe" is not registered; requests will fail.' in out


def test_a_valid_override_marks_only_the_override(acct_env, monkeypatch, capsys):
    _three_accounts()
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "c")
    _, rows = _status(capsys)
    assert "default" in rows["c"] and "session override" in rows["c"]
    assert "default" not in rows["a"] and "default" not in rows["b"]


def test_an_override_is_marked_even_while_a_removal_is_pending(acct_env, monkeypatch, capsys):
    _three_accounts()
    from hermes_cli import auth_commands as ac

    ac.auth_remove_command(types.SimpleNamespace(provider=PROVIDER, target="c"))
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    _, rows = _status(capsys)
    assert "default" in rows["b"] and "default" not in rows["a"]


def test_config_dir_wins_so_nobody_is_marked(acct_env, monkeypatch, capsys):
    _three_accounts()
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "custom"))
    out, rows = _status(capsys)
    assert not any("default" in row for row in rows.values())
    assert "ANTIGRAVITY_CONFIG_DIR is set" in out


def test_the_marker_never_disagrees_with_what_resolution_serves(acct_env, monkeypatch, capsys):
    _three_accounts()
    for override in ("", "b", "ghost"):
        monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", override)
        try:
            served = accounts.resolve_selected()
        except accounts.AccountError:
            served = None
        _, rows = _status(capsys)
        marked = {label for label, row in rows.items() if "default" in row}
        assert marked == ({served.label} if served else set())
