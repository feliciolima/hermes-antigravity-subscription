"""PR review round 1: pool-import fail-closed, explicit selection after a removal, and the LOW findings."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import account_auth  # noqa: E402
import accounts  # noqa: E402
import client as client_mod  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(usage, "_cached_usage", None)
    monkeypatch.setattr(usage, "_account_usage_cache", {}, raising=False)


def _args(**kw):
    return types.SimpleNamespace(provider=PROVIDER, **kw)


def _add(*labels):
    for label in labels:
        accounts.register_account(label)


def _hermes(command, **kw):
    from hermes_cli import auth_commands as ac

    getattr(ac, command)(_args(**kw))


def _switch(label):
    _hermes("auth_priority_command", target=label, priority=0)


def _remove(label):
    _hermes("auth_remove_command", target=label)


def _marker():
    path = accounts.selection_marker_path()
    return json.loads(path.read_text()) if path.exists() else None


# --- M1: a missing pool reader must not turn accounts off --------------------------------


def test_a_missing_pool_reader_under_hermes_fails_closed(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    _add("a")
    monkeypatch.delattr(auth_mod, "read_credential_pool")
    with pytest.raises(accounts.AccountPoolError, match="read_credential_pool"):
        accounts.resolve_selected()
    with pytest.raises(accounts.AccountPoolError):
        accounts.list_accounts()


def test_without_hermes_there_are_no_accounts(acct_env, monkeypatch):
    monkeypatch.setitem(sys.modules, "hermes_cli", None)  # `import hermes_cli` raises ImportError
    assert accounts.resolve_selected() is None
    assert accounts.list_accounts() == []


# --- D1: removing the active account never promotes the next row --------------------------


def test_single_account_and_no_registry_are_unchanged(acct_env):
    assert accounts.resolve_selected() is None
    _add("a")
    assert accounts.resolve_selected().label == "a"


def test_removing_the_active_account_does_not_serve_the_next_one(acct_env):
    _add("a", "b")
    assert accounts.resolve_selected().label == "a"
    _remove("a")
    assert accounts.get_active().label == "b"  # Hermes renumbered: b is priority 0
    with pytest.raises(accounts.SelectionRequired) as err:
        accounts.resolve_selected()
    assert err.value.code == "selection_required"
    text = str(err.value)
    assert "b" in text and f"hermes auth refresh {PROVIDER}" in text and "ANTIGRAVITY_ACCOUNT" in text


def test_a_request_is_refused_while_a_selection_is_required(acct_env):
    """The account is resolved per request: a client can be created, but a bare id is not served."""
    _add("a", "b")
    plant_token(accounts.account_config_dir("b"), "b")
    _remove("a")
    client = client_mod.AntigravityClient()
    try:
        with pytest.raises(accounts.SelectionRequired):
            client.chat.completions.create(model="b-flash", messages=[{"role": "user", "content": "hi"}])
        assert [c for c in acct_env.agy_calls() if "--model" in c["argv"]] == []
    finally:
        client.close()


def test_explicit_selection_by_refresh_serves_that_account(acct_env, capsys):
    _add("a", "b")
    _remove("a")
    assert account_auth.auth_handler("refresh", _args(target="b")) is True
    assert "b" in capsys.readouterr().out
    assert accounts.resolve_selected().label == "b"


def test_refresh_refuses_an_unregistered_or_non_active_target(acct_env):
    _add("a", "b", "c")
    _remove("a")  # rows b:0, c:1
    with pytest.raises(SystemExit, match="ghost"):
        account_auth.auth_handler("refresh", _args(target="ghost"))
    with pytest.raises(SystemExit, match=f"hermes auth priority {PROVIDER} c 0"):
        account_auth.auth_handler("refresh", _args(target="c"))
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()
    _switch("c")
    assert account_auth.auth_handler("refresh", _args(target="c")) is True
    assert accounts.resolve_selected().label == "c"


def test_the_session_override_is_an_explicit_selection(acct_env, monkeypatch):
    _add("a", "b")
    _remove("a")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    assert accounts.resolve_selected().label == "b"


def test_an_explicit_priority_switch_still_serves_at_once(acct_env):
    _add("a", "b")
    _switch("b")
    assert accounts.resolve_selected().label == "b"
    assert _marker() == {"selected": "b", "known": ["a", "b"]}
    _remove("b")  # the active one goes: a must not be promoted
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_removing_a_non_active_account_also_requires_a_selection(acct_env):
    _add("a", "b")
    _remove("b")  # a keeps priority 0, but an account is gone
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()
    assert account_auth.auth_handler("refresh", _args(target="a")) is True
    assert accounts.resolve_selected().label == "a"
    assert _marker() == {"selected": "a", "known": ["a"]}


def test_switch_to_b_then_remove_b_does_not_serve_a(acct_env):
    _add("a", "b")
    _switch("b")
    assert accounts.resolve_selected().label == "b"
    _remove("b")
    assert accounts.get_active().label == "a"
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_switch_then_remove_before_any_request_is_still_caught(acct_env):
    _add("a", "b")
    _switch("b")  # no request, status or add runs in between
    _remove("b")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_adding_an_account_keeps_the_selection_and_the_served_account(acct_env):
    _add("a", "b")
    assert accounts.resolve_selected().label == "a"
    _add("c")
    assert accounts.resolve_selected().label == "a"
    assert _marker() == {"selected": "a", "known": ["a", "b", "c"]}


def test_an_account_added_after_the_selection_counts_when_it_is_removed(acct_env):
    _add("a")
    _add("c")  # no request in between
    _remove("c")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_a_priority_switch_does_not_clear_a_pending_removal(acct_env):
    _add("a", "b", "c")
    _remove("c")
    _switch("b")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()
    assert account_auth.auth_handler("refresh", _args(target="b")) is True
    assert accounts.resolve_selected().label == "b"
    assert _marker() == {"selected": "b", "known": ["a", "b"]}


def test_the_session_override_serves_but_leaves_a_pending_removal_pending(acct_env, monkeypatch):
    _add("a", "b")
    _remove("b")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "a")
    assert accounts.resolve_selected().label == "a"
    monkeypatch.delenv("ANTIGRAVITY_ACCOUNT")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_re_adding_the_removed_label_does_not_count_as_a_selection(acct_env):
    _add("a", "b")
    _remove("a")
    _add("a")  # a comes back behind b
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_rows_without_a_marker_require_a_selection(acct_env):
    _add("a", "b")
    accounts.selection_marker_path().unlink()
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_the_marker_holds_a_label_only_atomically_with_mode_0600(acct_env):
    _add("alpha")
    path = accounts.selection_marker_path()
    assert json.loads(path.read_text()) == {"selected": "alpha", "known": ["alpha"]}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    leftovers = [p.name for p in path.parent.iterdir() if p.name.startswith(path.name) and p != path]
    assert leftovers == [path.name + ".lock"] or leftovers == []
    for damaged in ("../../etc\n", "{", '{"selected": "../x", "known": ["alpha"]}',
                    '{"selected": "alpha", "known": ["alpha", "../x"]}', '{"selected": "alpha"}'):
        path.write_text(damaged)  # a damaged marker is not a selection
        with pytest.raises(accounts.SelectionRequired):
            accounts.resolve_selected()


def test_status_says_a_selection_is_required_and_marks_nobody(acct_env, capsys):
    _add("a", "b")
    _remove("a")
    assert account_auth.auth_handler("status", _args()) is True
    out = capsys.readouterr().out
    assert "selection" in out.lower() and f"hermes auth refresh {PROVIDER}" in out
    row = next(ln for ln in out.splitlines() if ln.split() and ln.split()[0] == "b")
    assert "default" not in row


# --- L1: the active marker is what is served -----------------------------------------------


def _stray_row_at_priority_zero():
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    pool = load_pool(PROVIDER)
    pool.add_entry(
        PooledCredential(
            provider=PROVIDER, id="stray1", label="stray", auth_type=AUTH_TYPE_API_KEY,
            priority=0, source="manual", access_token="x",
        )
    )
    _switch("stray")


def test_a_foreign_row_at_priority_zero_means_nothing_is_active_or_served(acct_env, capsys):
    _add("a")
    _stray_row_at_priority_zero()
    with pytest.raises(accounts.NoAccountSelected):
        accounts.get_active()
    with pytest.raises(accounts.NoAccountSelected):
        accounts.resolve_selected()
    account_auth.auth_handler("status", _args())
    out = capsys.readouterr().out
    row = next(ln for ln in out.splitlines() if ln.split() and ln.split()[0] == "a")
    assert "default" not in row and "not an Antigravity account" in out


def test_a_foreign_row_behind_the_accounts_changes_nothing(acct_env):
    _add("a")
    _stray_row_at_priority_zero()
    _switch("a")  # a back at priority 0, the stray row behind it
    assert accounts.get_active().label == "a"
    assert accounts.resolve_selected().label == "a"


# --- L2: labels may not start with '-' -----------------------------------------------------


@pytest.mark.parametrize("label", ["-rf", "-", "--label", "-a"])
def test_labels_starting_with_a_dash_are_rejected(acct_env, label):
    with pytest.raises(accounts.InvalidLabel):
        accounts.validate_label(label)
    with pytest.raises(SystemExit):
        account_auth.auth_handler("add", _args(label=label))
    assert acct_env.agy_calls() == [] and not acct_env.accounts_dir.exists()


def test_a_dash_inside_a_label_is_fine(acct_env):
    assert accounts.validate_label("a-b") == "a-b"


# --- L3: an existing accounts dir is never chmod-ed or followed ----------------------------


def test_a_pre_existing_accounts_dir_keeps_its_mode(acct_env):
    root = acct_env.accounts_dir
    root.mkdir()
    root.chmod(0o755)
    home = accounts.ensure_account_home("a")
    assert stat.S_IMODE(root.stat().st_mode) == 0o755
    assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_a_symlinked_accounts_dir_is_refused(acct_env):
    target = acct_env.tmp / "elsewhere"
    target.mkdir()
    target.chmod(0o755)
    acct_env.accounts_dir.symlink_to(target)
    with pytest.raises(accounts.UnsafeAccountDir, match="symlink"):
        accounts.ensure_account_home("a")
    assert list(target.iterdir()) == [] and stat.S_IMODE(target.stat().st_mode) == 0o755
    with pytest.raises(SystemExit, match="symlink"):
        account_auth.auth_handler("add", _args(label="a"))
    assert acct_env.agy_calls() == []


def test_a_symlinked_account_home_is_refused(acct_env):
    root = acct_env.accounts_dir
    root.mkdir()
    target = acct_env.tmp / "elsewhere"
    target.mkdir()
    (root / "a").symlink_to(target)
    with pytest.raises(accounts.UnsafeAccountDir, match="symlink"):
        accounts.ensure_account_home("a")


def test_a_new_accounts_dir_is_created_private(acct_env):
    accounts.ensure_account_home("a")
    assert stat.S_IMODE(acct_env.accounts_dir.stat().st_mode) == 0o700


# --- L4 ------------------------------------------------------------------------------------


def test_the_unscoped_token_path_helper_is_gone():
    assert not hasattr(client_mod.AntigravityClient, "_resolve_real_token_path")


def test_a_row_that_reached_the_pool_without_the_plugin_is_known_after_one_request(acct_env):
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    _add("a")
    load_pool(PROVIDER).add_entry(
        PooledCredential(
            provider=PROVIDER, id="hand01", label="hand", auth_type=AUTH_TYPE_API_KEY,
            priority=1, source=accounts.ACCOUNT_SOURCE, access_token=accounts.PLACEHOLDER_TOKEN,
        )
    )
    assert accounts.resolve_selected().label == "a"  # joins the known set here
    _remove("hand")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


# --- round 3 -------------------------------------------------------------------------------


def _use_hermes_home(monkeypatch, path):
    path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(path))


# M2: removing the last account must not fall back to the host login


def test_removing_the_last_account_requires_a_selection_not_upstream(acct_env):
    _add("a")
    _remove("a")
    assert accounts.list_accounts() == []
    with pytest.raises(accounts.SelectionRequired, match=f"hermes auth refresh {PROVIDER}"):
        accounts.resolve_selected()
    client = client_mod.AntigravityClient()
    try:
        with pytest.raises(accounts.SelectionRequired):
            client.chat.completions.create(model="gemini-3.8-flash", messages=[{"role": "user", "content": "hi"}])
    finally:
        client.close()


def test_bare_refresh_returns_to_single_account_mode_when_no_account_is_left(acct_env, capsys):
    _add("a")
    _remove("a")
    assert account_auth.auth_handler("refresh", _args(target=None)) is True
    assert "single-account" in capsys.readouterr().out
    assert not accounts.selection_marker_path().exists()
    assert accounts.resolve_selected() is None  # upstream behaviour, chosen explicitly


def test_bare_refresh_never_touches_the_marker_while_accounts_exist(acct_env):
    _add("a", "b")
    _remove("b")
    before = accounts.selection_marker_path().read_text()
    assert account_auth.auth_handler("refresh", _args(target=None)) is True
    assert accounts.selection_marker_path().read_text() == before
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_no_marker_ever_means_upstream_unchanged(acct_env):
    assert not accounts.selection_marker_path().exists()
    assert accounts.resolve_selected() is None
    assert account_auth.auth_handler("refresh", _args(target=None)) is True
    assert accounts.resolve_selected() is None


def test_a_damaged_marker_with_no_accounts_still_fails_closed(acct_env):
    accounts.selection_marker_path().write_text("garbage")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_status_after_the_last_removal_explains_the_way_back(acct_env, capsys):
    _add("a")
    _remove("a")
    account_auth.auth_handler("status", _args())
    out = capsys.readouterr().out
    assert "host default agy login is used" not in out
    assert f"hermes auth refresh {PROVIDER}" in out


def test_adding_an_account_after_the_last_removal_is_a_fresh_choice(acct_env):
    _add("a")
    _remove("a")
    _add("b")
    assert accounts.resolve_selected().label == "b"


def test_the_session_override_is_unknown_when_no_account_is_left(acct_env, monkeypatch):
    _add("a")
    _remove("a")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "a")
    with pytest.raises(accounts.UnknownAccount):
        accounts.resolve_selected()


# S1: one marker per Hermes home


def test_the_marker_lives_in_the_hermes_home(acct_env):
    _add("a")
    assert accounts.selection_marker_path().parent == acct_env.hermes_home


def test_profiles_do_not_break_each_other(acct_env, monkeypatch):
    p1, p2 = acct_env.tmp / "p1", acct_env.tmp / "p2"
    _use_hermes_home(monkeypatch, p1)
    _add("a")
    _use_hermes_home(monkeypatch, p2)
    _add("a", "b")
    assert accounts.resolve_selected().label == "a"  # p2 rewrites only its own marker
    _use_hermes_home(monkeypatch, p1)
    assert accounts.resolve_selected().label == "a"  # p1 is untouched, no SelectionRequired
    assert _marker() == {"selected": "a", "known": ["a"]}
    _use_hermes_home(monkeypatch, p2)
    assert _marker() == {"selected": "a", "known": ["a", "b"]}


def test_a_choice_in_one_profile_never_vouches_for_another(acct_env, monkeypatch):
    p1, p2 = acct_env.tmp / "p1", acct_env.tmp / "p2"
    _use_hermes_home(monkeypatch, p1)
    _add("a")
    _use_hermes_home(monkeypatch, p2)
    _add("a", "b")
    _use_hermes_home(monkeypatch, p1)
    account_auth.auth_handler("refresh", _args(target="a"))  # a choice in p1
    _use_hermes_home(monkeypatch, p2)
    _remove("b")
    with pytest.raises(accounts.SelectionRequired):  # p2's own marker still knew b
        accounts.resolve_selected()


def test_a_profile_with_no_accounts_and_no_marker_stays_upstream(acct_env, monkeypatch):
    _add("a", "b")  # the default home's pool and marker
    _use_hermes_home(monkeypatch, acct_env.tmp / "p3")
    assert accounts.resolve_selected() is None  # nothing registered here, no marker here


# L5: the marker is read, modified and written under a lock


def _blocks_until_released(action):
    done = threading.Event()
    errors = []

    def run():
        try:
            action()
        except BaseException as exc:  # reported below
            errors.append(exc)
        finally:
            done.set()

    with accounts._marker_lock():
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert not done.wait(0.4), "the writer did not wait for the lock"
    assert done.wait(5), "the writer never finished after the lock was released"
    thread.join()
    assert errors == []


def test_confirm_selected_waits_for_the_lock(acct_env):
    _add("a")
    _blocks_until_released(lambda: accounts.confirm_selected("a"))


def test_registering_an_account_waits_for_the_lock(acct_env):
    _add("a")
    _blocks_until_released(lambda: accounts.register_account("b"))
    assert _marker() == {"selected": "a", "known": ["a", "b"]}


def test_the_resolution_rewrite_waits_for_the_lock(acct_env):
    _add("a", "b")
    _switch("b")  # the marker is now stale: the next resolution rewrites it
    _blocks_until_released(lambda: accounts.resolve_selected())
    assert _marker()["selected"] == "b"


def test_a_writer_that_waited_uses_the_pool_as_it_is_after_the_wait(acct_env):
    """The pool is read inside the lock, so a label added while the writer waited is not dropped."""
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    _add("a")
    done = threading.Event()

    def writer():
        accounts.confirm_selected("a")
        done.set()

    with accounts._marker_lock():
        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        assert not done.wait(0.3)
        load_pool(PROVIDER).add_entry(
            PooledCredential(
                provider=PROVIDER, id="late01", label="late", auth_type=AUTH_TYPE_API_KEY,
                priority=1, source=accounts.ACCOUNT_SOURCE, access_token=accounts.PLACEHOLDER_TOKEN,
            )
        )
    assert done.wait(5)
    thread.join()
    assert _marker() == {"selected": "a", "known": ["a", "late"]}
    _remove("late")
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


# L6: "known" must be a list


@pytest.mark.parametrize(
    "damaged",
    ['{"selected": "a", "known": "a"}', '{"selected": "a", "known": {"a": 1}}',
     '{"selected": ["a"], "known": ["a"]}', '{"selected": "a", "known": null}'],
)
def test_a_known_that_is_not_a_list_fails_closed(acct_env, damaged):
    _add("a")
    accounts.selection_marker_path().write_text(damaged)
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


# L7: a marker path that cannot be written is a typed error, not a traceback


def test_refresh_reports_an_unwritable_marker_as_a_clear_error(acct_env):
    _add("a")
    path = accounts.selection_marker_path()
    path.unlink()
    path.mkdir()  # a directory where the file belongs
    with pytest.raises(accounts.SelectionStateError):
        accounts.confirm_selected("a")
    with pytest.raises(SystemExit, match="selection"):
        account_auth.auth_handler("refresh", _args(target="a"))
    with pytest.raises(accounts.SelectionRequired):  # the request path still fails closed
        accounts.resolve_selected()
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


# L8: the marker is never read through a symlink and is always written 0600


def test_a_symlinked_marker_is_not_a_selection_even_with_valid_content(acct_env):
    _add("a")
    real = acct_env.tmp / "elsewhere.json"
    real.write_text(accounts.selection_marker_path().read_text())
    accounts.selection_marker_path().unlink()
    accounts.selection_marker_path().symlink_to(real)
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_every_marker_write_is_mode_0600_whatever_the_umask(acct_env):
    old = os.umask(0)
    try:
        _add("a")
        assert stat.S_IMODE(accounts.selection_marker_path().stat().st_mode) == 0o600
        _add("b")
        assert stat.S_IMODE(accounts.selection_marker_path().stat().st_mode) == 0o600
        _switch("b")
        accounts.resolve_selected()  # rewrite
        assert stat.S_IMODE(accounts.selection_marker_path().stat().st_mode) == 0o600
        account_auth.auth_handler("refresh", _args(target="b"))
        assert stat.S_IMODE(accounts.selection_marker_path().stat().st_mode) == 0o600
    finally:
        os.umask(old)


def test_registering_reads_the_marker_inside_the_lock(acct_env):
    """A writer that waited merges with what the previous writer left, instead of overwriting it."""
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    _add("a")
    done = threading.Event()

    def writer():
        accounts.register_account("b")
        done.set()

    with accounts._marker_lock():
        thread = threading.Thread(target=writer, daemon=True)
        thread.start()
        assert not done.wait(0.3)
        load_pool(PROVIDER).add_entry(  # another writer finished first: a new row and its marker entry
            PooledCredential(
                provider=PROVIDER, id="late02", label="late", auth_type=AUTH_TYPE_API_KEY,
                priority=1, source=accounts.ACCOUNT_SOURCE, access_token=accounts.PLACEHOLDER_TOKEN,
            )
        )
        accounts._write_marker("a", {"a", "late"})
    assert done.wait(5)
    thread.join()
    assert _marker() == {"selected": "a", "known": ["a", "b", "late"]}


# L9: a writer needs the lock (a reader may go without)


def test_writers_fail_with_a_typed_error_when_the_lock_cannot_be_opened(acct_env):
    _add("a", "b")
    plant_token(accounts.account_config_dir("c"), "c")  # signed in already: add skips agy
    lock = accounts.selection_marker_path().with_suffix(".lock")
    lock.unlink()
    lock.mkdir()  # a directory where the lock file belongs
    before = accounts.selection_marker_path().read_text()
    with pytest.raises(accounts.SelectionStateError):
        accounts.confirm_selected("a")
    with pytest.raises(SystemExit, match="Cannot lock the Antigravity selection file"):  # refresh words it for the CLI
        account_auth.auth_handler("refresh", _args(target="a"))
    with pytest.raises(accounts.SelectionStateError):  # add lets the typed error through; Hermes prints it
        account_auth.auth_handler("add", _args(label="c"))
    with pytest.raises(accounts.SelectionStateError):
        accounts.reset_selection()
    assert [a.label for a in accounts.list_accounts()] == ["a", "b"]  # nothing was registered
    assert accounts.selection_marker_path().read_text() == before
    assert accounts.resolve_selected().label == "a"  # a reader still goes without the lock
