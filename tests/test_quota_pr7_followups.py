"""Follow-ups to the quota/pool-isolation fix: partial streams, stall results, overload, copy.

Run against the real core (classifier, pool recovery, ``AIAgent.run_conversation``). Synthetic
credentials only: the markers below must never reach an exception, a log or a user message.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import accounts
from stream import AntigravityStream
from test_quota_pool_isolation import _agent, _core_verdict, _marked, pool3  # noqa: F401 (fixture)
from test_stream_stall import _Client, _HangingProc, _line

MARKERS = ("user@example.invalid", "ya29.SYNTHETIC", "1//SYNTHETIC")
LEAK = " user@example.invalid ya29.SYNTHETIC 1//SYNTHETIC"
QUOTA = "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h2m3s."
OVERLOAD = "RESOURCE_EXHAUSTED (code 429): The model is overloaded. Please try again later."


def _result(error: str) -> str:
    return _line({"event": "result", "result": {"status": "ERROR", "error": error}})


def _stalled_stream(error: str, *, worker: bool, monkeypatch, label="fixture-account"):
    """agy goes silent, the watchdog terminates it and its final result arrives as it dies."""
    proc = _HangingProc([])
    client = _Client(proc)
    original_read = proc.readline

    def read():
        if not proc._lines:
            proc._gone.wait(timeout=4)
        return original_read()

    def release(_):
        proc._lines.append(_result(error))
        proc.terminate()

    proc.readline = read
    client._mock._terminate_process.side_effect = release
    monkeypatch.setenv("ANTIGRAVITY_STREAM_STALL_SECONDS", "0.3")
    return AntigravityStream(
        proc=proc, client=client, model="fixture-model", timeout=5, account_label=label, is_worker=worker
    )


# --- finding 2: stall branches are typed and redacted ---------------------------------------

@pytest.mark.parametrize("worker", [False, True])
def test_quota_result_during_stall_termination_is_typed_redacted_and_inert(worker, monkeypatch, pool3):
    stream = _stalled_stream(QUOTA + LEAK, worker=worker, monkeypatch=monkeypatch)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    err = exc.value
    assert isinstance(err, accounts.AntigravityQuotaError) and err.account_label == "fixture-account"
    assert not any(m in f"{err!s}{err!r}{err.detail}" for m in MARKERS)
    agent = _agent(pool3, "fixture-model@felicioht4")
    verdict = _core_verdict(pool3, err, "fixture-model@felicioht4")
    assert _marked(pool3) == [] and not verdict.swapped and not verdict.retried
    assert not agent._swap_credential.called


@pytest.mark.parametrize("worker", [False, True])
def test_ordinary_hang_keeps_the_stall_diagnosis_and_is_redacted(worker, monkeypatch):
    stream = _stalled_stream("interrupted" + LEAK, worker=worker, monkeypatch=monkeypatch)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError)
    assert "agy silent for" in str(exc.value)
    assert not any(m in str(exc.value) for m in MARKERS)


# --- finding 3: only confirmed quota/billing is inert; overload keeps today's retry ---------

@pytest.mark.parametrize(
    "text,typed",
    [
        (QUOTA, True),
        ("RESOURCE_EXHAUSTED (code 429): quota exceeded for this project", True),
        ("Your AI credits balance is too low to continue.", True),
        ("daily or billing cap reached", True),
        (OVERLOAD, False),
        ("RESOURCE_EXHAUSTED (code 429): no capacity available right now", False),
        ("RESOURCE_EXHAUSTED (code 429)", False),  # ambiguous 429: keep today's retry
        ("code 429", False),
        ("connection reset by peer", False),
    ],
)
def test_error_typing_boundary(text, typed):
    stream = AntigravityStream(proc=MagicMock(), client=MagicMock(), model="m", timeout=1, account_label="lbl")
    err = stream._model_error(text)
    assert isinstance(err, accounts.AntigravityQuotaError) is typed


@pytest.mark.parametrize("text,retried", [(QUOTA, False), (OVERLOAD, True), ("RESOURCE_EXHAUSTED (code 429)", True)])
def test_core_retries_overload_but_not_quota(text, retried, pool3):
    stream = AntigravityStream(proc=MagicMock(), client=MagicMock(), model="m", timeout=1, account_label="lbl")
    verdict = _core_verdict(pool3, stream._model_error(text), "m@felicioht4")
    assert verdict.retried is retried
    assert _marked(pool3) == [] and not verdict.swapped


def test_overload_from_the_agy_log_reaches_the_stream_untyped(tmp_path):
    (tmp_path / "log").mkdir()
    (tmp_path / "log" / "cli-x.log").write_text(
        f"I0921 21:19:51.264799 299 run.go:395] Run: attempt 1 failed ({OVERLOAD}), retrying in 4s\n"
    )
    proc = MagicMock()
    proc.stdout.readline.return_value = ""
    proc.poll.return_value = 1
    client = MagicMock()
    client._isolated_gemini_dir = tmp_path
    stream = AntigravityStream(proc=proc, client=client, model="m", timeout=5, account_label="lbl")
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError)


def test_untyped_quota_text_with_the_plugin_prefix_is_inert_for_the_pool(pool3):
    for text in (
        "Antigravity model error: RESOURCE_EXHAUSTED (code 429): Individual quota reached.",
        "Antigravity execution failed: quota exceeded",
    ):
        verdict = _core_verdict(pool3, RuntimeError(text), "m@felicioht4")
        assert not verdict.retried and not verdict.swapped, text
    assert _marked(pool3) == []
    # an overload with the same markers is not swallowed by the backstop
    assert _core_verdict(pool3, RuntimeError("Antigravity model error: " + OVERLOAD), "m@felicioht4").retried
