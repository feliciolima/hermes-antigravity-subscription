"""GATE tests for per-account model rows (plan items 1, 2, 3, 5, 7): ids, resolution, no writes, catalog, caches.

Id format: ``<agy model id>@<label>``. A request names its account in the model id; a bare id uses the
default account (pool priority 0 plus the selection marker). At most one explicit selector decides, and
two that disagree are an error. Nothing here may ever serve another account than the one named.
"""

from __future__ import annotations

import itertools
import logging
import sys
import threading
import time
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


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _rows():
    import copy

    from hermes_cli.auth import read_credential_pool

    return copy.deepcopy(read_credential_pool(PROVIDER))


def _native(command, **kw):
    from hermes_cli import auth_commands as ac

    getattr(ac, command)(types.SimpleNamespace(provider=PROVIDER, **kw))


# --- 1. id split ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("gemini-3.8-flash", ("gemini-3.8-flash", None)),
        ("gemini-3.8-flash@felicioht2", ("gemini-3.8-flash", "felicioht2")),
        ("gemini-3.8-flash-high@felicioht2", ("gemini-3.8-flash-high", "felicioht2")),
        ("Gemini-3.8-Flash@FelicioHT2", ("Gemini-3.8-Flash", "FelicioHT2")),  # raw: the label keeps its case
        ("claude-opus-5-5@a.b_c-d", ("claude-opus-5-5", "a.b_c-d")),
        ("x@" + "a" * 64, ("x", "a" * 64)),
    ],
)
def test_split_model_id(raw, expected):
    assert accounts.split_model_id(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["gemini-3.8-flash@", "gemini-3.8-flash@.hidden", "gemini-3.8-flash@-x", "gemini-3.8-flash@a b",
     "gemini-3.8-flash@a/b", "a@b@c", "@b", "m@" + "a" * 65, "m@é"],
)
def test_a_malformed_account_part_is_an_error_naming_an_unknown_model(raw):
    with pytest.raises(accounts.InvalidModelAccount) as err:
        accounts.split_model_id(raw)
    assert err.value.code == "invalid_model_account"
    assert "unknown model" in str(err.value).lower()  # the wording Hermes classifies as permanent


def test_the_suffix_is_stripped_by_a_lenient_helper_for_hooks():
    assert accounts.strip_account("gemini-3.8-flash@felicioht2") == "gemini-3.8-flash"
    assert accounts.strip_account("gemini-3.8-flash") == "gemini-3.8-flash"
    assert accounts.strip_account("weird@@") == "weird@@"  # never raises: hooks must not fail on odd input
    assert accounts.strip_account(None) == ""


# --- label rule: no rows for labels the desktop would fold ----------------------------------


@pytest.mark.parametrize("label", ["a-fast", "A-FAST", "work-20261129", "x-fast", "n-00000000"])
def test_labels_the_desktop_would_fold_are_refused_for_new_accounts(acct_env, label):
    with pytest.raises(accounts.InvalidLabel, match="fast|digits"):
        accounts.check_registrable(label)
    assert not accounts.is_row_safe(label)


@pytest.mark.parametrize("label", ["a", "a-flash", "a-thinking", "a-preview", "a-latest", "work-2026", "fast-a", "a-fastx", "a-1234567"])
def test_other_labels_are_fine(acct_env, label):
    accounts.check_registrable(label)
    assert accounts.is_row_safe(label)


# --- 2. resolution matrix --------------------------------------------------------------------


def _collapse(ids):
    """The desktop's family collapse (model-visibility.ts): X-fast folds into X, X-<8 digits> is dropped when X exists."""
    import re

    present = set(ids)
    folded = {}
    for i in ids:
        m = re.fullmatch(r"(.+)-fast", i)
        if m and m.group(1) in present:
            folded[i] = m.group(1)
        m = re.fullmatch(r"(.+)-\d{8}", i)
        if m and m.group(1) in present:
            folded[i] = m.group(1)
    return folded


def _expected(config_dir, label, override, pending, registered_signed, unsigned, default):
    """The plan's table, written out independently of the implementation."""
    if label is None:
        if config_dir:
            return None
        if override:
            return override if override in registered_signed | unsigned else accounts.UnknownAccount
        if pending:
            return accounts.SelectionRequired
        return default
    if config_dir:
        return accounts.AccountConflict
    if override and override != label:
        return accounts.AccountConflict
    if label not in registered_signed | unsigned:
        return accounts.UnknownAccount
    if label in unsigned:
        return accounts.AccountNotSignedIn
    return label


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("override", [None, "same", "other"])
@pytest.mark.parametrize("label", [None, "b", "ghost", "fresh", "stray"])
@pytest.mark.parametrize("config_dir", [False, True])
def test_resolution_matrix(acct_env, monkeypatch, config_dir, label, override, pending):
    _signed_in("a", "b", "c", "d")
    accounts.register_account("fresh")  # registered, never signed in
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential
    from hermes_cli.auth import write_credential_pool

    rows = _rows()
    rows.append(PooledCredential(provider=PROVIDER, id="str001", label="stray", auth_type=AUTH_TYPE_API_KEY,
                                 priority=len(rows), source="manual", access_token="x").to_dict())
    write_credential_pool(PROVIDER, rows)
    if pending:
        _native("auth_remove_command", target="d")  # a removal nobody has answered yet
    if config_dir:
        monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "custom"))
    env_override = {None: None, "same": label if label not in (None, "ghost", "stray") else "b", "other": "c"}[override]
    if env_override:
        monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", env_override)
    model = "a-flash" if label is None else f"a-flash@{label}"

    expected = _expected(
        config_dir, label, env_override, pending,
        registered_signed={"a", "b", "c"} | ({"d"} if not pending else set()), unsigned={"fresh"}, default="a",
    )
    if isinstance(expected, type):
        with pytest.raises(expected):
            accounts.resolve_request(model)
        return
    target = accounts.resolve_request(model)
    assert target.model == "a-flash"
    assert (target.account.label if target.account else None) == expected


def test_a_conflict_error_names_both_selectors_and_is_not_a_fallback(acct_env, monkeypatch):
    _signed_in("a", "b", "c")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "c")
    with pytest.raises(accounts.AccountConflict) as err:
        accounts.resolve_request("a-flash@b")
    text = str(err.value)
    assert "ANTIGRAVITY_ACCOUNT" in text and '"c"' in text and '"b"' in text and "unknown model" not in text.lower()
    monkeypatch.delenv("ANTIGRAVITY_ACCOUNT")
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "custom"))
    with pytest.raises(accounts.AccountConflict, match="ANTIGRAVITY_CONFIG_DIR"):
        accounts.resolve_request("a-flash@b")


def test_with_zero_accounts_an_account_id_never_falls_back_to_the_host_login(acct_env):
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    with pytest.raises(accounts.UnknownAccount):
        accounts.resolve_request("gemini-3.8-flash@felicioht2")
    assert accounts.resolve_request("gemini-3.8-flash").account is None  # a bare id: upstream, as before


def test_a_label_is_case_sensitive_so_another_case_is_another_account(acct_env):
    _signed_in("alpha")
    with pytest.raises(accounts.UnknownAccount):
        accounts.resolve_request("x@Alpha")


# --- 3. nothing is written ---------------------------------------------------------------------


def test_resolving_an_account_id_writes_nothing(acct_env, monkeypatch):
    from hermes_cli.auth import _auth_file_path

    _signed_in("a", "b", "c")
    _native("auth_remove_command", target="c")  # a pending removal
    store = Path(_auth_file_path()).read_bytes()
    marker = accounts.selection_marker_path().read_bytes()
    order = [r["label"] for r in _rows()]
    assert accounts.resolve_request("a-flash@b").account.label == "b"  # served during a pending removal
    assert Path(_auth_file_path()).read_bytes() == store
    assert accounts.selection_marker_path().read_bytes() == marker
    assert [r["label"] for r in _rows()] == order
    with pytest.raises(accounts.SelectionRequired):  # the pending state is still pending: bare ids keep failing
        accounts.resolve_request("a-flash")


def test_resolving_an_account_id_does_not_migrate_or_move_priority(acct_env):
    from hermes_cli.auth import write_credential_pool

    _signed_in("a", "b")
    rows = _rows()
    for row in rows:
        row["access_token"] = PROVIDER  # legacy shared placeholder
    write_credential_pool(PROVIDER, rows)
    before = _rows()
    accounts.resolve_request("a-flash@b")
    assert _rows() == before


# --- 5. catalog rows -----------------------------------------------------------------------------


def _rows_for_picker():
    from providers import get_provider_profile

    return get_provider_profile(PROVIDER).fetch_models()


def test_with_two_accounts_the_bare_rows_come_first_then_one_block_per_account(acct_env):
    _signed_in("a", "b")
    assert _rows_for_picker() == ["a-flash", "a-flash@a", "b-flash@b"]


def test_blocks_follow_the_pool_priority_and_each_comes_from_that_accounts_own_list(acct_env):
    _signed_in("a", "b", "c")
    _native("auth_priority_command", target="c", priority=0)
    # the default account is c now: bare rows come from c's list, blocks in pool order c, a, b
    assert _rows_for_picker() == ["c-flash", "c-flash@c", "a-flash@a", "b-flash@b"]


def test_zero_or_one_account_gives_only_bare_rows(acct_env):
    assert not any("@" in g for g in (_rows_for_picker() or []))  # no accounts: nothing new
    _signed_in("a")
    assert _rows_for_picker() == ["a-flash"]


def test_an_unsigned_failing_or_unsafe_account_gets_no_rows(acct_env, monkeypatch):
    from hermes_cli.auth import write_credential_pool

    _signed_in("a", "b", "bad", "worse")
    accounts.register_account("fresh")  # unsigned
    rows = _rows()
    next(r for r in rows if r["label"] == "worse")["label"] = "worse-fast"  # an existing label the desktop would fold
    write_credential_pool(PROVIDER, rows)
    plant_token(accounts.account_config_dir("worse-fast"), "worse")
    accounts.confirm_selected("a")  # the relabel above looks like a removal to the plugin: answer it
    monkeypatch.setenv("FAKE_AGY_MODELS_FAIL_FOR", "bad")
    got = _rows_for_picker()
    assert got == ["a-flash", "a-flash@a", "b-flash@b"]
    assert not any("@fresh" in g or "@bad" in g or "@worse" in g for g in got)


def test_rows_are_never_built_in_fallback_rows_under_an_account_label(acct_env, monkeypatch):
    _signed_in("a", "b")
    monkeypatch.setenv("FAKE_AGY_MODELS_FAIL_FOR", "a,b")
    got = _rows_for_picker()
    assert not any("@" in g for g in got)  # both probes failed: only the (non-authoritative) fallback rows


def test_agy_ids_that_contain_an_at_sign_are_dropped_with_a_warning(acct_env, monkeypatch, caplog):
    _signed_in("a", "b")
    monkeypatch.setenv("FAKE_AGY_MODELS_EXTRA", "weird@model-low")
    with caplog.at_level(logging.WARNING):
        got = _rows_for_picker()
    assert not any(g.startswith("weird") for g in got)
    assert any("@" in rec.getMessage() and "weird" in rec.getMessage() for rec in caplog.records)


def test_config_dir_lists_no_account_rows(acct_env, monkeypatch):
    _signed_in("a", "b")
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # upstream mode lists the host login's models
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(acct_env.tmp / "custom"))
    assert _rows_for_picker() == ["host-flash"]  # the usual rows only: accounts are ignored in this mode


def test_a_session_override_lists_only_that_accounts_rows(acct_env, monkeypatch):
    _signed_in("a", "b", "c")
    monkeypatch.setenv("ANTIGRAVITY_ACCOUNT", "b")
    assert [g for g in _rows_for_picker() if "@" in g] == ["b-flash@b"]


def test_no_emitted_id_is_folded_by_the_desktop_family_collapse(acct_env):
    _signed_in("a", "b", "a-flash")  # a label that looks like a model suffix
    ids = _rows_for_picker()
    assert _collapse(ids) == {}


def test_a_hazard_label_would_have_been_folded_which_is_why_it_gets_no_rows(acct_env):
    assert _collapse(["m@a", "m@a-fast"]) == {"m@a-fast": "m@a"}  # the cross-account click the rule prevents
    assert _collapse(["m@a", "m@a-20261129"]) == {"m@a-20261129": "m@a"}


# --- probes run in parallel, each account has its own lock and cache ------------------------------


def test_catalog_probes_run_in_parallel_not_one_after_another(acct_env, monkeypatch):
    _signed_in("a", "b", "c", "d")
    monkeypatch.setenv("FAKE_AGY_MODELS_SLEEP", "0.6")
    started = time.monotonic()
    got = _rows_for_picker()
    elapsed = time.monotonic() - started
    assert [g for g in got if "@" in g] == ["a-flash@a", "b-flash@b", "c-flash@c", "d-flash@d"]
    calls = [c for c in acct_env.agy_calls() if c["argv"][:1] == ["models"]]
    assert sorted(c["TOKEN"] for c in calls) == ["a", "b", "c", "d"]  # one per account: the default's snapshot is reused
    others = sorted(c["T0"] for c in calls if c["TOKEN"] != "a")  # the default account is probed first, as always
    assert others[-1] - others[0] < 0.6, "the probes of the other accounts did not overlap"
    assert elapsed < 0.6 * 4  # under the serial sum (2.4 s); the start-time overlap above is the real proof, this only guards it under load


# --- 7. caches stay per account under parallel use -------------------------------------------------


def test_each_other_account_is_probed_once_and_keeps_only_its_own_catalog_under_parallel_calls(acct_env):
    _signed_in("a", "b", "c")
    results, errors = [], []

    def worker():
        try:
            results.append(_rows_for_picker())
        except Exception as exc:  # reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors
    assert all(r == results[0] for r in results)
    probes = [c["TOKEN"] for c in acct_env.agy_calls() if c["argv"][:1] == ["models"]]
    # b and c: once each however many callers (per-account lock + a short reuse window). The default
    # account's catalog is refreshed by every fetch_models call, as it always was (8 callers, 8 probes).
    assert probes.count("b") == 1 and probes.count("c") == 1 and probes.count("a") == 8
    for label in "abc":
        import importlib

        canonical = importlib.import_module("antigravity_plugin_entry.models")  # the copy the profile uses
        cached = canonical._cached_catalog(account=accounts.Account(label))
        assert list(cached) == [f"{label}-flash"]


def test_quota_snapshots_stay_per_account_under_parallel_use(acct_env):
    _signed_in("a", "b", "c")
    got = {}

    def worker(label):
        snap = usage.get_account_usage_snapshot(account=accounts.Account(label))
        got[label] = snap.raw["command"]["data"]["groups"][0]["description"]

    threads = [threading.Thread(target=worker, args=(label,)) for label in "abcabcabc"]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert got == {"a": "a", "b": "b", "c": "c"}


# --- auth add refuses labels the desktop would fold -------------------------------------------------


@pytest.mark.parametrize("label", ["x-fast", "work-20261129"])
def test_auth_add_refuses_a_label_that_would_get_folded_before_signing_in(acct_env, label):
    import account_auth

    with pytest.raises(SystemExit, match="fold"):
        account_auth.auth_handler("add", types.SimpleNamespace(provider=PROVIDER, label=label))
    assert acct_env.agy_calls() == [] and not acct_env.accounts_dir.exists()


def test_an_existing_account_with_such_a_label_keeps_working_but_gets_no_rows(acct_env):
    from hermes_cli.auth import write_credential_pool

    _signed_in("a", "b", "c")
    rows = _rows()
    next(r for r in rows if r["label"] == "c")["label"] = "c-fast"
    write_credential_pool(PROVIDER, rows)
    plant_token(accounts.account_config_dir("c-fast"), "c")
    accounts.confirm_selected("a")
    assert accounts.resolve_request("a-flash@c-fast").account.label == "c-fast"  # still served when named
    assert "c-flash@c-fast" not in _rows_for_picker()  # but no row is offered for it
