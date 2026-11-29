"""A model id the account cannot serve fails at once with a clear, non-retryable error.

Seen on floki: `hermes -z ... --provider antigravity-subscription-directsdk` without -m inherited the
config default `gpt-6.2-sol`; agy got `--model gpt-6.2-sol`, every call ended in BrokenPipeError and
the CLI hung until its 180 s timeout while the gateway kept retrying.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import client as client_mod  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import plant_token  # noqa: E402
from client import AntigravityClient  # noqa: E402

BAD = "gpt-6.2-sol"
MESSAGES = [{"role": "user", "content": "reply OK"}]


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(usage, "_cached_usage", None)


@pytest.fixture
def made():
    clients = []
    yield clients
    for c in clients:
        c.close()


def _signed_in(label="alpha"):
    accounts.register_account(label)
    plant_token(accounts.account_config_dir(label), label)
    return accounts.Account(label)


def _spawns(env):
    return [c for c in env.agy_calls() if c["argv"][:1] == ["--input-format"]]


def _client(made):
    c = AntigravityClient()
    made.append(c)
    return c


def test_an_unknown_model_fails_before_any_worker_is_spawned(acct_env, made):
    _signed_in("alpha")
    c = _client(made)
    started = time.monotonic()
    with pytest.raises(models.UnknownModelError) as err:
        c.chat.completions.create(model=BAD, messages=MESSAGES)
    assert time.monotonic() - started < 10
    text = str(err.value)
    assert BAD in text and 'account "alpha"' in text and "alpha-flash" in text  # names both, lists what works
    assert _spawns(acct_env) == []  # no `agy --model gpt-6.2-sol`, so nothing to break the pipe
    assert c._worker_proc is None


def test_the_error_is_a_value_error_with_a_stable_code(acct_env):
    err = models.UnknownModelError("m", "a", ["x"])
    assert isinstance(err, ValueError) and err.code == "unknown_model"


def test_hermes_classifies_it_as_model_not_found_and_not_transient(acct_env):
    """The gateway retry ladder only engages for transient verdicts (agent/turn_recovery_autorecover.py)."""
    from agent.error_classifier import TRANSIENT_REASONS, FailoverReason, classify_api_error

    verdict = classify_api_error(models.UnknownModelError(BAD, "alpha", ["alpha-flash"]), provider="x", model=BAD)
    assert verdict.reason is FailoverReason.model_not_found
    assert verdict.reason not in TRANSIENT_REASONS and not verdict.retryable


@pytest.mark.parametrize("model", ["alpha-flash", "alpha-flash-high", "flash", "gemini-3.8-flash", "gemini-3.1-pro-low"])
def test_models_the_account_can_serve_still_resolve(acct_env, model):
    account = _signed_in("alpha")
    resolved, _effort = models.resolve_model_and_effort(model, account=account)
    assert resolved


def test_the_default_scope_rejects_an_unknown_model_too(acct_env):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # no accounts registered
    with pytest.raises(models.UnknownModelError, match="default Antigravity login"):
        models.resolve_model_and_effort(BAD, account=None)


def test_without_a_live_catalog_only_familiar_families_pass(acct_env, monkeypatch):
    account = _signed_in("alpha")
    monkeypatch.setattr(models, "load_catalog", lambda *a, **k: {})  # `agy models` is unavailable
    assert models.resolve_model_and_effort("gemini-3.9-flash", account=account)[0].startswith("gemini-3.9-flash")
    with pytest.raises(models.UnknownModelError):
        models.resolve_model_and_effort(BAD, account=account)


def test_a_model_the_catalog_gains_later_is_accepted_after_the_reprobe(acct_env, monkeypatch):
    account = _signed_in("alpha")
    models.resolve_model_and_effort("alpha-flash", account=account)  # warm the snapshot
    plant_token(account.config_dir, "beta")  # the fake agy lists `beta-flash` from now on
    monkeypatch.setattr(models, "_CATALOG_UNKNOWN_REPROBE_SECONDS", 0.0)
    assert models.resolve_model_and_effort("beta-flash", account=account)[0].startswith("beta-flash")


# BrokenPipe: what the plugin does when a worker dies before it reads the prompt


def _bypass_model_check(monkeypatch):
    real = models.resolve_model_and_effort

    def lenient(model, reasoning_effort=None, account=models._AMBIENT):
        try:
            return real(model, reasoning_effort, account)
        except models.UnknownModelError:
            return model, None

    monkeypatch.setattr(client_mod, "resolve_model_and_effort", lenient)


def _wait_for_spawned_workers(monkeypatch):
    """Make the dead-worker case deterministic: the child has exited before the first write."""
    real = AntigravityClient._get_or_spawn_worker

    def spawn_then_wait(self, *a, **k):
        proc = real(self, *a, **k)
        proc.wait(timeout=10)
        return proc

    monkeypatch.setattr(AntigravityClient, "_get_or_spawn_worker", spawn_then_wait)


def test_a_worker_that_dies_at_start_ends_in_a_clear_error_not_a_raw_broken_pipe(acct_env, made, monkeypatch):
    """Reproduces the floki symptom with the fake agy: it exits at once when told `--model gpt-6.2-sol`."""
    _signed_in("alpha")
    monkeypatch.setenv("FAKE_AGY_REJECT_MODEL", BAD)
    _bypass_model_check(monkeypatch)
    _wait_for_spawned_workers(monkeypatch)
    c = _client(made)
    with pytest.raises(RuntimeError) as err:
        c.chat.completions.create(model=BAD, messages=MESSAGES)
    assert not isinstance(err.value, BrokenPipeError)
    text = str(err.value)
    assert "exited before reading the prompt" in text and "exit code 3" in text
    assert f"fake-agy: model rejected: {BAD}" in text  # agy's own stderr is what the user needs
    assert len(_spawns(acct_env)) == 2  # one respawn, as before, and then it stops
