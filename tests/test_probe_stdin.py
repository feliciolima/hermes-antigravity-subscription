"""Non-interactive agy spawns never inherit the terminal; only the sign-in keeps it.

Seen on a real tty: `hermes auth status` made agy query the terminal (a Secondary Device
Attributes request) and the reply ended up in the user's shell input. Every probe now gets
stdin=DEVNULL (and its own session, so there is no controlling tty to open).
"""

from __future__ import annotations

import contextlib
import os
import pty
import subprocess
import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import account_auth  # noqa: E402
import accounts  # noqa: E402
import custom_agent  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402
from custom_agent import agy_version as real_agy_version  # noqa: E402  (the conftest stubs the module attribute)


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(usage, "_cached_usage", None)
    monkeypatch.setattr(usage, "_cached_timestamp", 0.0)
    monkeypatch.setattr(usage, "_account_usage_cache", {}, raising=False)
    monkeypatch.setattr(custom_agent, "_versions", {})
    monkeypatch.setattr(custom_agent, "agy_version", real_agy_version)


@contextlib.contextmanager
def _terminal_on_stdin():
    """Make fd 0 of this process a real tty (a pty slave), as in a user's shell."""
    master, slave = pty.openpty()
    saved = os.dup(0)
    os.dup2(slave, 0)
    try:
        assert os.isatty(0)
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, slave, master):
            os.close(fd)


def _signed_in(label="alpha"):
    accounts.register_account(label)
    plant_token(accounts.account_config_dir(label), label)
    return accounts.Account(label)


def _tty_flags(env):
    return [c["STDIN_TTY"] for c in env.agy_calls()]


def test_the_harness_sees_an_inherited_terminal(acct_env):
    """Control: a plain spawn inherits the tty, so the checks below are not vacuous."""
    with _terminal_on_stdin():
        subprocess.run([str(acct_env.agy), "--version"], capture_output=True, check=True)
    assert _tty_flags(acct_env) == [True]


def test_the_usage_probe_does_not_inherit_the_terminal(acct_env):
    account = _signed_in()
    with _terminal_on_stdin():
        assert usage.get_account_usage_snapshot(account=account) is not None
    assert _tty_flags(acct_env) and not any(_tty_flags(acct_env))


def test_the_models_probe_does_not_inherit_the_terminal(acct_env):
    account = _signed_in()
    with _terminal_on_stdin():
        models._run_models_probe(account, 10)
        models._run_models_probe(None, 10)  # the default (no account) scope too
    assert len(_tty_flags(acct_env)) == 2 and not any(_tty_flags(acct_env))


def test_the_version_probe_does_not_inherit_the_terminal(acct_env):
    with _terminal_on_stdin():
        real_agy_version(str(acct_env.agy))  # the fake prints no semver: only the spawn matters
    assert _tty_flags(acct_env) == [False]


def test_status_probes_every_account_without_the_terminal(acct_env, capsys):
    _signed_in("alpha")
    _signed_in("beta")
    with _terminal_on_stdin():
        assert account_auth.auth_handler("status", types.SimpleNamespace(provider=PROVIDER)) is True
    assert len(_tty_flags(acct_env)) >= 2 and not any(_tty_flags(acct_env))


@pytest.mark.parametrize(
    "call",
    [
        lambda env, acct: usage.get_account_usage_snapshot(account=acct),
        lambda env, acct: models._run_models_probe(acct, 10),
        lambda env, acct: models._run_models_probe(None, 10),
        lambda env, acct: real_agy_version(str(env.agy)),
    ],
    ids=["usage", "models-account", "models-default", "version"],
)
def test_every_probe_is_spawned_with_stdin_devnull_and_its_own_session(acct_env, monkeypatch, call):
    account = _signed_in()
    seen = []
    real_run = subprocess.run

    def spy(argv, *a, **kw):
        if str(argv[0]) == str(acct_env.agy):
            seen.append(kw)
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    call(acct_env, account)
    assert seen, "no agy spawn observed"
    for kw in seen:
        assert kw.get("stdin") is subprocess.DEVNULL
        if os.name != "nt":
            assert kw.get("start_new_session") is True


def test_the_sign_in_keeps_the_terminal(acct_env, monkeypatch):
    accounts.check_registrable("alpha")
    seen = []
    real_run = subprocess.run

    def spy(argv, *a, **kw):
        seen.append(kw)
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setenv("FAKE_AGY_SIGNIN", "alpha")
    with _terminal_on_stdin():
        account_auth.auth_handler("add", types.SimpleNamespace(provider=PROVIDER, label="alpha"))
    (kw,) = seen
    for key in ("stdin", "stdout", "stderr", "capture_output", "input", "start_new_session"):
        assert key not in kw, f"sign-in must inherit stdio, but passes {key}"
    assert _tty_flags(acct_env) == [True]  # agy saw the terminal on stdin
