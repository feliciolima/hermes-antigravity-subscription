"""A 429 on one account must not bench, rotate or retry anything in Hermes' credential pool.

Core's pool blames the entry IT dispatched (``_failed_credential_identity``), not the ``@label``
account that answered, so any quota error that core classifies as rate_limit/billing marks the wrong
rows. The plugin raises a typed ``AntigravityQuotaError`` and its classify hook answers a verdict that
core's pool does not act on. These tests run the real core classifier and pool recovery.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import models  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402
from client import AntigravityClient  # noqa: E402
from stream import AntigravityStream  # noqa: E402

QUOTA_LINE = (
    "I0921 21:19:51.264799 299 run.go:395] Run: attempt 1 failed (RESOURCE_EXHAUSTED (code 429): "
    "Individual quota reached. Please upgrade. Resets in 1h49m22s.), retrying in 4s"
)
BILLING_LINE = "E1008 06:00:00.000000 100 run.go:100] Your AI credits balance is too low to continue."
LABELS = ("felicioht4", "feliciorlima", "felicioht2")


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)


@pytest.fixture
def pool3(acct_env):
    """Three signed-in accounts in the real pool; felicioht4 is priority 0 (the default)."""
    from agent.credential_pool import load_pool

    for label in LABELS:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)
    return load_pool(PROVIDER)


@pytest.fixture
def made():
    clients: list[AntigravityClient] = []
    yield clients
    for c in clients:
        c.close()


def _agent(pool, model):
    first = pool.entries()[0]
    return types.SimpleNamespace(
        _credential_pool=pool,
        provider=PROVIDER,
        base_url=None,
        api_key=first.access_token,
        _credential_pool_entry_id=first.id,
        model=model,
        _swap_credential=MagicMock(return_value=True),
    )


def _core_verdict(pool, exc, model):
    """What core does with ``exc``: classify, try pool recovery, decide whether the request is retried."""
    from agent.agent_runtime_helpers import recover_with_credential_pool
    from agent.error_classifier import RETRYABLE_CLIENT_REASONS, classify_api_error

    agent = _agent(pool, model)
    classified = classify_api_error(exc, provider=PROVIDER, model=model)
    recovered, _ = recover_with_credential_pool(
        agent, status_code=getattr(exc, "status_code", None), has_retried_429=False,
        classified_reason=classified.reason, error_context=None,
    )
    is_client_error = (
        not classified.retryable and not classified.should_compress
        and classified.reason not in RETRYABLE_CLIENT_REASONS
    )
    return types.SimpleNamespace(
        classified=classified, recovered=recovered, retried=not is_client_error, swapped=agent._swap_credential.called
    )


def _marked(pool):
    return [
        e.label for e in pool.entries()
        if e.last_status or e.last_error_reason or e.last_error_code or e.model_cooldowns
    ]


def _agy_model_calls(acct_env):
    rows = [json.loads(x) for x in acct_env.log.read_text().splitlines()]
    return [r for r in rows if "--model" in r["argv"]]


def _turn(acct_env, model, made):
    c = AntigravityClient()
    made.append(c)
    return c._create_chat_completion(model=model, messages=[{"role": "user", "content": "hi"}], timeout=20, stream=False)


def _request_with_quota(acct_env, made, monkeypatch, model, line=QUOTA_LINE):
    monkeypatch.setenv("FAKE_AGY_QUOTA", line)
    with pytest.raises(Exception) as ctx:
        _turn(acct_env, model, made)
    return ctx.value


def test_the_11_20_sequence_marks_nothing_and_calls_the_provider_once(acct_env, pool3, made, monkeypatch):
    """Plan test (incident): 429 on Model@feliciorlima, 3 accounts, core's default is felicioht4."""
    model = "feliciorlima-flash-high@feliciorlima"
    calls = 0
    for _ in range(5):  # core's retry budget is larger than the one request this must end after
        err = _request_with_quota(acct_env, made, monkeypatch, model)
        calls = len(_agy_model_calls(acct_env))
        verdict = _core_verdict(pool3, err, model)
        if not verdict.retried:
            break
    assert calls == 1, "a quota error must not be retried"
    assert not verdict.recovered and not verdict.swapped
    assert _marked(pool3) == [], "no pool row may be benched"
    assert isinstance(err, accounts.AntigravityQuotaError)
    assert err.account_label == "feliciorlima"
    assert "feliciorlima" in str(err)
    assert "felicioht4" not in str(err) and "felicioht2" not in str(err)


def test_quota_on_the_default_account_with_a_bare_model_marks_nothing(acct_env, pool3, made, monkeypatch):
    err = _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high")
    verdict = _core_verdict(pool3, err, "felicioht4-flash-high")
    assert isinstance(err, accounts.AntigravityQuotaError) and "felicioht4" in str(err)
    assert not verdict.retried and not verdict.recovered and not verdict.swapped
    assert _marked(pool3) == []
    assert len(_agy_model_calls(acct_env)) == 1


def test_billing_path_gets_the_same_treatment(acct_env, pool3, made, monkeypatch):
    model = "feliciorlima-flash-high@feliciorlima"
    err = _request_with_quota(acct_env, made, monkeypatch, model, line=BILLING_LINE)
    verdict = _core_verdict(pool3, err, model)
    assert isinstance(err, accounts.AntigravityQuotaError) and err.account_label == "feliciorlima"
    assert not verdict.retried and not verdict.recovered and not verdict.swapped
    assert _marked(pool3) == []


def test_a_transient_network_error_keeps_todays_retry_behaviour(pool3):
    exc = RuntimeError("Antigravity execution failed: connection reset by peer")
    verdict = _core_verdict(pool3, exc, "felicioht4-flash-high")
    assert verdict.retried, "a transient error is still retried by core"
    assert _marked(pool3) == []


def test_classify_hook_verdict_is_inert_for_the_pool():
    import importlib

    entry = importlib.import_module("antigravity_plugin_entry")
    verdict = entry._classify_antigravity_error(accounts.AntigravityQuotaError("lbl", "m", "detail"))
    assert verdict["retryable"] is False
    assert verdict["should_rotate_credential"] is False
    assert verdict["should_fallback"] is False
    assert verdict["reason"] in {"unknown", "provider_policy_blocked"}


def test_message_is_one_line_with_label_group_and_reset_and_no_secret():
    err = accounts.AntigravityQuotaError(
        "feliciorlima", "gemini-3.8-flash",
        "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h49m22s. user@example.com ya29.SECRET 1//REFRESH",
    )
    msg = str(err)
    assert "\n" not in msg
    assert msg == (
        "Antigravity account feliciorlima is out of quota for gemini-3.8-flash; resets in 1h49m22s. "
        "Pick another account in the model picker, or /antigravity use <other-label> "
        "(it switches the default for model names without @)."
    )
    assert "use feliciorlima" not in msg  # /antigravity use never fixes the exhausted account itself
    for needle in ("ya29.", "1//", "@example.com", "SECRET"):
        assert needle not in msg


def test_message_without_a_known_reset_time_omits_it():
    msg = str(accounts.AntigravityQuotaError("alpha", "m", "RESOURCE_EXHAUSTED (code 429)"))
    assert "resets" not in msg and "alpha" in msg


def test_error_and_log_lines_carry_labels_only(acct_env, pool3, made, monkeypatch, caplog):
    leaky = QUOTA_LINE + " token=ya29.a0SECRETTOKEN refresh=1//0gREFRESH mail=someone@example.com"
    caplog.set_level(logging.DEBUG)
    err = _request_with_quota(acct_env, made, monkeypatch, "feliciorlima-flash-high@feliciorlima", line=leaky)
    text = str(err) + "\n" + "\n".join(r.getMessage() for r in caplog.records) + "\n" + repr(err)
    assert not re.search(r"ya29\.|1//|[\w.+-]+@[\w-]+\.\w+", text)
    assert "feliciorlima" in text


def test_stream_raises_typed_error_for_an_early_quota_log(tmp_path):
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "cli-x.log").write_text(QUOTA_LINE + "\n")
    proc = MagicMock()
    proc.stdout.readline.return_value = ""
    proc.poll.return_value = 1
    client = MagicMock()
    client._isolated_gemini_dir = tmp_path
    stream = AntigravityStream(proc=proc, client=client, model="gemini-3.8-flash", timeout=5.0, account_label="lbl")
    with pytest.raises(accounts.AntigravityQuotaError) as ctx:
        list(stream)
    assert ctx.value.account_label == "lbl" and ctx.value.model == "gemini-3.8-flash"


def test_pinned_request_copy_points_to_the_picker_not_to_antigravity_use():
    msg = str(accounts.AntigravityQuotaError("alpha", "gem", "Individual quota reached.", pinned=True))
    assert msg == (
        "Antigravity account alpha is out of quota for gem. "
        "Pick another account's row in the model picker, or /model gem@<other-label>."
    )
    assert "/antigravity use" not in msg


@pytest.mark.parametrize("pinned", [True, False])
def test_billing_copy_is_credit_specific_with_no_rotation_promise(pinned):
    msg = str(accounts.AntigravityQuotaError("alpha", "gem", "Your AI credits balance is too low", pinned=pinned))
    assert msg.startswith("AI credits too low on account alpha for gem. Add credits there, or ")
    assert "out of quota" not in msg and "use alpha" not in msg


def test_quota_in_the_stream_knows_whether_the_request_was_pinned(acct_env, pool3, made, monkeypatch):
    pinned = _request_with_quota(acct_env, made, monkeypatch, "feliciorlima-flash-high@feliciorlima")
    assert "/antigravity use" not in str(pinned) and "/model feliciorlima-flash-high@<other-label>" in str(pinned)
    bare = _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high")
    assert "/antigravity use <other-label>" in str(bare)


def test_a_sibling_account_is_dispatched_on_its_own_after_a_quota_error(acct_env, pool3, made, monkeypatch):
    _request_with_quota(acct_env, made, monkeypatch, "felicioht2-flash-high@felicioht2")
    monkeypatch.delenv("FAKE_AGY_QUOTA")
    try:
        _turn(acct_env, "feliciorlima-flash-high@feliciorlima", made)
    except Exception:
        pass  # the fake supplies no completion; only the dispatch matters
    calls = _agy_model_calls(acct_env)
    assert len(calls) == 2, "the sibling request must reach agy exactly once"
    assert calls[0]["HOME"] != calls[1]["HOME"], "each account runs under its own isolated HOME"
    assert _marked(pool3) == []
