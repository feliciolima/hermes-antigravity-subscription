"""GATE (plan item 4): every agy spawn takes HOME, token dir and env from the account of the request behind it.

The account of a request is a function of its model id. Rows are named `<label>-flash` by the fake agy
(it derives the catalog from the token file), so the model of each request also names the token its
spawn must see: that makes the invariant checkable whatever order or interleaving the spawns happen in.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
from acct_support import plant_token, reset_plugin_caches  # noqa: E402
from client import AntigravityClient  # noqa: E402

MESSAGES = [{"role": "user", "content": "reply OK"}]


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)


@pytest.fixture
def made():
    clients = []
    yield clients
    for c in clients:
        c.close()


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _client(made):
    c = AntigravityClient()
    made.append(c)
    return c


def _ask(client, label):
    """One request for the account `label`; the fake agy exits at once, so the call itself may fail."""
    try:
        client.chat.completions.create(model=f"{label}-flash@{label}", messages=MESSAGES)
    except (RuntimeError, OSError):
        pass


def _spawns(env):
    return [c for c in env.agy_calls() if c["argv"][:1] in (["--input-format"], ["--output-format"]) or "--model" in c["argv"]]


def _wanted(call):
    """The account the request behind this spawn named (from its --model argument)."""
    argv = call["argv"]
    return argv[argv.index("--model") + 1].split("-")[0]


def _assert_isolated(env, clients):
    homes = {str(c._cwd) + os.sep + "home" for c in clients}
    spawns = _spawns(env)
    assert spawns, "no agy spawn was observed"
    for call in spawns:
        assert call["TOKEN"] == _wanted(call), call  # the token in this spawn's HOME is the requested account's
        assert call["HOME"] in homes and call["HOME"] != str(env.home)  # a client's isolated HOME, never the real one
        assert call["SSH_CONNECTION"] and call["DBUS"] is None and call["AUTO_UPDATE_OFF"] == "true"


def test_two_clients_two_accounts_never_cross(acct_env, made):
    _signed_in("a", "b")
    one, two = _client(made), _client(made)
    _ask(one, "a")
    _ask(two, "b")
    _ask(one, "a")
    _ask(two, "b")
    _assert_isolated(acct_env, made)
    assert {_wanted(c) for c in _spawns(acct_env)} == {"a", "b"}


def test_one_client_switching_accounts_in_sequence_rebinds_and_never_reuses_a_worker(acct_env, made):
    _signed_in("a", "b")
    c = _client(made)
    _ask(c, "a")
    worker_a = c._worker_proc
    _ask(c, "b")
    if worker_a is not None:
        assert worker_a.poll() is not None  # the worker of a never serves b: it was terminated
    assert c._account.label == "b"
    _ask(c, "a")
    assert c._account.label == "a"
    _assert_isolated(acct_env, made)
    assert [_wanted(x) for x in _spawns(acct_env)][-3:] == ["a", "b", "a"]


def test_the_isolated_home_of_the_old_account_is_gone_after_a_rebind(acct_env, made):
    _signed_in("a", "b")
    c = _client(made)
    _ask(c, "a")
    marker_dir = c._isolated_gemini_dir / "conversations"
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / "a-chat.db").write_text("history of a")
    _ask(c, "b")
    assert not (c._isolated_gemini_dir / "conversations" / "a-chat.db").exists()  # no state of a is left for b
    links = [p for p in c._isolated_gemini_dir.iterdir() if p.is_symlink()]
    assert len(links) == 1 and links[0].resolve() == accounts.token_path(accounts.Account("b")).resolve()


def test_a_bare_id_follows_the_default_account_at_request_time(acct_env, made):
    from hermes_cli import auth_commands as ac
    import types

    _signed_in("a", "b")
    c = _client(made)
    try:
        c.chat.completions.create(model="a-flash", messages=MESSAGES)
    except (RuntimeError, OSError):
        pass
    assert c._account.label == "a"
    ac.auth_priority_command(types.SimpleNamespace(provider=accounts.PROVIDER_NAME, target="b", priority=0))
    try:
        c.chat.completions.create(model="b-flash", messages=MESSAGES)
    except (RuntimeError, OSError):
        pass
    assert c._account.label == "b"  # bound per request, no longer once at creation
    _assert_isolated(acct_env, made)


def test_concurrent_clients_never_cross(acct_env, made):
    _signed_in("a", "b", "c")
    clients = [_client(made) for _ in range(6)]
    labels = ["a", "b", "c", "a", "b", "c"]
    threads = [threading.Thread(target=_ask, args=(c, label)) for c, label in zip(clients, labels)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    _assert_isolated(acct_env, made)
    assert {_wanted(c) for c in _spawns(acct_env)} == {"a", "b", "c"}


def test_concurrent_requests_for_different_accounts_on_one_client_serve_the_right_account_or_fail_closed(acct_env, made):
    _signed_in("a", "b")
    c = _client(made)
    errors = []

    def ask(label):
        try:
            c.chat.completions.create(model=f"{label}-flash@{label}", messages=MESSAGES)
        except (RuntimeError, OSError) as exc:
            errors.append((label, str(exc)))

    threads = [threading.Thread(target=ask, args=(label,)) for label in ["a", "b"] * 4]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    # every spawn that did happen used the token of the request behind it; the rest failed closed
    _assert_isolated(acct_env, made)


def test_a_request_for_an_unusable_account_spawns_nothing_and_serves_nobody(acct_env, made):
    _signed_in("a")
    accounts.register_account("fresh")  # no sign-in
    c = _client(made)
    for model in ("a-flash@fresh", "a-flash@ghost", "a-flash@../x"):
        with pytest.raises(Exception) as err:
            c.chat.completions.create(model=model, messages=MESSAGES)
        assert not isinstance(err.value, BrokenPipeError)
    assert [x for x in _spawns(acct_env) if "--model" in x["argv"]] == []


def test_an_account_id_is_served_while_a_removal_is_pending_but_a_bare_id_is_not(acct_env, made):
    from hermes_cli import auth_commands as ac
    import types

    _signed_in("a", "b", "c")
    ac.auth_remove_command(types.SimpleNamespace(provider=accounts.PROVIDER_NAME, target="c"))
    c = _client(made)  # creating a client no longer raises: the account is resolved per request
    _ask(c, "b")
    assert c._account.label == "b" and _wanted(_spawns(acct_env)[-1]) == "b"
    with pytest.raises(accounts.SelectionRequired):
        c.chat.completions.create(model="a-flash", messages=MESSAGES)


def test_the_request_does_not_move_priority_or_write_the_marker(acct_env, made):
    from hermes_cli.auth import read_credential_pool

    _signed_in("a", "b")
    order = [r["label"] for r in read_credential_pool(accounts.PROVIDER_NAME)]
    marker = accounts.selection_marker_path().read_bytes()
    c = _client(made)
    _ask(c, "b")
    assert [r["label"] for r in read_credential_pool(accounts.PROVIDER_NAME)] == order
    assert accounts.selection_marker_path().read_bytes() == marker


# --- the same model id on two accounts: the cross-account hazard of reusing a worker ---------------


def _ask_model(client, model):
    try:
        client.chat.completions.create(model=model, messages=MESSAGES)
    except (RuntimeError, OSError):
        pass


def test_the_same_model_on_two_accounts_never_reuses_the_first_accounts_worker(acct_env, made):
    """`gemini-3.8-flash@a` then `gemini-3.8-flash@b`: same model and effort, so only the account tells them apart."""
    _signed_in("a", "b")
    c = _client(made)
    _ask_model(c, "gemini-3.8-flash@a")
    first = c._worker_proc
    _ask_model(c, "gemini-3.8-flash@b")
    if first is not None:
        assert first.poll() is not None  # a's worker is gone, it never answers for b
    spawns = [x for x in acct_env.agy_calls() if "--model" in x["argv"]]
    assert [x["TOKEN"] for x in spawns] == ["a", "b"]
    assert len({x["HOME"] for x in spawns}) == 1  # the same HOME path, recreated: no state of a survived (checked above)


def test_a_spawn_refuses_when_the_binding_changed_after_the_request_resolved_its_account(acct_env, made):
    _signed_in("a", "b")
    c = _client(made)
    c._request_state.key = "a"  # this thread's request resolved account a...
    c._ensure_bound(accounts.Account("b"), have_worker_lock=True)  # ...and the client was rebound to b meanwhile
    with pytest.raises(RuntimeError, match="binding changed"):
        c._get_or_spawn_worker("gemini-3.8-flash", None)
    with pytest.raises(RuntimeError, match="binding changed"):
        c._run_oneshot_completion(model="gemini-3.8-flash", effort=None, messages=MESSAGES, timeout=5,
                                  tools=None, tool_choice=None, stream=False)
    assert [x for x in acct_env.agy_calls() if "--model" in x["argv"]] == []


def test_a_busy_client_refuses_a_request_for_another_account_and_changes_nothing(acct_env, made):
    _signed_in("a", "b")
    c = _client(made)
    _ask(c, "a")
    assert c._account.label == "a"
    spawns_before = len([x for x in acct_env.agy_calls() if "--model" in x["argv"]])
    assert c._worker_lock.acquire(blocking=False)  # a turn of account a is in flight
    try:
        with pytest.raises(RuntimeError, match="busy"):
            c.chat.completions.create(model="b-flash@b", messages=MESSAGES)
    finally:
        c._worker_lock.release()
    assert c._account.label == "a"  # nothing was rebound
    assert len([x for x in acct_env.agy_calls() if "--model" in x["argv"]]) == spawns_before


def test_a_client_without_a_usable_default_starts_unbound_and_serves_a_named_account(acct_env, made):
    from hermes_cli import auth_commands as ac
    import types

    _signed_in("a", "b", "c")
    ac.auth_remove_command(types.SimpleNamespace(provider=accounts.PROVIDER_NAME, target="c"))  # selection required
    c = _client(made)
    assert c._account is None and c._binding_key() is not None
    with pytest.raises(RuntimeError, match="no account bound"):
        c._get_or_spawn_worker("gemini-3.8-flash", None)  # nothing can start from an unbound client
    assert not list((c._isolated_gemini_dir).glob("*token*"))  # and its HOME holds no token at all
    _ask(c, "b")
    assert c._account.label == "b"


def _wait_for_spawns(env, count):
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:  # the fake logs when its interpreter has started, a moment after Popen
        spawns = [x for x in env.agy_calls() if "--model" in x["argv"]]
        if len(spawns) >= count:
            return spawns
        time.sleep(0.05)
    return [x for x in env.agy_calls() if "--model" in x["argv"]]


def test_a_live_worker_of_one_account_is_terminated_when_the_client_moves_to_another(acct_env, made, monkeypatch):
    """With a worker that really stays alive (as agy's does), same model and effort on another account."""
    monkeypatch.setenv("FAKE_AGY_LINGER", "1")
    _signed_in("a", "b")
    c = _client(made)
    first = c._get_or_spawn_worker("gemini-3.8-flash", None)
    assert first.poll() is None
    _wait_for_spawns(acct_env, 1)
    with c._worker_lock:
        c._ensure_bound(accounts.Account("b"), have_worker_lock=True)
    assert first.wait(timeout=10) is not None and c._worker_proc is None  # a's worker is gone
    second = c._get_or_spawn_worker("gemini-3.8-flash", None)
    assert second.pid != first.pid
    spawns = _wait_for_spawns(acct_env, 2)
    second.terminate()
    assert [x["TOKEN"] for x in spawns] == ["a", "b"], acct_env.agy_calls()


# --- review T1: a one-shot of account A in flight must keep A's HOME until it ends ----------------------


def test_a_request_for_another_account_fails_closed_while_a_one_shot_of_the_first_is_still_running(acct_env, made, monkeypatch):
    """The rebind recreates the isolated HOME at the same path, so rebinding under a live A process would leave it
    running in a HOME that holds B's token link: a process of A serving B. The client must refuse instead."""
    monkeypatch.setenv("FAKE_AGY_HOLD", "30")
    _signed_in("a", "b")
    c = _client(made)
    assert c._account.label == "a"
    stream = c._run_oneshot_completion(
        model="gemini-3.8-flash", effort=None, messages=MESSAGES, timeout=60, tools=None, tool_choice=None, stream=True
    )
    assert _wait_for_spawns(acct_env, 1)
    running = c._active_processes - {c._worker_proc}
    assert len(running) == 1
    (proc_a,) = running
    a_token = accounts.token_path(accounts.Account("a")).resolve()
    with pytest.raises(RuntimeError, match="busy"):
        c.chat.completions.create(model="gemini-3.8-flash@b", messages=MESSAGES)
    # nothing moved: still bound to a, a's process alive, its HOME still holds a's token link, no process for b
    assert c._account.label == "a" and proc_a.poll() is None
    links = [p for p in c._isolated_gemini_dir.iterdir() if p.is_symlink()]
    assert len(links) == 1 and links[0].resolve() == a_token
    assert [x["TOKEN"] for x in acct_env.agy_calls() if "--model" in x["argv"]] == ["a"]
    del stream


# --- review T2: a malformed account id is an error, never served by the default account ---------------------


@pytest.mark.parametrize("model", ["gemini-3.8-flash@", "@a", "a-flash@a@b", "a-flash@../x", "a-flash@.", "a-flash@a b"])
def test_a_malformed_account_id_is_never_served_by_the_default_account(acct_env, made, model):
    _signed_in("a", "b")
    with pytest.raises(accounts.InvalidModelAccount):
        accounts.resolve_request(model)
    c = _client(made)
    with pytest.raises(accounts.InvalidModelAccount) as err:
        c.chat.completions.create(model=model, messages=MESSAGES)
    assert "unknown model" in str(err.value).lower()
    assert [x for x in acct_env.agy_calls() if "--model" in x["argv"]] == []  # 0 spawns, not even for the default
    assert c._account.label == "a" and c._worker_proc is None  # and the client did not move
