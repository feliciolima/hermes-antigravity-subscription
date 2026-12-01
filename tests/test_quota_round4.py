"""Round 4: mixed evidence, one latch key, structured 429 through core's real classifier.

Real core classifier; synthetic data only.
"""

from __future__ import annotations

import importlib
import json
import types
from unittest.mock import MagicMock

import pytest

import accounts
from acct_support import PROVIDER
from test_stream_tool_protocol import _stream

entry = importlib.import_module("antigravity_plugin_entry")

QUOTA = "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h2m3s."
LOG = f"I0921 21:19:51.264799 299 run.go:395] Run: attempt 1 failed ({QUOTA}), retrying in 4s\n"


def _write_log(d, text=LOG):
    (d / "log").mkdir(exist_ok=True)
    (d / "log" / "cli-x.log").write_text(text)


# --- item 1: every source is judged before a generic error is returned -----------------------

@pytest.mark.parametrize("generic", ["interrupted", "stream closed", "unknown failure"])
def test_r4_generic_result_error_does_not_hide_quota_in_the_agy_log(tmp_path, generic):
    _write_log(tmp_path)
    events = [
        {"event": "step_update", "step_update": {"text_delta": "Partial."}},
        {"event": "result", "result": {"status": "ERROR", "error": generic}},
    ]
    stream, proc, _client = _stream(events, tools=False, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError), str(exc.value)


def test_r4_generic_result_error_without_quota_evidence_stays_generic(tmp_path):
    _write_log(tmp_path, "I0921 run.go:395] Run: attempt 1 failed (connection reset), retrying in 4s\n")
    events = [{"event": "result", "result": {"status": "ERROR", "error": "interrupted"}}]
    stream, proc, _client = _stream(events, tools=False, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError)
    assert "interrupted" in str(exc.value)


def test_r4_the_log_location_is_the_one_captured_for_that_request(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir(), second.mkdir()
    _write_log(first)
    events = [{"event": "result", "result": {"status": "ERROR", "error": "interrupted"}}]
    stream, proc, client = _stream(events, tools=False, gemini_dir=first)
    client._isolated_gemini_dir = second  # the client moved on to another request/binding
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError), "must read the dir captured at creation"


# --- item 2: one internal latch key, separate from the display label --------------------------

@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(accounts, "_quota_latch_clock", lambda: now[0])
    accounts._quota_latch.clear()
    return now


def test_r4_default_login_key_is_stored_and_found_and_labelled_default(clock):
    key = accounts.DEFAULT_ACCOUNT_KEY
    accounts.latch_quota(key, "m", QUOTA)
    err = accounts.latched_quota(key, "m")
    assert isinstance(err, accounts.AntigravityQuotaError)
    assert "default" in str(err), "display label for the default login"


def test_r4_default_key_cannot_collide_with_a_registered_label():
    for label in ("default", "Default", "a", "felicioht4"):
        accounts.validate_label(label)  # registered labels are valid labels...
    with pytest.raises(accounts.InvalidLabel):
        accounts.validate_label(accounts.DEFAULT_ACCOUNT_KEY)  # ...and the internal key is not one


def test_r4_account_literally_named_default_has_its_own_latch(clock):
    accounts.latch_quota(accounts.DEFAULT_ACCOUNT_KEY, "m", QUOTA)
    assert accounts.latched_quota("default", "m") is None
    accounts.latch_quota("default", "m2", QUOTA)
    assert accounts.latched_quota(accounts.DEFAULT_ACCOUNT_KEY, "m2") is None


def test_r4_stream_latches_under_the_key_not_the_label(clock):
    from stream import AntigravityStream

    stream = AntigravityStream(proc=MagicMock(), client=MagicMock(), model="m", timeout=1, account_label="")
    assert stream.account_key == "" and stream.account_label == "default"
    stream._model_error(QUOTA)
    assert list(accounts._quota_latch) == [("", "m")]
    assert accounts.latched_quota("", "m") is not None


# --- item 3: structured 429 through core's real classify_api_error ----------------------------

def _classify(exc):
    from agent.error_classifier import classify_api_error

    return classify_api_error(exc, provider=PROVIDER, model="m")


class RateLimitError(Exception):  # the SDK's class name; matched by name through the MRO
    pass


class _Resp:
    status_code = 429


def _with(exc, **attrs):
    for k, v in attrs.items():
        setattr(exc, k, v)
    return exc


@pytest.mark.parametrize(
    "exc",
    [
        _with(RuntimeError("Antigravity model error: slow down"), status_code=429),
        _with(RuntimeError("Antigravity model error: slow down"), response=_Resp()),
        _with(RuntimeError("Antigravity model error: slow down"), code="resource_exhausted"),
        _with(RuntimeError("Antigravity model error: slow down"), error_code="429"),
        RateLimitError("Antigravity model error: slow down"),
    ],
    ids=["status_code", "response.status", "code", "error_code", "sdk-class"],
)
def test_r4_structured_429_is_upstream_rate_limit(exc):
    classified = _classify(exc)
    assert classified.reason.value == "upstream_rate_limit"
    assert not classified.should_rotate_credential and not classified.should_fallback


def test_r4_confirmed_quota_and_overload_still_win_over_a_structured_429():
    quota = _with(accounts.AntigravityQuotaError("lbl", "m", QUOTA), status_code=429)
    assert _classify(quota).reason.value == "unknown"
    over = _with(RuntimeError("Antigravity model error: The model is overloaded. Please try again later."), status_code=429)
    assert _classify(over).reason.value == "overloaded"
    assert _classify(RuntimeError("Antigravity model error: slow down")).reason.value != "upstream_rate_limit"
