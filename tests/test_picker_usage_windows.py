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


def _bucket(window, remaining, reset="2026-12-03T15:22:00Z"):
    return {"id": window, "name": window, "window": window, "remaining_fraction": remaining, "reset_time": reset}


def _groups(gemini_5h, gemini_weekly, claude_5h, claude_weekly, reset="2026-12-03T15:22:00Z"):
    return [
        {"name": "Gemini Models", "description": "g", "buckets": [_bucket("5h", gemini_5h, "2026-11-29T20:00:00Z"), _bucket("weekly", gemini_weekly, reset)]},
        {"name": "Claude and GPT Models", "description": "c", "buckets": [_bucket("5h", claude_5h, "2026-11-29T20:00:00Z"), _bucket("weekly", claude_weekly, reset)]},
    ]


# The three accounts of the screenshot: 13% left, Gemini weekly exhausted, 80% left (Claude/GPT values are made up).
QUOTA = {
    "felicioht4": _groups(0.60, 0.13, 0.90, 0.85),
    "feliciorlima": _groups(0.40, 0.00, 0.70, 0.65),
    "felicioht2": _groups(0.95, 0.80, 0.99, 0.97),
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
    for label, account in accounts_by_label.items():
        labels = [w["label"] for w in account["windows"]]
        assert sorted(labels) == ["Claude/GPT (5h)", "Claude/GPT (Weekly)", "Gemini (5h)", "Gemini (Weekly)"], label
        assert all(w["resets_at"] for w in account["windows"])


def test_the_window_shape_is_the_one_core_carries_and_nothing_more_can_ride_along():
    window = _picker_rows()["felicioht4"]["windows"][0]
    # core's wire (hermes_cli/inventory.py `_wire_windows`): only these keys reach the desktop, so a window's
    # `detail` text never does; the plugin cannot add a "5h" or "combined" annotation to a row.
    assert set(window) == {"label", "used_percent", "resets_at", "scope"}


def test_the_numbers_match_what_hermes_auth_status_shows_for_the_same_windows():
    wire = {w["label"]: w for w in _picker_rows()["felicioht4"]["windows"]}
    assert round(wire["Gemini (Weekly)"]["used_percent"]) == 87  # 13% left
    assert round(wire["Gemini (5h)"]["used_percent"]) == 40
    assert round(wire["Claude/GPT (Weekly)"]["used_percent"]) == 15


def _tightest(account):
    """What the desktop's pool tooltip shows per account: the window with the least remaining (`windows[0]`)."""
    return min(account["windows"], key=lambda w: 100 - w["used_percent"])


def test_the_one_line_per_account_of_the_screenshot_is_the_tightest_window():
    rows = _picker_rows()
    assert _tightest(rows["felicioht4"])["label"] == "Gemini (Weekly)"  # "Gemini (Weekly): 13% left"
    assert round(100 - _tightest(rows["felicioht4"])["used_percent"]) == 13
    assert _tightest(rows["felicioht2"])["label"] == "Gemini (Weekly)"  # "Gemini (Weekly): 80% left"
    assert round(100 - _tightest(rows["felicioht2"])["used_percent"]) == 80


def test_today_one_exhausted_group_marks_the_whole_account_limited():
    """Characterization, not an endorsement.

    Every window the plugin emits has core's default scope "account" ("exhausting this window exhausts the whole
    login", agent/account_usage.py AccountUsageWindow), so core calls the account limited and the tooltip says
    "Limited until <reset>" for it, although in this fixture the Claude/GPT group still has quota. Whether
    Antigravity's Gemini and Claude/GPT quotas are independent is UNVERIFIED here (no real /usage was read);
    if they are, "model" scope would be the honest one for a group that is not the only one.
    """
    rows = _picker_rows()
    limited = rows["feliciorlima"]
    assert limited["state"] == "limited"
    assert limited["resets_at"].startswith("2026-12-03")
    assert {w["scope"] for w in limited["windows"]} == {"account"}
    assert rows["felicioht4"]["state"] == "ready" and rows["felicioht2"]["state"] == "ready"
