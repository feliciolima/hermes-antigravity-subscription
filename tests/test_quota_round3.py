"""Round 3: the classifier is total and pool-inert (T1, T2), and quota evidence wins (T3).

Real core classifier and pool recovery; synthetic data only.
"""

from __future__ import annotations

import importlib
import json
import types
from unittest.mock import MagicMock

import pytest

import accounts
from acct_support import PROVIDER
from stream import AntigravityStream
from test_quota_pool_isolation import _agent, pool3  # noqa: F401 (fixture)
from test_stream_stall import _Client, _HangingProc, _line
from test_stream_tool_protocol import _stream

entry = importlib.import_module("antigravity_plugin_entry")

QUOTA = "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h2m3s."


def _allowlist() -> frozenset:
    allowed = getattr(entry, "ANTIGRAVITY_VERDICT_REASONS", None)
    assert allowed, "the plugin must declare its verdict-reason allowlist"
    return frozenset(allowed)


class _Boom:
    def __str__(self):
        raise ValueError("cannot render")


CORPUS = [
    accounts.AntigravityQuotaError("lbl", "m", QUOTA),
    accounts.AntigravityQuotaError("lbl", "m", "Your AI credits balance is too low."),
    RuntimeError("Antigravity model error: RESOURCE_EXHAUSTED (code 429)"),
    RuntimeError("Antigravity model error: code 429"),
    RuntimeError("Antigravity model error: The model is overloaded. Please try again later."),
    RuntimeError("Antigravity execution failed: agy silent for 90s"),
    RuntimeError("Antigravity execution failed: connection reset by peer"),
    RuntimeError("Antigravity execution failed: incomplete tool call block in stream"),
    RuntimeError("something nobody has seen before"),
    RuntimeError("Antigravity model error: please verify your account to continue"),
    RuntimeError("Antigravity model error: previous response was cut off"),
    RuntimeError(""),
    ValueError("x"),
]


def _verdicts():
    for exc in CORPUS:
        yield exc, entry._classify_antigravity_error(exc, status_code=None, error_code=None, message=str(exc), body=None, model="m")


# --- T1: total -----------------------------------------------------------------------------

@pytest.mark.parametrize("exc", CORPUS, ids=lambda e: str(e)[:50] or "empty")
def test_t1_classifier_is_total_and_pool_inert(exc):
    verdict = entry._classify_antigravity_error(
        exc, status_code=None, error_code=None, message=str(exc), body=None, model="m"
    )
    assert isinstance(verdict, dict), "the hook must never return None"
    assert verdict["reason"] in _allowlist()
    assert not verdict.get("should_rotate_credential") and not verdict.get("should_fallback")


def test_t1_ambiguous_429_stays_retryable_and_confirmed_quota_does_not():
    ambiguous = entry._classify_antigravity_error(
        RuntimeError("Antigravity model error: RESOURCE_EXHAUSTED (code 429)"),
        status_code=None, error_code=None, message="", body=None, model="m",
    )
    assert ambiguous["reason"] == "upstream_rate_limit" and ambiguous["retryable"] is True
    quota = entry._classify_antigravity_error(
        accounts.AntigravityQuotaError("lbl", "m", QUOTA), status_code=None, error_code=None, message="", body=None, model="m"
    )
    assert quota["reason"] == "unknown" and quota["retryable"] is False


def test_t1_never_raises_and_a_failure_is_terminal():
    for bad in (_Boom(), None):
        verdict = entry._classify_antigravity_error(
            bad, status_code="x", error_code=_Boom(), message=_Boom(), body=_Boom(), model=None
        )
        assert isinstance(verdict, dict) and verdict["reason"] in _allowlist()
        assert not verdict.get("should_rotate_credential") and not verdict.get("should_fallback")
    boom = entry._classify_antigravity_error(
        _Boom(), status_code=None, error_code=None, message=_Boom(), body=None, model="m"
    )
    assert boom["retryable"] is False


# --- T2: no allowlist reason reaches a pool mark or swap ------------------------------------

def _state(pool):
    return [
        (e.label, e.last_status, e.last_error_reason, e.last_error_code, dict(e.model_cooldowns or {}))
        for e in pool.entries()
    ]


def _failover_reasons():
    from agent.error_classifier import FailoverReason

    return list(FailoverReason)  # introspected: a reason core adds later is enumerated here


def test_t2_allowlist_is_a_subset_of_core_reasons():
    names = {r.value for r in _failover_reasons()}
    missing = _allowlist() - names
    assert not missing, f"allowlist names reasons core no longer defines: {sorted(missing)}"


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("exhausted", [False, True])
@pytest.mark.parametrize("pinned", [True, False])
def test_t2_no_allowlist_reason_marks_or_swaps(pool3, retried, exhausted, pinned):
    from agent.agent_runtime_helpers import recover_with_credential_pool

    allowed = _allowlist()
    offenders = []
    for reason in _failover_reasons():
        if reason.value not in allowed:
            continue
        model = "m@feliciorlima" if pinned else "m"
        agent = _agent(pool3, model)  # core's own entry is a sibling row, not the @label account
        if exhausted:
            pool3.entries()[0].last_status = "exhausted"
        before = _state(pool3)
        recover_with_credential_pool(
            agent, status_code=429, has_retried_429=retried, classified_reason=reason, error_context=None
        )
        if _state(pool3) != before or agent._swap_credential.called:
            offenders.append(reason.value)
        for e in pool3.entries():
            e.last_status = None
    assert not offenders, f"reasons that reach a pool mark or swap: {offenders}"


@pytest.mark.parametrize("retried", [False, True])
def test_t2_every_verdict_the_plugin_returns_is_inert_end_to_end(pool3, retried):
    from agent.agent_runtime_helpers import recover_with_credential_pool
    from agent.error_classifier import classify_api_error

    for exc in CORPUS:
        agent = _agent(pool3, "m@feliciorlima")
        before = _state(pool3)
        classified = classify_api_error(exc, provider=PROVIDER, model="m@feliciorlima")
        recover_with_credential_pool(
            agent, status_code=getattr(exc, "status_code", None), has_retried_429=retried,
            classified_reason=classified.reason, error_context=None,
        )
        assert _state(pool3) == before and not agent._swap_credential.called, (str(exc), classified.reason)


# --- T3: quota evidence beats an incomplete tool frame and a stall --------------------------

def _frame_then_quota(*, worker: bool):
    events = [
        {"event": "step_update", "step_update": {"text_delta": "Working on it. "}},
        {"event": "step_update", "step_update": {"text_delta": '<tool_call>{"id": "a", "type"'}},
        {"event": "result", "result": {"status": "ERROR", "error": QUOTA}},
    ]
    stream, _proc, client = _stream(events, tools=True, is_worker=worker)
    stream.account_label = "fixture-account"
    return stream


@pytest.mark.parametrize("worker", [False, True])
def test_t3_quota_beats_an_incomplete_tool_frame(worker):
    with pytest.raises(RuntimeError) as exc:
        list(_frame_then_quota(worker=worker))
    assert isinstance(exc.value, accounts.AntigravityQuotaError), str(exc.value)
    assert exc.value.account_label == "fixture-account"


def test_t3_an_incomplete_frame_without_quota_evidence_still_fails_as_before():
    events = [
        {"event": "step_update", "step_update": {"text_delta": '<tool_call>{"id": "a", "type"'}},
        {"event": "result", "result": {"status": "SUCCESS", "response": ""}},
    ]
    stream, _p, _c = _stream(events, tools=True)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert "incomplete tool call block" in str(exc.value)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError)


def test_t3_quota_from_the_agy_log_beats_an_incomplete_tool_frame(tmp_path):
    (tmp_path / "log").mkdir()
    events = [{"event": "step_update", "step_update": {"text_delta": '<tool_call>{"id": "a", "type"'}}]
    stream, proc, client = _stream(events, tools=True)
    client._isolated_gemini_dir = tmp_path
    (tmp_path / "log" / "cli-x.log").write_text(
        f"I0921 21:19:51.264799 299 run.go:395] Run: attempt 1 failed ({QUOTA}), retrying in 4s\n"
    )
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError), str(exc.value)


# --- T4: the 60 s latch ---------------------------------------------------------------------

from test_quota_pool_isolation import _agy_model_calls, _request_with_quota, made  # noqa: E402,F401


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(accounts, "_quota_latch_clock", lambda: now[0])
    return now


def _again(acct_env, made, model):
    """A second request; agy would hang on the quota fixture, so this one must be refused before agy starts."""
    from test_quota_pool_isolation import _turn

    with pytest.raises(accounts.AntigravityQuotaError) as ctx:
        _turn(acct_env, model, made)
    return ctx.value


def test_t4_second_request_inside_the_window_never_starts_agy(acct_env, pool3, made, monkeypatch, clock):
    model = "felicioht4-flash-high@felicioht4"
    _request_with_quota(acct_env, made, monkeypatch, model)
    assert len(_agy_model_calls(acct_env)) == 1
    clock[0] += 12
    err = _again(acct_env, made, model)
    assert len(_agy_model_calls(acct_env)) == 1, "the latched request must not start agy"
    assert "not re-sent; checked 12 s ago" in str(err) and "felicioht4" in str(err)


def test_t4_pinned_and_bare_requests_to_the_same_account_share_the_key(acct_env, pool3, made, monkeypatch, clock):
    # felicioht4 is the default account: "m" and "m@felicioht4" are the same (account, model).
    _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high@felicioht4")
    err = _again(acct_env, made, "felicioht4-flash-high")
    assert len(_agy_model_calls(acct_env)) == 1 and "not re-sent" in str(err)
    accounts._quota_latch.clear()
    _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high")
    err = _again(acct_env, made, "felicioht4-flash-high@felicioht4")
    assert len(_agy_model_calls(acct_env)) == 2 and "not re-sent" in str(err)


def test_t4_other_account_other_model_and_expiry_still_start_agy(acct_env, pool3, made, monkeypatch, clock):
    _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high@felicioht4")
    n = len(_agy_model_calls(acct_env))
    for model in ("feliciorlima-flash-high@feliciorlima", "felicioht4-flash-low@felicioht4"):
        _request_with_quota(acct_env, made, monkeypatch, model)  # a different key: agy starts (and hits quota)
        n += 1
        assert len(_agy_model_calls(acct_env)) == n, model
    clock[0] += accounts.QUOTA_LATCH_SECONDS + 1
    _request_with_quota(acct_env, made, monkeypatch, "felicioht4-flash-high@felicioht4")
    assert len(_agy_model_calls(acct_env)) == n + 1, "after the window the account is tried again"


def test_t4_only_confirmed_quota_latches(acct_env, pool3, made, monkeypatch, clock):
    stream = AntigravityStream(proc=MagicMock(), client=MagicMock(), model="m", timeout=1, account_label="lbl")
    stream._model_error("RESOURCE_EXHAUSTED (code 429)")
    stream._model_error("The model is overloaded. Please try again later.")
    assert accounts._quota_latch == {}
    stream._model_error(QUOTA)
    assert list(accounts._quota_latch) == [("lbl", "m")]


def test_t4_latch_is_thread_safe_and_prunes_expired(clock):
    import threading

    ts = [threading.Thread(target=accounts.latch_quota, args=(f"a{i}", "m", "")) for i in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(accounts._quota_latch) == 20
    clock[0] += accounts.QUOTA_LATCH_SECONDS + 1
    accounts.latch_quota("z", "m")
    assert list(accounts._quota_latch) == [("z", "m")]
