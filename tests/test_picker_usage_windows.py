"""What the plugin hands core for each pool row, and what core's picker makes of it.

Observed on floki: the desktop picker's hover lists the three accounts but one quota line each
("Gemini (Weekly): 13% left"), while `hermes auth status` shows the Gemini 5h window and the Claude/GPT
weekly and 5h windows too. These tests pin the plugin's side of that contract (every window of every
group reaches core, with its label, reset and scope) and the picker's reading of it (the desktop shows
only the tightest window: apps/desktop/src/components/provider-status-chip.tsx `entry.windows[0]`, sorted
by remaining ascending in apps/desktop/src/lib/provider-limit.ts `liveUsageWindows`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402


FULL = "1970-01-01T00:00:00Z"  # what agy reports as the reset of a group nobody has used (seen on all three accounts)


def _bucket(group, window, remaining, reset):
    """A bucket in the shape agy prints: gemini-weekly / gemini-5h, 3p-weekly / 3p-5h."""
    prefix = "gemini" if group == "gemini" else "3p"
    name = "Weekly Limit Remaining" if window == "weekly" else "Five Hour Limit Remaining"
    return {"id": f"{prefix}-{window}", "name": name, "window": window, "remaining_fraction": remaining, "reset_time": reset}


def _gemini(weekly, five_h=None, weekly_reset="2026-12-03T15:22:10Z", five_h_reset="2026-11-29T19:00:58Z"):
    buckets = [_bucket("gemini", "weekly", weekly, weekly_reset)]
    if five_h is not None:  # agy printed no 5h bucket for the exhausted account
        buckets.append(_bucket("gemini", "5h", five_h, five_h_reset))
    return {"name": "Gemini Models", "description": "g", "buckets": buckets}


def _third_party(weekly=1, five_h=1, weekly_reset=FULL, five_h_reset=FULL):
    return {
        "name": "Claude and GPT models",
        "description": "c",
        "buckets": [_bucket("3p", "weekly", weekly, weekly_reset), _bucket("3p", "5h", five_h, five_h_reset)],
    }


# The three accounts of the screenshot, in the shape agy really printed for them.
QUOTA = {
    "felicioht4": [_gemini(0.141, 0.9986, "2026-12-03T11:23:50Z"), _third_party()],
    "feliciorlima": [_gemini(0.0), _third_party()],
    "felicioht2": [_gemini(0.80, 0.999, "2026-12-03T17:02:35Z"), _third_party()],
}


@pytest.fixture(autouse=True)
def _env(acct_env, monkeypatch):
    reset_plugin_caches(monkeypatch)
    import agent.account_usage_cache as cache

    monkeypatch.setattr(cache, "_snapshots", {})
    monkeypatch.setattr(cache, "_started", {})
    monkeypatch.setattr(cache, "refresh_account_usage_entries_async", lambda requests: [])
    monkeypatch.setattr(cache, "refresh_account_usage_async", lambda wanted: [])
    monkeypatch.setenv("FAKE_AGY_USAGE_GROUPS", json.dumps(QUOTA))
    for label in QUOTA:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def _picker_rows():
    """The accounts the way core's picker builds them: the per-row fetch, then `_apply_usage`."""
    from agent.account_usage import fetch_account_usage
    from agent.account_usage_cache import _identity_id_for
    from agent.credential_pool import load_pool
    from hermes_cli.inventory import _apply_usage

    for entry in load_pool(PROVIDER).entries():
        fetch_account_usage(PROVIDER, api_key=entry.runtime_api_key, read_only=True, identity_id=_identity_id_for(PROVIDER, entry))
    rows = [{"slug": PROVIDER, "authenticated": True}]
    _apply_usage(rows)
    return {a["label"]: a for a in rows[0]["usage"]["accounts"]}


def test_the_plugin_hands_core_every_window_of_every_group_for_every_account():
    accounts_by_label = _picker_rows()
    assert list(accounts_by_label) == list(QUOTA)
    all_four = ["Claude/GPT (5h)", "Claude/GPT (Weekly)", "Gemini (5h)", "Gemini (Weekly)"]
    for label in ("felicioht4", "felicioht2"):
        assert sorted(w["label"] for w in accounts_by_label[label]["windows"]) == all_four, label
    # agy printed no Gemini 5h bucket for the exhausted account: what it did not print cannot be listed
    assert sorted(w["label"] for w in accounts_by_label["feliciorlima"]["windows"]) == [
        "Claude/GPT (5h)", "Claude/GPT (Weekly)", "Gemini (Weekly)"]
    assert all(w["resets_at"] for a in accounts_by_label.values() for w in a["windows"])


def test_the_window_shape_is_the_one_core_carries_and_nothing_more_can_ride_along():
    window = _picker_rows()["felicioht4"]["windows"][0]
    # core's wire (hermes_cli/inventory.py `_wire_windows`): only these keys reach the desktop, so a window's
    # `detail` text never does; the plugin cannot add a "5h" or "combined" annotation to a row.
    assert set(window) == {"label", "used_percent", "resets_at", "scope"}


def test_the_numbers_match_what_hermes_auth_status_shows_for_the_same_windows():
    wire = {w["label"]: w for w in _picker_rows()["felicioht4"]["windows"]}
    assert wire["Gemini (Weekly)"]["used_percent"] == pytest.approx(85.9, abs=0.1)  # 14% left
    assert wire["Gemini (5h)"]["used_percent"] == pytest.approx(0.14, abs=0.1)
    assert wire["Claude/GPT (Weekly)"]["used_percent"] == 0


def _tightest(account):
    """What the desktop's pool tooltip shows per account: the window with the least remaining (`windows[0]`)."""
    return min(account["windows"], key=lambda w: 100 - w["used_percent"])


def test_the_one_line_per_account_of_the_screenshot_is_the_tightest_window():
    rows = _picker_rows()
    assert _tightest(rows["felicioht4"])["label"] == "Gemini (Weekly)"  # "Gemini (Weekly): 13-14% left"
    assert round(100 - _tightest(rows["felicioht4"])["used_percent"]) == 14
    assert _tightest(rows["felicioht2"])["label"] == "Gemini (Weekly)"  # "Gemini (Weekly): 80% left"
    assert round(100 - _tightest(rows["felicioht2"])["used_percent"]) == 80


# --- the quota groups are independent: an exhausted group limits the account only if every group is --------
#
# Evidence (agy /usage on the three live accounts, read once, no model request): the JSON has one entry per
# group, each with its OWN buckets and ids (gemini-weekly, gemini-5h; 3p-weekly, 3p-5h) and its own
# remaining_fraction. feliciorlima: gemini-weekly 0, 3p-weekly and 3p-5h 1. A Gemini model on that account
# answered "Individual quota reached" while the Claude/GPT group was full.


def test_one_exhausted_group_does_not_limit_the_account_and_the_exhausted_window_is_shown():
    account = _picker_rows()["feliciorlima"]
    assert account["state"] == "ready"  # not "limited": the Claude/GPT group still has all its quota
    assert account["resets_at"] is None  # so no "Limited until <date>"
    exhausted = _tightest(account)
    assert exhausted["label"] == "Gemini (Weekly)" and exhausted["used_percent"] == 100  # never hidden: "0% left"
    assert {w["scope"] for w in account["windows"]} == {"model"}


def test_the_other_accounts_are_unchanged():
    rows = _picker_rows()
    assert rows["felicioht4"]["state"] == "ready" and rows["felicioht2"]["state"] == "ready"
    assert rows["felicioht4"]["resets_at"] is None and rows["felicioht2"]["resets_at"] is None


def _snapshot(groups, account=True):
    """The plugin's own conversion, without core: groups as agy prints them."""
    import usage

    parsed = usage.parse_agy_usage({"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": groups}}})
    return usage.to_account_usage_snapshot(parsed, account=accounts.Account("x") if account else None, identity=False)


def _scopes(snapshot):
    return {w.label: w.scope for w in snapshot.windows}


def test_every_group_exhausted_limits_the_account_until_the_earliest_group_recovers():
    """The groups are independent, so the login is usable again when the FIRST group reopens.

    Core takes the LATEST reset among an account's exhausted account-scoped windows, so only the earliest-recovering
    group's windows are account-scoped; the others are model-scoped and the date core prints is the right one.
    """
    snap = _snapshot([
        _gemini(0.0, 0.5, weekly_reset="2026-12-03T15:22:10Z"),
        _third_party(weekly=0.0, five_h=0.4, weekly_reset="2026-12-01T09:00:00Z", five_h_reset="2026-11-29T20:00:00Z"),
    ])
    assert _scopes(snap) == {
        "Gemini (Weekly)": "model", "Gemini (5h)": "model",
        "Claude/GPT (Weekly)": "account", "Claude/GPT (5h)": "account",
    }
    assert len(snap.windows) == 4  # nothing is hidden


def test_core_calls_that_account_limited_until_the_earliest_recovery(monkeypatch):
    monkeypatch.setenv(
        "FAKE_AGY_USAGE_GROUPS",
        json.dumps({**QUOTA, "feliciorlima": [
            _gemini(0.0, 0.5, weekly_reset="2026-12-03T15:22:10Z"),
            _third_party(weekly=0.0, five_h=0.4, weekly_reset="2026-12-01T09:00:00Z", five_h_reset="2026-11-29T20:00:00Z"),
        ]}),
    )
    account = _picker_rows()["feliciorlima"]
    assert account["state"] == "limited"
    assert account["resets_at"].startswith("2026-12-01T09:00")  # not Dec 3: Claude/GPT is back first


def test_an_exhausted_five_hour_window_alone_exhausts_its_group():
    snap = _snapshot([_gemini(0.7, 0.0, five_h_reset="2026-11-29T19:00:00Z"), _third_party()])
    assert set(_scopes(snap).values()) == {"model"}  # the other group still has quota: not the whole login


def test_a_group_with_quota_left_never_makes_the_account_limited():
    snap = _snapshot([_gemini(0.3, 0.2), _third_party(weekly=0.6, five_h=0.1)])
    assert set(_scopes(snap).values()) == {"model"}


def test_a_single_group_account_that_is_exhausted_is_limited():
    snap = _snapshot([_gemini(0.0, 0.5)])
    assert _scopes(snap) == {"Gemini (Weekly)": "account", "Gemini (5h)": "account"}


def test_a_single_group_account_with_quota_left_is_not_limited():
    snap = _snapshot([_gemini(0.4, 0.9)])
    assert set(_scopes(snap).values()) == {"model"}


def test_when_no_exhausted_group_has_a_known_reset_every_exhausted_window_stays_account_scoped():
    snap = _snapshot([
        _gemini(0.0, weekly_reset=""),
        _third_party(weekly=0.0, five_h=1, weekly_reset="1970-01-01T00:00:00Z"),
    ])
    assert {w.label: w.scope for w in snap.windows if w.used_percent >= 100} == {
        "Gemini (Weekly)": "account", "Claude/GPT (Weekly)": "account"}  # "Limited" without a date, as before


def test_a_known_recovery_wins_over_an_unknown_one():
    snap = _snapshot([
        _gemini(0.0, weekly_reset=""),  # unknown
        _third_party(weekly=0.0, weekly_reset="2026-12-02T00:00:00Z"),
    ])
    scopes = _scopes(snap)
    assert scopes["Claude/GPT (Weekly)"] == "account" and scopes["Gemini (Weekly)"] == "model"


def test_no_window_is_ever_dropped_or_changed_by_the_scope_rule():
    for groups in (
        [_gemini(0.0), _third_party()],
        [_gemini(0.0, 0.0), _third_party(0.0, 0.0, "2026-12-02T00:00:00Z", "2026-11-29T20:00:00Z")],
        [_gemini(0.3, 0.2)],
    ):
        snap = _snapshot(groups)
        assert len(snap.windows) == sum(len(g["buckets"]) for g in groups)
        for window, bucket in zip(snap.windows, [b for g in groups for b in g["buckets"]]):
            assert window.used_percent == pytest.approx((1 - bucket["remaining_fraction"]) * 100)


def test_the_slash_usage_text_and_auth_status_are_unchanged_by_the_scope_rule(capsys):
    """/usage and `hermes auth status` read the parsed groups, not the scope, so they list every window of every group."""
    import usage

    parsed = usage.parse_agy_usage({"command": {"data": {"groups": QUOTA["feliciorlima"]}}})
    text = usage.render_usage_text(parsed)
    assert "Gemini Models" in text and "Claude and GPT models" in text
    assert text.count("%") >= 3  # the exhausted Gemini weekly window and both Claude/GPT windows
    import account_auth
    import types

    account_auth.auth_handler("status", types.SimpleNamespace(provider=PROVIDER))
    out = capsys.readouterr().out
    row = next(ln for ln in out.splitlines() if ln.split() and ln.split()[0] == "feliciorlima")
    assert "Gemini Models" in row and "Claude and GPT models" in row and "0% left" in row


def test_a_group_recovers_only_when_all_its_exhausted_windows_have_reopened():
    """Gemini's 5h window reopens tonight but its weekly one on Dec 3: the group is back on Dec 3, not tonight."""
    snap = _snapshot([
        _gemini(0.0, 0.0, weekly_reset="2026-12-03T15:22:10Z", five_h_reset="2026-11-29T19:00:00Z"),
        _third_party(weekly=0.0, weekly_reset="2026-12-01T09:00:00Z"),
    ])
    scopes = _scopes(snap)
    assert scopes["Claude/GPT (Weekly)"] == "account" and scopes["Gemini (Weekly)"] == "model"  # Dec 1 is first


def _bucketless(name="Claude and GPT models"):
    return {"name": name, "description": "c", "buckets": []}


def test_a_group_with_no_buckets_is_not_a_group_with_quota():
    """An empty group says nothing about quota, so an exhausted group next to it still limits the login."""
    snap = _snapshot([_gemini(0.0, 0.5), _bucketless()])
    assert set(_scopes(snap).values()) == {"account"} and len(snap.windows) == 2


def test_core_calls_an_account_limited_when_its_only_group_with_buckets_is_exhausted(monkeypatch):
    monkeypatch.setenv(
        "FAKE_AGY_USAGE_GROUPS", json.dumps({**QUOTA, "feliciorlima": [_gemini(0.0), _bucketless()]})
    )
    account = _picker_rows()["feliciorlima"]
    assert account["state"] == "limited" and account["resets_at"].startswith("2026-12-03")


def test_an_account_whose_groups_all_lack_buckets_gets_no_windows_and_no_scope():
    snap = _snapshot([_bucketless("Gemini Models"), _bucketless()])
    assert snap.windows == ()
