"""scripts/smoke.sh against the fake agy: passes for a signed-in account, stops at the first failure, prints no secrets."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from acct_support import plant_token

SMOKE = Path(__file__).resolve().parent.parent / "scripts" / "smoke.sh"


def _run(acct_env, *args, extra_env=None):
    import os

    env = {**os.environ, "HOME": str(acct_env.home), "ANTIGRAVITY_COMMAND": str(acct_env.agy), "FAKE_AGY_LOG": str(acct_env.log)}
    env.update(extra_env or {})
    return subprocess.run(["bash", str(SMOKE), *args], capture_output=True, text=True, env=env, timeout=60)


def test_smoke_passes_for_a_signed_in_account_and_prints_no_secrets(acct_env):
    plant_token(acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli", "alpha")
    res = _run(acct_env, "alpha", "--no-prompt")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "SMOKE PASS: alpha" in res.stdout
    assert "fake-token-body" not in res.stdout + res.stderr
    calls = acct_env.agy_calls()
    assert {c["argv"][0] for c in calls} == {"--version", "models", "-p"}
    for c in calls:
        if c["argv"][0] != "--version":
            assert c["HOME"] != str(acct_env.home)  # throwaway HOME, never the real one
            assert c["SSH_CONNECTION"] and c["DBUS"] is None and c["AUTO_UPDATE_OFF"] == "true"


def test_smoke_stops_at_the_first_failure_when_the_account_has_no_token(acct_env):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # a host login must not rescue it
    (acct_env.accounts_dir / "alpha").mkdir(parents=True)
    res = _run(acct_env, "alpha", "--no-prompt")
    assert res.returncode == 1 and "no token file" in res.stderr
    assert [c["argv"][0] for c in acct_env.agy_calls()] == ["--version"]  # nothing after the failed step


def test_smoke_uses_the_session_variable_and_rejects_a_bad_label(acct_env):
    plant_token(acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli", "alpha")
    assert _run(acct_env, "--no-prompt", extra_env={"ANTIGRAVITY_ACCOUNT": "alpha"}).returncode == 0
    assert _run(acct_env, "../x", "--no-prompt").returncode == 2
    assert _run(acct_env).returncode == 2  # no label at all


def test_smoke_never_gives_agy_the_terminal(acct_env):
    """On a real tty agy would query the terminal and the reply would land in the user's shell."""
    import os
    import pty

    plant_token(acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli", "alpha")
    master, slave = pty.openpty()
    try:
        env = {**os.environ, "HOME": str(acct_env.home), "ANTIGRAVITY_COMMAND": str(acct_env.agy),
               "FAKE_AGY_LOG": str(acct_env.log)}
        res = subprocess.run(["bash", str(SMOKE), "alpha", "--no-prompt"], stdin=slave, capture_output=True,
                             text=True, env=env, timeout=60)
    finally:
        os.close(master)
        os.close(slave)
    assert res.returncode == 0, res.stdout + res.stderr
    assert [c["STDIN_TTY"] for c in acct_env.agy_calls()] == [False, False, False]
