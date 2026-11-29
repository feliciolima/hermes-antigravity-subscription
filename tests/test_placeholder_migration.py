"""Distinct, non-secret placeholder token per account row (so the desktop picker counts every account).

Core identifies a pool row by sha256 of its token (agent/account_usage_cache.py `_identity_id_for`), so
rows that share one placeholder collapse into one account. These tests are the GATE for changing a
placeholder: they run the real core paths (load_pool, hermes auth list/priority/remove, pool select,
the picker's `_apply_usage`) over rows written by core's own writer and prove that none of them merges,
drops, reorders or rewrites a row, and that the migration changes the account tokens and nothing else.
"""

from __future__ import annotations

import copy
import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import models  # noqa: E402
import usage  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402

LEGACY = PROVIDER  # the shared placeholder every row carried before


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)
    import agent.account_usage_cache as cache

    monkeypatch.setattr(cache, "_snapshots", {})
    monkeypatch.setattr(cache, "_started", {})
    # The picker's background refresh would spawn agy threads; the tests call the fetch themselves.
    monkeypatch.setattr(cache, "refresh_account_usage_entries_async", lambda requests: [])
    monkeypatch.setattr(cache, "refresh_account_usage_async", lambda wanted: [])


def _raw_rows():
    from hermes_cli.auth import read_credential_pool

    return copy.deepcopy(read_credential_pool(PROVIDER))


def _write_rows(rows):
    from hermes_cli.auth import write_credential_pool

    write_credential_pool(PROVIDER, rows)


def _auth_json_bytes():
    from hermes_cli.auth import _auth_file_path

    return Path(_auth_file_path()).read_bytes()


def _legacy_pool(*labels, stray=False):
    """Rows exactly as the previous release wrote them: one shared placeholder token."""
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential

    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)
    rows = _raw_rows()
    for row in rows:
        row["access_token"] = LEGACY
    if stray:
        rows.append(
            PooledCredential(
                provider=PROVIDER, id="stray1", label="stray", auth_type=AUTH_TYPE_API_KEY,
                priority=len(rows), source="manual", access_token=LEGACY,  # same token on purpose
            ).to_dict()
        )
    _write_rows(rows)
    return rows


def _shape(rows):
    """Everything about the rows except the account tokens: order, ids, labels, priorities, the rest."""
    return [{k: v for k, v in row.items() if k != "access_token"} for row in rows]


def _picker_accounts():
    from hermes_cli.inventory import _apply_usage

    rows = [{"slug": PROVIDER, "authenticated": True}]
    _apply_usage(rows)
    return (rows[0].get("usage") or {}).get("accounts")


def _core_op(name, **kw):
    from hermes_cli import auth_commands as ac

    getattr(ac, name)(types.SimpleNamespace(provider=PROVIDER, **kw))


# --- b1 reproduced, then fixed -------------------------------------------------------------


def test_gate_before_the_migration_core_counts_a_single_account(acct_env):
    _legacy_pool("a", "b", "c")
    shown = _picker_accounts()
    assert shown is None or len(shown) == 1  # core dedupes rows that share a token: the desktop's "1 account"


def test_gate_after_the_migration_core_counts_every_account(acct_env):
    _legacy_pool("a", "b", "c")
    assert accounts.migrate_placeholders() == 3
    shown = _picker_accounts()
    assert [a["label"] for a in shown] == ["a", "b", "c"]
    assert len({a["id"] for a in shown}) == 3


def test_new_accounts_get_their_own_placeholder_from_the_start(acct_env):
    for label in ("a", "b"):
        accounts.register_account(label)
    tokens = {r["label"]: r["access_token"] for r in _raw_rows()}
    assert tokens == {"a": f"{PROVIDER}:a", "b": f"{PROVIDER}:b"}
    assert accounts.migrate_placeholders() == 0
    assert len({a["id"] for a in _picker_accounts()}) == 2


def test_a_new_row_has_its_own_placeholder_even_when_the_migration_cannot_run(acct_env, monkeypatch):
    def cannot(*_a, **_k):
        raise accounts.MigrationError("no")

    monkeypatch.setattr(accounts, "_migrate_locked", cannot)
    accounts.register_account("a")
    accounts.register_account("b")
    assert {r["label"]: r["access_token"] for r in _raw_rows()} == {"a": f"{PROVIDER}:a", "b": f"{PROVIDER}:b"}


def test_the_placeholder_is_not_a_secret_and_maps_back_to_its_label():
    assert accounts.placeholder_for("work.1") == f"{PROVIDER}:work.1"
    assert accounts.label_for_placeholder(f"{PROVIDER}:work.1") == "work.1"
    for other in (None, "", PROVIDER, f"{PROVIDER}:", f"{PROVIDER}:../x", f"{PROVIDER}:-x", "sk-live-123", 7):
        assert accounts.label_for_placeholder(other) is None


# --- the gate: the migration changes the tokens and nothing else ---------------------------


def test_gate_migration_changes_only_the_account_tokens(acct_env):
    before = _legacy_pool("a", "b", "c", stray=True)
    assert accounts.migrate_placeholders() == 3
    after = _raw_rows()
    assert _shape(after) == _shape(before)  # same ids, order, labels, priorities, sources, extras
    assert {r["label"]: r["access_token"] for r in after if r["source"] == accounts.ACCOUNT_SOURCE} == {
        label: f"{PROVIDER}:{label}" for label in "abc"
    }
    stray = next(r for r in after if r["id"] == "stray1")
    assert stray == next(r for r in before if r["id"] == "stray1")  # a non-account row is never touched


def test_gate_the_marker_priority_and_served_account_survive_the_migration(acct_env):
    _legacy_pool("a", "b", "c")
    marker_before = accounts.selection_marker_path().read_bytes()
    _core_op("auth_priority_command", target="b", priority=0)
    order_before = [r["label"] for r in _raw_rows()]
    assert accounts.migrate_placeholders() == 3
    assert accounts.selection_marker_path().read_bytes() == marker_before  # the migration never touches it
    assert [r["label"] for r in _raw_rows()] == order_before == ["b", "a", "c"]
    assert accounts.resolve_selected().label == "b"  # the explicit switch is honoured, no SelectionRequired
    assert accounts.migrate_placeholders() == 0


def test_gate_no_core_path_merges_drops_reorders_or_rewrites_rows_afterwards(acct_env, capsys):
    from agent.credential_pool import load_pool

    _legacy_pool("a", "b", "c", stray=True)
    accounts.migrate_placeholders()
    baseline = _raw_rows()

    pool = load_pool(PROVIDER)  # reads, seeds, normalises and persists if anything changed
    assert _raw_rows() == baseline
    assert [e.runtime_api_key for e in pool.entries()] == [r["access_token"] for r in baseline]

    _core_op("auth_list_command")
    capsys.readouterr()
    assert _raw_rows() == baseline

    pool.select()  # rotation machinery may stamp statuses, never tokens or order
    assert [(r["id"], r["label"], r["access_token"]) for r in _raw_rows()] == [
        (r["id"], r["label"], r["access_token"]) for r in baseline
    ]

    _picker_accounts()
    assert _raw_rows() == baseline

    _core_op("auth_priority_command", target="c", priority=0)
    moved = _raw_rows()
    assert [r["label"] for r in moved][0] == "c" and sorted(r["label"] for r in moved) == sorted(r["label"] for r in baseline)
    assert {r["id"]: r["access_token"] for r in moved} == {r["id"]: r["access_token"] for r in baseline}

    _core_op("auth_remove_command", target="a")
    left = _raw_rows()
    assert sorted(r["label"] for r in left) == ["b", "c", "stray"]
    assert {r["id"]: r["access_token"] for r in left} == {
        r["id"]: r["access_token"] for r in baseline if r["label"] != "a"
    }
    assert [r["priority"] for r in left] == list(range(len(left)))  # core renumbers, as it always did


def test_migration_is_idempotent_and_leaves_the_store_untouched_when_done(acct_env):
    _legacy_pool("a", "b")
    assert accounts.migrate_placeholders() == 2
    done = _auth_json_bytes()
    assert accounts.migrate_placeholders() == 0
    assert _auth_json_bytes() == done


def test_a_non_account_row_is_never_migrated_even_if_it_looks_like_one(acct_env):
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential

    accounts.register_account("a")
    rows = _raw_rows()
    rows.append(
        PooledCredential(
            provider=PROVIDER, id="oth1", label="a2", auth_type=AUTH_TYPE_API_KEY, priority=1,
            source="env:SOMETHING", access_token=LEGACY,
        ).to_dict()
    )
    _write_rows(rows)
    before = _raw_rows()
    assert accounts.migrate_placeholders() == 0
    assert _raw_rows() == before


def test_an_account_row_with_an_unusable_label_is_left_alone(acct_env):
    accounts.register_account("a")
    rows = _raw_rows()
    rows[0]["label"] = "../x"
    rows[0]["access_token"] = LEGACY
    _write_rows(rows)
    before = _raw_rows()
    assert accounts.migrate_placeholders() == 0
    assert _raw_rows() == before


# --- fail closed ---------------------------------------------------------------------------


def test_a_failing_write_changes_nothing_and_raises_a_typed_error(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    _legacy_pool("a", "b")
    before = _auth_json_bytes()

    def boom(*_a, **_k):
        raise OSError("disk on fire")

    monkeypatch.setattr(auth_mod, "write_credential_pool", boom)
    with pytest.raises(accounts.MigrationError) as err:
        accounts.migrate_placeholders()
    assert err.value.code == "placeholder_migration_failed"
    assert _auth_json_bytes() == before
    assert accounts.resolve_selected().label == "a"  # the service keeps its current behaviour


def test_a_write_that_does_not_read_back_as_planned_is_rolled_back(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    _legacy_pool("a", "b")
    before = _auth_json_bytes()
    real = auth_mod.write_credential_pool
    calls = []

    def sloppy(provider, entries, **kw):
        calls.append(entries)
        if len(calls) == 1:  # the migration's own write lands with a row reordered
            entries = list(reversed(entries))
        return real(provider, entries, **kw)

    monkeypatch.setattr(auth_mod, "write_credential_pool", sloppy)
    with pytest.raises(accounts.MigrationError, match="rolled back"):
        accounts.migrate_placeholders()
    assert [r["label"] for r in _raw_rows()] == ["a", "b"]
    assert {r["access_token"] for r in _raw_rows()} == {LEGACY}
    assert len(calls) == 2  # the write and the restore


def test_rows_borrowed_from_the_global_root_are_not_copied_into_a_profile(acct_env, monkeypatch):
    """A profile with no rows of its own reads the global ones; writing them would fork them into the profile.

    A real layout: <root>/.hermes holds the rows, <root>/.hermes/profiles/p1 is the profile that reads them.
    """
    from hermes_cli.auth import read_credential_pool

    root = acct_env.tmp / "alt" / ".hermes"
    profile = root / "profiles" / "p1"
    profile.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(root))
    _legacy_pool("a", "b")
    root_store = _auth_json_bytes()

    monkeypatch.setenv("HERMES_HOME", str(profile))
    assert len(read_credential_pool(PROVIDER)) == 2  # the fallback is really in effect
    assert accounts.migrate_placeholders() == 0
    assert not (profile / "auth.json").exists()  # nothing was written into the profile
    monkeypatch.setenv("HERMES_HOME", str(root))
    assert _auth_json_bytes() == root_store  # nor into the root

    assert accounts.migrate_placeholders() == 2  # the home that owns the rows does migrate them


def test_resolution_migrates_once_and_survives_a_migration_failure(acct_env, monkeypatch, caplog):
    _legacy_pool("a", "b")
    assert accounts.resolve_selected().label == "a"
    assert {r["access_token"] for r in _raw_rows()} == {f"{PROVIDER}:a", f"{PROVIDER}:b"}  # done on first use

    rows = _raw_rows()
    for row in rows:
        row["access_token"] = LEGACY  # legacy again, and now a migration that cannot run
    _write_rows(rows)

    def cannot(*_a, **_k):
        raise accounts.MigrationError("no")

    monkeypatch.setattr(accounts, "_migrate_locked", cannot)
    with caplog.at_level("WARNING"):
        assert accounts.resolve_selected().label == "a"  # still served
    assert any("placeholder" in rec.message.lower() for rec in caplog.records)


# --- the migration is one transaction with core's own pool writers ---------------------------
#
# ZEUS's probes on the live shape: a core CLI action that lands between the plugin's read and its
# write was undone by the write (a removed account came back and was served; a priority switch was
# reverted). The migration now holds core's auth-store lock from the read to the end of the rollback.


def _live_shape():
    _legacy_pool("felicioht4", "feliciorlima", "felicioht2")
    # felicioht4 first, as on floki: the first account added is priority 0, the others follow in order.
    assert [r["label"] for r in _raw_rows()] == ["felicioht4", "feliciorlima", "felicioht2"]


def _race(monkeypatch, core_command, **kw):
    """Run a core CLI command in another thread just before the plugin writes; return how it ended up."""
    import threading

    import hermes_cli.auth as auth_mod

    real = auth_mod.write_credential_pool
    outcome = {}

    def racing(provider, entries, **kwargs):
        if "thread" not in outcome:
            thread = threading.Thread(target=lambda: _core_op(core_command, **kw), daemon=True)
            outcome["thread"] = thread
            thread.start()
            thread.join(timeout=1.0)
            outcome["finished_during_write"] = not thread.is_alive()
        return real(provider, entries, **kwargs)

    monkeypatch.setattr(auth_mod, "write_credential_pool", racing)
    return outcome


def test_a_concurrent_remove_is_not_undone_by_the_migration(acct_env, monkeypatch):
    _live_shape()
    outcome = _race(monkeypatch, "auth_remove_command", target="felicioht4")  # the active account
    assert accounts.migrate_placeholders() in (2, 3)
    outcome["thread"].join(timeout=10)
    assert not outcome["finished_during_write"]  # core had to wait for the migration's transaction
    assert [r["label"] for r in _raw_rows()] == ["feliciorlima", "felicioht2"]  # felicioht4 stayed removed
    assert {r["access_token"] for r in _raw_rows()} == {f"{PROVIDER}:feliciorlima", f"{PROVIDER}:felicioht2"}
    # ...and nobody is served without a choice: the removal is pending, as for any removal.
    with pytest.raises(accounts.SelectionRequired):
        accounts.resolve_selected()


def test_a_concurrent_priority_switch_is_not_reverted_by_the_migration(acct_env, monkeypatch):
    _live_shape()
    outcome = _race(monkeypatch, "auth_priority_command", target="felicioht2", priority=0)
    assert accounts.migrate_placeholders() == 3
    outcome["thread"].join(timeout=10)
    assert not outcome["finished_during_write"]
    assert [r["label"] for r in _raw_rows()] == ["felicioht2", "felicioht4", "feliciorlima"]
    assert {r["access_token"] for r in _raw_rows()} == {f"{PROVIDER}:{label}" for label in ("felicioht4", "feliciorlima", "felicioht2")}
    assert accounts.resolve_selected().label == "felicioht2"  # the user's switch is what is served


def test_the_migration_plans_from_the_rows_it_reads_under_the_lock(acct_env, monkeypatch):
    """A core writer that wins the race before the lock is taken: the plan must come from its result."""
    import hermes_cli.auth as auth_mod

    _live_shape()
    real_lock = auth_mod._auth_store_lock
    state = {"done": False}

    class Racing:
        def __init__(self, *a, **k):
            self._inner = real_lock(*a, **k)

        def __enter__(self):
            if not state["done"]:
                state["done"] = True
                _core_op("auth_remove_command", target="felicioht4")  # lands before our lock is held
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(auth_mod, "_auth_store_lock", Racing)
    accounts.migrate_placeholders()
    assert [r["label"] for r in _raw_rows()] == ["feliciorlima", "felicioht2"]
    assert {r["access_token"] for r in _raw_rows()} == {f"{PROVIDER}:feliciorlima", f"{PROVIDER}:felicioht2"}


def test_the_lock_is_held_from_the_read_to_the_end_of_the_rollback(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    _live_shape()
    holder = auth_mod._auth_lock_holder_for(Path(auth_mod._auth_file_path()))
    seen = []
    real_read, real_write = accounts._read_pool, auth_mod.write_credential_pool

    def read(*a, **k):
        seen.append(("read", getattr(holder, "depth", 0)))
        return real_read(*a, **k)

    def write(provider, entries, **kw):
        seen.append(("write", getattr(holder, "depth", 0)))
        if sum(1 for kind, _ in seen if kind == "write") == 1:
            entries = list(reversed(entries))  # make the readback disagree, to reach the rollback
        return real_write(provider, entries, **kw)

    monkeypatch.setattr(accounts, "_read_pool", read)
    monkeypatch.setattr(auth_mod, "write_credential_pool", write)
    with pytest.raises(accounts.MigrationError, match="rolled back"):
        accounts.migrate_placeholders()
    # the first read is the cheap "anything stale?" check; everything after it is inside the transaction
    assert seen[0] == ("read", 0)
    assert all(depth > 0 for _, depth in seen[1:]), seen
    assert [kind for kind, _ in seen[1:]].count("write") == 2  # the write and the rollback
    assert [r["label"] for r in _raw_rows()] == ["felicioht4", "feliciorlima", "felicioht2"]


def test_a_lock_that_cannot_be_taken_changes_nothing(acct_env, monkeypatch):
    import hermes_cli.auth as auth_mod

    _live_shape()
    before = _auth_json_bytes()

    def boom(*a, **k):
        raise TimeoutError("Timed out waiting for auth store lock")

    monkeypatch.setattr(auth_mod, "_auth_store_lock", boom)
    with pytest.raises(accounts.MigrationError):
        accounts.migrate_placeholders()
    assert _auth_json_bytes() == before
    assert accounts.resolve_selected().label == "felicioht4"  # still served
