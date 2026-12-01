"""Fixtures for the multi-account tests: no real agy, no real HOME, no real Hermes home.

Everything lives under ``tmp_path``. ``agy`` is a fake script that logs how it was
called and writes dummy token files only inside the HOME it is given.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

_FAKE_AGY = textwrap.dedent(
    '''\
    #!{python}
    """Fake agy for tests. Never touches the network or the real HOME."""
    import json, os, sys
    from pathlib import Path

    home = Path(os.environ.get("HOME", ""))
    gem = home / ".gemini" / "antigravity-cli"
    def token_text():
        for name in ("jetski-standalone-oauth-token", "antigravity-oauth-token"):
            p = gem / name
            if p.is_file():
                return p.read_text()
        return None

    log = os.environ.get("FAKE_AGY_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{
                "argv": sys.argv[1:],
                "HOME": os.environ.get("HOME"),
                "SSH_CONNECTION": os.environ.get("SSH_CONNECTION"),
                "DBUS": os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
                "AUTO_UPDATE_OFF": os.environ.get("AGY_CLI_DISABLE_AUTO_UPDATE"),
                "STDIN_TTY": os.isatty(0),
                "TOKEN": (token_text() or "").split()[0] if token_text() else None,
                "T0": __import__("time").time(),
            }}) + "\\n")

    args = sys.argv[1:]
    if args[:1] == ["--version"]:
        print("fake-agy 0.0.0")
        sys.exit(0)
    if args[:1] == ["models"]:
        marker = token_text()
        if marker is None:
            print("Authentication required.", file=sys.stderr)
            sys.exit(1)
        # The fake token content names the catalog it serves (test data, not a secret).
        who = marker.strip().split()[0]
        if os.environ.get("FAKE_AGY_MODELS_SLEEP"):
            __import__("time").sleep(float(os.environ["FAKE_AGY_MODELS_SLEEP"]))
        if who in os.environ.get("FAKE_AGY_MODELS_FAIL_FOR", "").split(","):
            print("models unavailable", file=sys.stderr)
            sys.exit(1)
        for extra in os.environ.get("FAKE_AGY_MODELS_EXTRA", "").split(","):
            if extra:
                print(extra)
        print(marker.strip().split()[0] + "-flash-low")
        print(marker.strip().split()[0] + "-flash-medium")
        print(marker.strip().split()[0] + "-flash-high")
        sys.exit(0)
    if args[:1] == ["-p"]:
        if token_text() is None:
            if os.environ.get("FAKE_AGY_SIGNIN"):
                gem.mkdir(parents=True, exist_ok=True)
                (gem / os.environ.get("FAKE_AGY_FILE_NAME", "jetski-standalone-oauth-token")).write_text(
                    os.environ["FAKE_AGY_SIGNIN"] + " fake-token-body")
            elif os.environ.get("FAKE_AGY_EXIT0_NO_TOKEN"):
                sys.exit(0)
            else:
                print("Authentication required.", file=sys.stderr)
                sys.exit(1)
        if args[1:2] == ["/usage"] and os.environ.get("FAKE_AGY_USAGE_GROUPS"):
            # {{label: groups}} as JSON: each account gets its own quota groups (test data, not a secret).
            who = (token_text() or "x").strip().split()[0]
            groups = json.loads(os.environ["FAKE_AGY_USAGE_GROUPS"]).get(who, [])
            print(json.dumps({{"status": "SUCCESS", "command": {{"name": "usage", "data": {{"groups": groups}}}}}}))
            sys.exit(0)
        if args[1:2] == ["/usage"]:
            who = (token_text() or "x").strip().split()[0]
            print(json.dumps({{
                "status": "SUCCESS",
                "command": {{"name": "usage", "data": {{"groups": [{{
                    "name": "Gemini Models", "description": who,
                    "buckets": [{{"id": "w", "name": "Weekly", "window": "weekly",
                                 "remaining_fraction": 0.5, "reset_time": "2026-12-01T00:00:00Z"}}]}}]}}}},
            }}))
            sys.exit(int(os.environ.get("FAKE_AGY_EXIT", "0")))
    if "--model" in args and os.environ.get("FAKE_AGY_REJECT_MODEL") == args[args.index("--model") + 1]:
        print("fake-agy: model rejected: " + os.environ["FAKE_AGY_REJECT_MODEL"], file=sys.stderr)
        if os.environ.get("FAKE_AGY_STDERR_EXTRA"):
            print(os.environ["FAKE_AGY_STDERR_EXTRA"], file=sys.stderr)
        sys.exit(3)
    if os.environ.get("FAKE_AGY_SCENARIO") and "--model" in args:
        # One step per agy start, in order (the last repeats): stdout lines, an optional log file
        # (agy's own log is where a 429 shows up), stderr text, a hang, an exit code.
        plan = json.loads(Path(os.environ["FAKE_AGY_SCENARIO"]).read_text())
        n = sum(1 for row in open(log) if '"--model"' in row) - 1
        step = plan[min(n, len(plan) - 1)]
        if "--input-format" in args:
            # A real worker reads the user turn before it answers. Without this a fast scripted
            # exit races the client's stdin write: BrokenPipe makes the plugin respawn once (a
            # 19th dispatch instead of 18), so counts depended on machine load.
            sys.stdin.readline()
        for row in step.get("stdout", []):
            print(row, flush=True)
        if step.get("log"):
            logdir = gem / "log"
            logdir.mkdir(parents=True, exist_ok=True)
            (logdir / "cli-fake.log").write_text(step["log"] + "\\n")
        if step.get("stderr"):
            print(step["stderr"], file=sys.stderr, flush=True)
        __import__("time").sleep(step.get("hang", 0))
        sys.exit(step.get("exit", 0))
    if os.environ.get("FAKE_AGY_QUOTA") and "--model" in args:
        # agy retries a 429 internally and says nothing on stdout; the only trace is its log line.
        logdir = gem / "log"
        logdir.mkdir(parents=True, exist_ok=True)
        (logdir / "cli-fake.log").write_text(os.environ["FAKE_AGY_QUOTA"] + "\\n")
        __import__("time").sleep(30)
        sys.exit(1)
    if os.environ.get("FAKE_AGY_HOLD") and "--model" in args:
        __import__("time").sleep(float(os.environ["FAKE_AGY_HOLD"]))  # a one-shot that is still running
        sys.exit(0)
    if os.environ.get("FAKE_AGY_LINGER") and "--input-format" in args:
        sys.stdin.read()  # a worker that stays alive until it is terminated or its stdin closes
        sys.exit(0)
    if os.environ.get("FAKE_AGY_DIE_AFTER_PROMPT") and "--input-format" in args:
        sys.stdin.readline()  # read the prompt, then fail without a result event
        print(os.environ["FAKE_AGY_DIE_AFTER_PROMPT"], file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
    '''
)


@pytest.fixture
def acct_env(tmp_path, monkeypatch):
    """Fake HOME, fake Hermes home, empty ANTIGRAVITY_* env, and a fake agy on PATH."""
    home = tmp_path / "home"
    hermes_home = tmp_path / "hermes"
    home.mkdir()
    hermes_home.mkdir()
    for key in list(os.environ):
        if key.startswith(("ANTIGRAVITY_", "AGY_", "FAKE_AGY_")) or key in (
            "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "DBUS_SESSION_BUS_ADDRESS",
        ):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    agy = tmp_path / "bin" / "agy"
    agy.parent.mkdir()
    agy.write_text(_FAKE_AGY.format(python=sys.executable))
    agy.chmod(agy.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "agy.log"
    monkeypatch.setenv("ANTIGRAVITY_COMMAND", str(agy))
    monkeypatch.setenv("FAKE_AGY_LOG", str(log))

    class Env:
        pass

    env = Env()
    env.tmp = tmp_path
    env.home = home
    env.hermes_home = hermes_home
    env.agy = agy
    env.log = log
    env.accounts_dir = home / ".agy-accounts"

    def agy_calls():
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]

    env.agy_calls = agy_calls
    return env

