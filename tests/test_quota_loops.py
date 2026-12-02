"""T5-T8: whole Hermes turns (real ``AIAgent`` loop, real pool, real plugin) against a scripted fake agy.

Each case runs ``loop_probe.py`` in a child process (``HERMES_DISABLE_LAZY_INSTALLS=1``, fake HOME and
HERMES_HOME, placeholder tokens, relaunch sentinel) so a core bootstrap can never replace pytest. Fakes only:
no request leaves the machine. A dispatch is one start of agy with ``--model``.

BASELINE was measured with the same probe on d4860ca (main before PR #7): the three "same as main" rows
must dispatch exactly as often on this branch.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROBE = Path(__file__).with_name("loop_probe.py")
PLUGIN = Path(__file__).resolve().parent.parent
BASELINE = {"overload": 18, "stall": 3, "blip": 2}  # dispatches on d4860ca

QUOTA = "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h2m3s."
INIT = json.dumps({"event": "init", "conversation_id": "c"})


def _text(t):
    return json.dumps({"event": "step_update", "step_update": {"text_delta": t}})


def _result(**r):
    return json.dumps({"event": "result", "result": r})


def _err(text):
    return {"stdout": [INIT, _result(status="ERROR", error=text)], "exit": 1}


OK = {"stdout": [INIT, _text("Hello there."), _result(status="SUCCESS", response="Hello there.")]}
PINNED = "felicioht4-flash-high@felicioht4"
BARE = "felicioht4-flash-high"  # core's default account answers: the same account and latch key


def run_turn(acct_env, tmp_path, steps, model, stall="60", login="", turn2=False):
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps(steps))
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(acct_env.home),
        "HERMES_HOME": str(acct_env.hermes_home),
        "HERMES_DISABLE_LAZY_INSTALLS": "1",
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
        "PROBE_EXPECT_PYTHON": sys.executable,
        "ANTIGRAVITY_COMMAND": str(acct_env.agy),
        "FAKE_AGY_LOG": str(acct_env.log),
        "FAKE_AGY_SCENARIO": str(scenario),
        "ANTIGRAVITY_STREAM_STALL_SECONDS": stall,
        "PROBE_LOGIN": login,
        **({"PROBE_TURN2": "1"} if turn2 else {}),
        **({"PROBE_LOG_FILE": os.environ["PROBE_LOG_FILE"]} if os.environ.get("PROBE_LOG_FILE") else {}),
    }
    done = subprocess.run(
        [sys.executable, str(PROBE), str(PLUGIN), model, str(scenario)],
        env=env, capture_output=True, text=True, timeout=180,
    )
    assert "bootstrap relaunched" not in done.stderr + done.stdout, "core re-executed the interpreter"
    line = next((x for x in done.stdout.splitlines() if x.startswith("PROBE ")), None)
    assert line, f"probe printed no result (exit {done.returncode}): {done.stderr[-800:]}"
    out = json.loads(line[6:])
    out["exit"] = done.returncode
    out["shown"] = out["streamed"] + out["final"]
    return out


def _inert(out):
    assert out["marked"] == [] and not out["swapped"], "no pool row may be marked or swapped"


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t5_immediate_quota_is_one_dispatch_and_terminal(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [_err(QUOTA)], model)
    assert out["dispatches"] == 1 and out["failed"] and out["exit"] == out["cli_exit"] != 0, "core's own mapper decides the exit code"
    assert "felicioht4 is out of quota" in out["shown"]
    _inert(out)
    assert not out["fallback_asked"]


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t6_quota_after_text_fails_the_turn_with_partial_text_and_the_error(acct_env, tmp_path, model):
    steps = [{"stdout": [INIT, _text("Partial answer."), _result(status="ERROR", error=QUOTA)], "exit": 1}]
    out = run_turn(acct_env, tmp_path, steps, model)
    assert out["dispatches"] == 1, "the refused continuation must not reach agy"
    assert out["failed"] and out["exit"] == out["cli_exit"] != 0, "core must fail the turn, not end it quietly with exit 0"
    assert "Partial answer." in out["shown"] and "felicioht4 is out of quota" in out["shown"]
    _inert(out)
    assert not out["fallback_asked"]


MIXED_LOG = "attempt 1 failed (RESOURCE_EXHAUSTED: Individual quota reached. Resets in 1h2m3s.), retrying in 4s"


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t6_generic_result_error_with_quota_in_the_agy_log_is_the_quota_error(acct_env, tmp_path, model):
    """Round 4: a generic 'interrupted' result must not hide the quota line agy logged for this request."""
    steps = [{"stdout": [INIT, _text("Partial."), _result(status="ERROR", error="interrupted")],
              "log": MIXED_LOG, "exit": 1}]
    out = run_turn(acct_env, tmp_path, steps, model)
    assert out["dispatches"] == 1 and out["failed"] and out["exit"] == out["cli_exit"] != 0
    assert "felicioht4 is out of quota" in out["shown"]
    _inert(out)
    assert not out["fallback_asked"]


@pytest.mark.parametrize("login", ["override", "legacy"])
def test_t6_default_login_and_config_dir_override_latch_the_partial_response(acct_env, tmp_path, login):
    """Round 4: the default login and ANTIGRAVITY_CONFIG_DIR store and look up one latch key."""
    steps = [{"stdout": [INIT, _text("Partial answer."), _result(status="ERROR", error=QUOTA)], "exit": 1}]
    model = "gemini-3.7-flash" if login == "override" else BARE  # an override serves only built-in ids
    out = run_turn(acct_env, tmp_path, steps, model, login=login)
    assert out["dispatches"] == 1, "the continuation after the partial text must be refused by the latch"
    assert out["failed"] and "Partial answer." in out["shown"] and "out of quota" in out["shown"]


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t7_quota_inside_an_incomplete_tool_frame_is_the_quota_error(acct_env, tmp_path, model):
    steps = [{"stdout": [INIT, _text('<tool_call>{"id": "a", "type"'), _result(status="ERROR", error=QUOTA)], "exit": 1}]
    out = run_turn(acct_env, tmp_path, steps, model)
    assert out["dispatches"] == 1 and out["failed"]
    assert "felicioht4 is out of quota" in out["shown"]
    assert "incomplete tool call block" not in out["shown"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_ambiguous_429_retries_once_and_recovers(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [_err("RESOURCE_EXHAUSTED (code 429)"), OK], model)
    assert out["dispatches"] == 2 and not out["failed"] and out["exit"] == 0
    assert "Hello there." in out["shown"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_ambiguous_429_that_keeps_failing_stops_after_three(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [_err("RESOURCE_EXHAUSTED (code 429)")], model)
    assert out["dispatches"] == 3 and out["failed"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_billing_is_one_dispatch_and_says_out_of_credits(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [_err("Your AI credits balance is too low to continue.")], model)
    assert out["dispatches"] == 1 and out["failed"]
    assert "credits" in out["shown"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_explicit_overload_dispatches_as_on_main(acct_env, tmp_path, model):
    steps = [_err("RESOURCE_EXHAUSTED (code 429): The model is overloaded. Please try again later.")]
    out = run_turn(acct_env, tmp_path, steps, model)
    assert out["dispatches"] == BASELINE["overload"] and out["failed"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_stall_dispatches_as_on_main(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [{"stdout": [INIT], "hang": 30, "exit": 1}], model, stall="1")
    assert out["dispatches"] == BASELINE["stall"] and out["failed"]
    assert "out of quota" not in out["shown"]
    _inert(out)


@pytest.mark.parametrize("model", [PINNED, BARE])
def test_t8_network_blip_dispatches_as_on_main_and_answers(acct_env, tmp_path, model):
    out = run_turn(acct_env, tmp_path, [{"stderr": "connection reset by peer", "exit": 1}, OK], model)
    assert out["dispatches"] == BASELINE["blip"] and not out["failed"]
    assert "Hello there." in out["shown"]
    _inert(out)
