"""Subscription usage and quota tracking for Google Antigravity / Gemini."""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow
else:
    try:
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow
    except ImportError:
        @dataclass(frozen=True)
        class AccountUsageWindow:
            label: str
            used_percent: Optional[float] = None
            reset_at: Optional[datetime] = None
            detail: Optional[str] = None

        @dataclass(frozen=True)
        class AccountUsageSnapshot:
            provider: str
            source: str
            fetched_at: datetime
            title: str = "Account limits"
            plan: Optional[str] = None
            windows: tuple[Any, ...] = ()
            details: tuple[str, ...] = ()
            unavailable_reason: Optional[str] = None
            identity: Optional[str] = None
            raw: Optional[dict] = None

try:
    from . import accounts as _accounts
    from .client import _force_rmtree
    from .process import _no_tty, _no_window, build_child_env, resolve_agy_command, setup_isolated_home
except ImportError:
    import accounts as _accounts
    from client import _force_rmtree
    from process import _no_tty, _no_window, build_child_env, resolve_agy_command, setup_isolated_home

logger = logging.getLogger(__name__)

# Cache TTL in seconds (45-60s range requested; 60s avoids unnecessary agy subprocesses)
USAGE_CACHE_TTL_SECONDS = 60.0

_cache_lock = threading.Lock()
_refresh_lock = threading.Lock()
_cached_usage: SubscriptionUsage | None = None
_cached_timestamp: float = 0.0

# Account mode: one cached snapshot and one single-flight lock per account label, so
# a snapshot fetched for one account is never served for another. The two globals
# above stay the upstream single-account slot, used only when no account is selected.
_account_usage_cache: dict[str, tuple[SubscriptionUsage, float]] = {}
_account_refresh_locks: dict[str, threading.Lock] = {}

# Scope arguments, as in models.py: _AMBIENT resolves the selection now, an Account
# scopes to that account, None is upstream behaviour, _BLOCKED means the selected
# account cannot be used (no query, no snapshot).
_AMBIENT = object()
_BLOCKED = object()


def _scope(account: Any) -> Any:
    if account is _AMBIENT:
        try:
            return _accounts.resolve_selected()
        except _accounts.AccountError:
            logger.debug("Antigravity account selection unusable; no usage", exc_info=True)
            return _BLOCKED
    return account


def _cache_get(scope: Any) -> tuple[SubscriptionUsage | None, float]:
    if scope is None:
        return _cached_usage, _cached_timestamp
    return _account_usage_cache.get(scope.label, (None, 0.0))


def _cache_set(scope: Any, value: SubscriptionUsage, stamp: float) -> None:
    global _cached_usage, _cached_timestamp
    if scope is None:
        _cached_usage, _cached_timestamp = value, stamp
    else:
        _account_usage_cache[scope.label] = (value, stamp)


def _refresh_lock_for(scope: Any) -> threading.Lock:
    if scope is None:
        return _refresh_lock
    with _cache_lock:
        return _account_refresh_locks.setdefault(scope.label, threading.Lock())


@dataclass(frozen=True)
class UsageBucket:
    id: str
    name: str | None
    window: str
    remaining_fraction: float
    reset_time: str
    reset_at: datetime | None


@dataclass(frozen=True)
class UsageGroup:
    name: str
    description: str | None
    buckets: tuple[UsageBucket, ...]


@dataclass(frozen=True)
class SubscriptionUsage:
    groups: tuple[UsageGroup, ...]
    fetched_at: datetime
    raw: dict[str, Any]


def _parse_iso_datetime(val: Any) -> datetime | None:
    """Parse ISO 8601 timestamp string into timezone-aware UTC datetime."""
    if not val or not isinstance(val, str):
        return None
    val_str = val.strip()
    if not val_str:
        return None
    if val_str.endswith("Z"):
        val_str = val_str[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(val_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def format_countdown(dt: datetime | None, now: datetime | None = None) -> str:
    """Format remaining time until reset into a human-readable countdown string."""
    if dt is None:
        return "unknown"
    if now is None:
        now = datetime.now(timezone.utc)
    total_seconds = int((dt - now).total_seconds())
    if total_seconds <= 0:
        return "now"
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"in {days}d {hours}h {minutes}m"
    if hours > 0:
        return f"in {hours}h {minutes}m"
    return f"in {minutes}m"


def format_reset_time(dt: datetime | None) -> str:
    """Format reset datetime string in UTC."""
    if dt is None:
        return "unknown"
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _find_groups_data(node: Any, depth: int = 0) -> dict[str, Any] | None:
    """Recursively locate the usage payload: the first dict with a 'groups' key.

    Accepts the plain `{"command": {"name": "usage", "data": {..., "groups":
    [...]}}}` envelope plus any structural variation (e.g. `{"result":
    {"command": ...}}` or `{"event": "command_result", ...}` or a bare usage
    object), as long as a nested dict carries a `groups` list. Depth-limited to
    avoid pathological recursion on adversarial input.
    """
    if not isinstance(node, dict) or depth > 15:
        return None
    if isinstance(node.get("groups"), list) and any(
        isinstance(g, dict) for g in node["groups"]
    ):
        return node
    for value in node.values():
        found = _find_groups_data(value, depth + 1)
        if found is not None:
            return found
    return None


def parse_agy_usage(payload: Any) -> SubscriptionUsage | None:
    """Parse raw agy CLI usage output (JSON object, string, or stream-json) into SubscriptionUsage."""
    if not payload:
        return None

    raw_dict: dict[str, Any] | None = None
    if isinstance(payload, dict):
        raw_dict = payload
    elif isinstance(payload, str):
        cleaned = payload.strip()
        if not cleaned:
            return None
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                raw_dict = parsed
        except json.JSONDecodeError:
            # Stream-json: multiple JSON lines, each possibly wrapped in an
            # event envelope. Don't assume a fixed structure — scan every line
            # for a usage-shaped payload instead of hardcoding the two known
            # nestings, and debug-log whatever gets skipped.
            for line in cleaned.splitlines():
                line_str = line.strip()
                if not line_str:
                    continue
                try:
                    item = json.loads(line_str)
                except json.JSONDecodeError:
                    logger.debug("Skipping non-JSON stream line: %.80s", line_str)
                    continue
                if not isinstance(item, dict):
                    logger.debug("Skipping non-object stream line: %.80s", line_str)
                    continue
                if _find_groups_data(item) is not None:
                    raw_dict = item
                    break
                logger.debug("Skipping stream line without usage payload: %.80s", line_str)

    if not raw_dict:
        return None

    data = _find_groups_data(raw_dict)
    if not isinstance(data, dict):
        return None

    raw_groups = data.get("groups")
    if not isinstance(raw_groups, list):
        return None

    parsed_groups: list[UsageGroup] = []
    for group in raw_groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "Unknown").strip()
        group_desc = group.get("description")
        group_desc_str = str(group_desc).strip() if group_desc else None

        raw_buckets = group.get("buckets")
        parsed_buckets: list[UsageBucket] = []
        if isinstance(raw_buckets, list):
            for bucket in raw_buckets:
                if not isinstance(bucket, dict):
                    continue
                b_id = str(bucket.get("id") or "").strip()
                b_name = bucket.get("name")
                b_name_str = str(b_name).strip() if b_name else None
                b_window = str(bucket.get("window") or "").strip()
                try:
                    frac = float(bucket.get("remaining_fraction", 0.0))
                    # Clamp between 0.0 and 1.0
                    frac = max(0.0, min(1.0, frac))
                except (ValueError, TypeError):
                    frac = 0.0
                b_reset_time = str(bucket.get("reset_time") or "").strip()
                b_reset_at = _parse_iso_datetime(b_reset_time)

                parsed_buckets.append(
                    UsageBucket(
                        id=b_id,
                        name=b_name_str,
                        window=b_window,
                        remaining_fraction=frac,
                        reset_time=b_reset_time,
                        reset_at=b_reset_at,
                    )
                )

        parsed_groups.append(
            UsageGroup(
                name=group_name,
                description=group_desc_str,
                buckets=tuple(parsed_buckets),
            )
        )

    return SubscriptionUsage(
        groups=tuple(parsed_groups),
        fetched_at=datetime.now(timezone.utc),
        raw=raw_dict,
    )


def _query_agy_usage(timeout: float = 8.0, account: Any = None) -> SubscriptionUsage | None:
    """Run `agy -p "/usage" --output-format json` under an isolated HOME environment.

    With an ``account`` the HOME holds only that account's token (and the environment
    is the account environment); an account without a sign-in is not queried.
    """
    if account is not None and not _accounts.has_token(account):
        logger.warning('Antigravity account "%s" has no sign-in; usage not queried.', account.label)
        return None
    cmd = resolve_agy_command()
    tmp_dir = tempfile.mkdtemp(prefix="hermes_agy_usage_")
    try:
        if account is None:
            isolated_home, _ = setup_isolated_home(tmp_dir)
            env = build_child_env(isolated_home)
        else:
            isolated_home, _ = setup_isolated_home(tmp_dir, config_dir=account.config_dir)
            env = build_child_env(isolated_home, account_mode=True)
        res = subprocess.run(
            [cmd, "-p", "/usage", "--output-format", "json"],
            env=env,
            cwd=tmp_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            **_no_tty(),
            **_no_window(),
        )
        if res.returncode != 0:
            logger.warning(
                "Antigravity usage process returned non-zero (%d): %s",
                res.returncode,
                res.stderr.strip() or res.stdout.strip(),
            )
            return None
        return parse_agy_usage(res.stdout)
    except FileNotFoundError:
        logger.warning("Antigravity binary not found: %s", cmd)
        return None
    except subprocess.TimeoutExpired:
        logger.warning("Antigravity usage query timed out after %.1fs", timeout)
        return None
    except Exception as exc:
        logger.warning("Antigravity usage query failed: %s", exc)
        return None
    finally:
        _force_rmtree(tmp_dir)


def fetch_subscription_usage(
    force_refresh: bool = False,
    timeout: float = 8.0,
    account: Any = _AMBIENT,
) -> SubscriptionUsage | None:
    """Thread-safe, cached fetch of Antigravity subscription usage.

    Caches results for USAGE_CACHE_TTL_SECONDS (default 60s) to avoid spawning
    subprocesses on every status bar tick or turn. Pass `force_refresh=True`
    when the user explicitly asks to refresh (e.g. /agy-usage --refresh or
    antigravity_usage tool force_refresh).

    ``account`` scopes the query and the cache to one registered account (an
    Account), to upstream behaviour (None), or, by default, to whatever the
    selection is right now. An unusable selection returns None and queries nothing.
    """
    scope = _scope(account)
    if scope is _BLOCKED:
        return None

    # Fast path: serve fresh cache without touching the subprocess at all.
    # The lock is held ONLY for this snapshot check — never during the subprocess
    # call, which can block for up to `timeout` seconds and would otherwise
    # serialize every caller (status bar, agent tool, slash command) behind it.
    now = time.time()
    with _cache_lock:
        cached, stamp = _cache_get(scope)
        if (
            not force_refresh
            and cached is not None
            and (now - stamp) < USAGE_CACHE_TTL_SECONDS
        ):
            return cached

    # Single-flight refresh: only one thread executes _query_agy_usage at a time
    # (per account in account mode). Record entry timestamp before acquiring the
    # refresh lock so any thread that waited can detect if another in-flight query
    # already updated the cache. Subprocess execution remains outside _cache_lock
    # so callers hitting the fast path are never blocked by an in-flight query.
    start_time = time.time()
    with _refresh_lock_for(scope):
        with _cache_lock:
            cached, stamp = _cache_get(scope)
            if cached is not None and stamp > start_time:
                return cached

        if scope is None:
            usage = _query_agy_usage(timeout=timeout)
        else:
            usage = _query_agy_usage(timeout=timeout, account=scope)

        with _cache_lock:
            if usage is not None:
                _cache_set(scope, usage, time.time())
                return usage

            if force_refresh:
                # The user explicitly asked for fresh data; silently serving stale
                # cache would mask the refresh failure. Report it instead.
                logger.debug("force_refresh requested but query failed; not serving stale cache")
                return None

            # Fallback to stale cache if available on transient failure
            cached, _ = _cache_get(scope)
            if cached is not None:
                logger.debug("Using stale cached usage after query failure")
                return cached
            return None


# The pooled groups agy reports by name. Only these are shortened to a friendly prefix.
# A group the payload adds later keeps its own name, because two groups must never share a
# label: agy reports "Gemini 4 Argon" as a quota pool separate from "Gemini Models" (paid Pro
# plans), and both carry a weekly bucket — shortening every name that merely contains
# "gemini" made the two indistinguishable in `hermes usage`.
_CANONICAL_GROUP_PREFIXES = {
    "gemini models": "Gemini",
    "gemini model": "Gemini",
    "claude and gpt models": "Claude/GPT",
    "claude and gpt model": "Claude/GPT",
}


def _window_label(group_name: str, window: str) -> str:
    """Generate a compact, readable label for AccountUsageWindow.

    Known pooled group names are shortened; any other group keeps its own name, so two
    distinct quota groups can never render under the same label.
    """
    gn = " ".join(group_name.split()) or "Unknown"
    prefix = _CANONICAL_GROUP_PREFIXES.get(gn.lower(), gn)

    w = window.strip().lower()
    if w == "5h":
        w_label = "5h"
    elif w == "weekly":
        w_label = "Weekly"
    else:
        w_label = window.strip()
    return f"{prefix} ({w_label})"


# agy prints this as the reset of a group nobody has used ("no reset pending"), never a real reset.
_NO_RESET_BEFORE = datetime(2000, 1, 1, tzinfo=timezone.utc)


def _group_exhausted(group: UsageGroup) -> bool:
    """A group cannot serve once any of its windows (5h or weekly) is used up."""
    return any(b.remaining_fraction <= 0.0 for b in group.buckets)


def _group_recovery(group: UsageGroup) -> datetime | None:
    """When the group serves again: the latest reset among its exhausted windows; None if one is unknown."""
    resets = []
    for bucket in group.buckets:
        if bucket.remaining_fraction > 0.0:
            continue
        if bucket.reset_at is None or bucket.reset_at < _NO_RESET_BEFORE:
            return None
        resets.append(bucket.reset_at)
    return max(resets) if resets else None


def _account_scoped_groups(groups: tuple[UsageGroup, ...]) -> set[int]:
    """Indexes of the groups whose windows may mark the whole login as out of quota (scope "account").

    Antigravity's quota groups (Gemini; Claude and GPT) are independent: agy's /usage lists each with its own
    buckets, and an exhausted Gemini window does not stop a Claude model. Core reads scope "account" as "this
    window exhausts the whole login" and shows "Limited until <date>" for it, so a group's windows are
    "account"-scoped only when EVERY group is exhausted, and then only the group that recovers first: core takes
    the latest reset among an account's exhausted account-scoped windows, and with independent groups the login
    is usable again when the first one reopens. If no exhausted group has a known recovery, all of them stay
    account-scoped ("Limited" without a date). Every other window is "model": it caps one family only.
    """
    live = [(i, g) for i, g in enumerate(groups) if g.buckets]
    if not live or not all(_group_exhausted(g) for _, g in live):
        return set()
    known = [(rec, i) for i, g in live if (rec := _group_recovery(g)) is not None]
    if not known:
        return {i for i, _ in live}
    earliest = min(rec for rec, _ in known)
    return {i for rec, i in known if rec == earliest}


def to_account_usage_snapshot(
    usage: SubscriptionUsage, account: Any = None, *, identity: bool = True
) -> AccountUsageSnapshot:
    """Convert SubscriptionUsage into a Hermes AccountUsageSnapshot.

    With an ``account`` the title carries its label (so /usage and the status bar show who
    is serving) and ``identity`` is a non-secret per-account id. ``identity=False`` leaves it
    unset: core files a per-pool-row snapshot under the snapshot's own identity when it has one,
    which would put it in a slot the picker never reads.
    """
    windows: list[AccountUsageWindow] = []
    account_scoped = _account_scoped_groups(usage.groups)
    for index, group in enumerate(usage.groups):
        scope = "account" if index in account_scoped else "model"
        for bucket in group.buckets:
            used_percent = max(0.0, min(100.0, (1.0 - bucket.remaining_fraction) * 100.0))
            label = _window_label(group.name, bucket.window)
            windows.append(
                AccountUsageWindow(
                    label=label,
                    used_percent=used_percent,
                    reset_at=bucket.reset_at,
                    scope=scope,
                )
            )

    if account is None:
        return AccountUsageSnapshot(
            provider="antigravity-subscription-directsdk",
            source="agy_cli",
            fetched_at=usage.fetched_at,
            title="Antigravity subscription",
            windows=tuple(windows),
            raw=usage.raw,
        )
    return AccountUsageSnapshot(
        provider="antigravity-subscription-directsdk",
        source="agy_cli",
        fetched_at=usage.fetched_at,
        title=f"Antigravity subscription ({account.label})",
        windows=tuple(windows),
        identity=f"antigravity-account:{account.label}" if identity else None,
        raw=usage.raw,
    )


def get_account_usage_snapshot(
    force_refresh: bool = False, account: Any = _AMBIENT
) -> AccountUsageSnapshot | None:
    """Official Hermes account usage entrypoint for ProviderProfile.fetch_account_usage."""
    scope = _scope(account)
    if scope is _BLOCKED:
        return None
    if scope is None:
        usage = fetch_subscription_usage(force_refresh=force_refresh)
        if usage is None:
            return None
        return to_account_usage_snapshot(usage)
    usage = fetch_subscription_usage(force_refresh=force_refresh, account=scope)
    if usage is None:
        return None
    return to_account_usage_snapshot(usage, account=scope)


def get_row_usage_snapshot(label: str, force_refresh: bool = False) -> AccountUsageSnapshot | None:
    """Quota of the registered, signed-in account ``label``, for the picker's per-pool-row request.

    Core asks once per pool row with that row's token, which names the account (accounts.placeholder_for).
    Never answers for a different account: an unregistered, unsigned or unreadable one returns None.
    The snapshot carries no identity, so core files it under the row's own id.
    """
    try:
        if label not in {a.label for a in _accounts.list_accounts()}:
            return None
    except _accounts.AccountError:
        return None
    account = _accounts.Account(label)
    if not _accounts.has_token(account):
        return None
    usage = fetch_subscription_usage(force_refresh=force_refresh, account=account)
    if usage is None:
        return None
    return to_account_usage_snapshot(usage, account=account, identity=False)


def render_usage_text(usage: SubscriptionUsage) -> str:
    """Render structured, human-readable quota text for agent tool and slash command.

    Displays groups (Gemini Models / Claude and GPT models), percentage remaining
    and used for 5-hour and weekly limits, reset times, and countdowns.
    """
    if not usage or not usage.groups:
        return "No Antigravity subscription quota data available."

    lines = ["Antigravity Subscription Quota:"]
    now = datetime.now(timezone.utc)

    for group in usage.groups:
        lines.append(f"\n{group.name}:")
        if not group.buckets:
            lines.append("  • No quota buckets reported.")
            continue
        for bucket in group.buckets:
            pct_remaining = bucket.remaining_fraction * 100.0
            pct_used = max(0.0, 100.0 - pct_remaining)

            w = bucket.window.lower()
            if "5h" in w:
                window_display = "5-hour limit"
            elif "week" in w:
                window_display = "Weekly limit"
            else:
                window_display = f"{bucket.window} limit"

            countdown = format_countdown(bucket.reset_at, now)
            reset_str = format_reset_time(bucket.reset_at)

            if bucket.reset_at:
                reset_info = f"resets {countdown} ({reset_str})"
            else:
                reset_info = "reset time unknown"

            lines.append(
                f"  • {window_display}: {pct_remaining:.1f}% remaining ({pct_used:.1f}% used) • {reset_info}"
            )

    return "\n".join(lines)

