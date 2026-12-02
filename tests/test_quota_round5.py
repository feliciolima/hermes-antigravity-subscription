"""Round 5: quota evidence from the agy log is per-turn and confirmed-first.

Synthetic data only. Items: (1) a newer ambiguous 429 line never hides a confirmed quota line,
(2) only bytes written after the pre-send snapshot count as this turn's evidence.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import accounts
from process import QUOTA_AMBIGUOUS, QUOTA_CONFIRMED, _check_early_quota_error, snapshot_agy_logs
from stream import AntigravityStream
from test_quota_loops import BARE, INIT, PINNED, _err, _inert, _result, _text, run_turn
from test_stream_tool_protocol import _init_then_slow_result, _stream

CONFIRMED = (
    "I0921 21:19:51.264799 299 run.go:395] Run: attempt 1 failed "
    "(RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h2m3s.), retrying in 4s"
)
AMBIGUOUS = "I0921 21:19:55.000000 299 run.go:395] Run: attempt 2 failed (RESOURCE_EXHAUSTED (code 429)), retrying in 8s"
CREDITS = "E1008 06:00:00.000000 100 run.go:100] Your AI credits balance is too low to continue."


def _log(d: Path, name="cli-x.log"):
    (d / "log").mkdir(exist_ok=True)
    return d / "log" / name


@pytest.fixture(autouse=True)
def _clear_latch():
    accounts._quota_latch.clear()
    yield
    accounts._quota_latch.clear()


# --- finding 1: confirmed evidence beats a later ambiguous line ------------------------------

def test_r5_confirmed_line_followed_by_an_ambiguous_one_gives_the_confirmed_kind(tmp_path):
    _log(tmp_path).write_text(CONFIRMED + "\n" + AMBIGUOUS + "\n")
    hit = _check_early_quota_error(tmp_path)
    assert hit.kind == QUOTA_CONFIRMED and "Individual quota reached" in hit


def test_r5_an_ambiguous_line_alone_gives_the_ambiguous_kind(tmp_path):
    _log(tmp_path).write_text(AMBIGUOUS + "\n")
    hit = _check_early_quota_error(tmp_path)
    assert hit.kind == QUOTA_AMBIGUOUS and "code 429" in hit


def test_r5_the_credits_phrase_beats_a_later_ambiguous_line(tmp_path):
    _log(tmp_path).write_text(CREDITS + "\n" + AMBIGUOUS + "\n")
    hit = _check_early_quota_error(tmp_path)
    assert hit.kind == QUOTA_CONFIRMED and "credits balance is too low" in hit


@pytest.mark.parametrize("is_worker", [False, True])
def test_r5_final_error_and_exit_paths_agree_with_the_helper(tmp_path, is_worker):
    _log(tmp_path).write_text(CONFIRMED + "\n" + AMBIGUOUS + "\n")
    events = [{"event": "result", "result": {"status": "ERROR", "error": "interrupted"}}]
    stream, proc, _c = _stream(events, tools=False, is_worker=is_worker, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError)


def test_r5_nonzero_exit_without_result_reports_the_confirmed_line(tmp_path):
    _log(tmp_path).write_text(CONFIRMED + "\n" + AMBIGUOUS + "\n")
    stream, proc, _c = _stream([], tools=False, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError)


def test_r5_an_ambiguous_hit_alone_stays_retryable_and_sets_no_latch(tmp_path):
    _log(tmp_path).write_text(AMBIGUOUS + "\n")
    stream, proc, _c = _stream([], tools=False, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError)
    assert accounts._quota_latch == {}


# --- finding 5: the watchdog -------------------------------------------------------------------

def test_r5_watchdog_with_both_lines_terminates_typed_as_quota(tmp_path):
    _log(tmp_path).write_text(CONFIRMED + "\n" + AMBIGUOUS + "\n")
    proc = _init_then_slow_result(1.8)
    client = MagicMock()
    client._isolated_gemini_dir = tmp_path
    client._terminate_process = MagicMock()
    stream = AntigravityStream(proc=proc, client=client, model="fixture-only", timeout=5.0)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert exc.value.code == "antigravity_quota"
    client._terminate_process.assert_called()


def test_r5_watchdog_with_an_ambiguous_line_only_terminates_but_is_not_quota(tmp_path):
    _log(tmp_path).write_text(AMBIGUOUS + "\n")
    proc = _init_then_slow_result(1.8)
    client = MagicMock()
    client._isolated_gemini_dir = tmp_path
    client._terminate_process = MagicMock()
    stream = AntigravityStream(proc=proc, client=client, model="fixture-only", timeout=5.0)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert getattr(exc.value, "code", None) != "antigravity_quota"
    client._terminate_process.assert_called()
    assert accounts._quota_latch == {}


# --- finding 2: only this turn's bytes ----------------------------------------------------------

def _with_snapshot(stream, d):
    stream._log_snapshot = snapshot_agy_logs(d)


def _generic_interrupted(tmp_path, *, before: str | None, after: str | None, age: float = 1.0):
    """A log that already holds `before` at the snapshot; the turn then appends `after`; agy reports 'interrupted'."""
    path = _log(tmp_path)
    if before is not None:
        path.write_text(before + "\n")
        old = time.time() - age
        os.utime(path, (old, old))  # recent enough for the old 2 s mtime heuristic
    events = [{"event": "result", "result": {"status": "ERROR", "error": "interrupted"}}]
    stream, proc, _c = _stream(events, tools=False, gemini_dir=tmp_path)
    proc.poll.return_value = 1
    _with_snapshot(stream, tmp_path)
    if after is not None:
        with open(path, "a") as f:
            f.write(after + "\n")
    return stream


def test_r5_a_stale_quota_line_from_before_the_snapshot_is_not_this_turns(tmp_path):
    stream = _generic_interrupted(tmp_path, before=CONFIRMED, after=None)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert not isinstance(exc.value, accounts.AntigravityQuotaError) and "interrupted" in str(exc.value)
    assert accounts._quota_latch == {}


def test_r5_the_same_line_appended_after_the_snapshot_is_a_quota_error(tmp_path):
    stream = _generic_interrupted(tmp_path, before="I0921 run.go] earlier turn, fine", after=CONFIRMED)
    with pytest.raises(RuntimeError) as exc:
        list(stream)
    assert isinstance(exc.value, accounts.AntigravityQuotaError)


def test_r5_a_file_replaced_after_the_snapshot_is_read_from_the_start(tmp_path):
    path = _log(tmp_path)
    path.write_text(CONFIRMED + "\n" + "x" * 500 + "\n")
    snap = snapshot_agy_logs(tmp_path)
    path.unlink()
    path.write_text(CONFIRMED + "\n")  # new inode, smaller
    assert _check_early_quota_error(tmp_path, snapshot=snap).kind == QUOTA_CONFIRMED


def test_r5_a_truncated_file_is_read_from_the_start(tmp_path):
    path = _log(tmp_path)
    path.write_text("y" * 2000 + "\n")
    snap = snapshot_agy_logs(tmp_path)
    with open(path, "w") as f:  # same inode, now shorter than the snapshot size
        f.write(CONFIRMED + "\n")
    assert _check_early_quota_error(tmp_path, snapshot=snap).kind == QUOTA_CONFIRMED


def test_r5_a_new_file_is_read_whole_and_an_untouched_old_one_is_skipped(tmp_path):
    _log(tmp_path, "cli-old.log").write_text(CONFIRMED + "\n")
    snap = snapshot_agy_logs(tmp_path)
    assert _check_early_quota_error(tmp_path, snapshot=snap) is None
    _log(tmp_path, "cli-new.log").write_text(AMBIGUOUS + "\n")
    assert _check_early_quota_error(tmp_path, snapshot=snap).kind == QUOTA_AMBIGUOUS


def test_r5_new_bytes_are_capped_at_16_kib_per_file(tmp_path):
    path = _log(tmp_path)
    path.write_text("a\n")
    snap = snapshot_agy_logs(tmp_path)
    with open(path, "a") as f:
        f.write(CONFIRMED + "\n" + ("filler line\n" * 3000))  # the line sits beyond the last 16 KiB
    assert _check_early_quota_error(tmp_path, snapshot=snap) is None


def test_r5_without_a_snapshot_the_old_scan_still_works(tmp_path):
    _log(tmp_path).write_text(CONFIRMED + "\n")
    assert _check_early_quota_error(tmp_path, min_mtime=time.time() - 5).kind == QUOTA_CONFIRMED
    assert _check_early_quota_error(tmp_path, min_mtime=time.time() + 100) is None


# --- real core loop (fake agy) ------------------------------------------------------------------

@pytest.mark.parametrize("model", [PINNED, BARE])
def test_r5_loop_partial_generic_result_and_a_log_with_confirmed_then_ambiguous(acct_env, tmp_path, model):
    steps = [
        {"stdout": [INIT, _text("Partial."), _result(status="ERROR", error="interrupted")],
         "log": CONFIRMED + "\n" + AMBIGUOUS, "exit": 1},
        {"stdout": [INIT, _text("Hello there."), _result(status="SUCCESS", response="Hello there.")]},  # a resend would succeed
    ]
    out = run_turn(acct_env, tmp_path, steps, model)
    assert out["dispatches"] == 1, "no resend"
    assert out["failed"] and out["exit"] == out["cli_exit"] != 0
    assert "felicioht4 is out of quota" in out["shown"]
    _inert(out)
    assert not out["fallback_asked"]


def test_r5_loop_turn_two_with_a_generic_error_is_not_reported_as_quota(acct_env, tmp_path):
    steps = [
        {"stdout": [INIT, _result(status="ERROR", error="interrupted")], "log": CONFIRMED, "exit": 1},
        {"stdout": [INIT, _result(status="ERROR", error="interrupted")], "exit": 1},  # no new log bytes
    ]
    out = run_turn(acct_env, tmp_path, steps, PINNED, turn2=True)
    first, second = out["turn2_first_shown"], out["turn2_shown"]
    assert "felicioht4 is out of quota" in first
    assert "out of quota" not in second, second
    assert out["turn2_failed"]
