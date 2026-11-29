"""Model catalog mapping and reasoning effort resolution for Antigravity."""

from __future__ import annotations

import importlib
import os
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

try:
    from . import accounts as _accounts
except ImportError:
    import accounts as _accounts

logger = logging.getLogger(__name__)

# Efforts that `agy --effort` accepts, per base model. A model that agy lists
# as `<base>-low|medium|high` takes --effort; a model it lists by bare name
# does not (agy 1.2.x rejects --effort for those, and rejects a missing
# --effort for the others).
#
# `agy models` is the source of truth. This table only lets known models
# resolve without spawning a process, and covers the case where `agy models`
# fails. An empty tuple means "bare name, no --effort".
_KNOWN_EFFORTS: dict[str, tuple[str, ...]] = {
    # agy 1.5.16 lists -xhigh and accepts `--effort xhigh` for it.
    "gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
    "gemini-3.8-flash": ("low", "medium", "high"),
    "gemini-3.7-flash": ("low", "medium", "high"),
    "gemini-3.6-flash": ("low", "medium", "high"),
    "gemini-3.1-pro": ("low", "high"),
    "claude-sonnet-4-6": (),
    "claude-opus-4-6-thinking": (),
    "gpt-oss-120b": ("medium",),
}

_FALLBACK_MODELS = list(_KNOWN_EFFORTS)


def fallback_rows() -> list[str]:
    """The built-in fallback catalog, marked as a placeholder when Hermes can say so.

    Hermes' provider-catalog cache treats a plain list as authoritative: it stores it
    under the normal provider TTL and overwrites whatever the account really listed.
    Answering a failed ``agy models`` probe with a plain list therefore pinned the
    ``/model`` picker to these legacy families for hours after one transient failure,
    until somebody ran ``/model --refresh`` — the account's real catalog (with the
    current families) was still on disk but had been replaced by the fallback.

    ``CuratedFallbackModels`` is the marker core understands
    (``hermes_cli/models.py::_live_result_entry``): a marked row never
    replaces a verified one for the same credentials, and when it is stored
    it expires on the short fallback TTL (~60s) instead of the full provider
    TTL. On a core without the marker the plain list keeps the old behaviour.
    """
    marker = _fallback_marker()
    if marker is None:
        return list(_FALLBACK_MODELS)
    return marker(_FALLBACK_MODELS)


def _fallback_marker() -> type | None:
    """The marker class Hermes' catalog cache honours, or None on a core without it.

    It lives in ``hermes_cli.models_catalog_static`` since 2026-10-02 and in
    ``hermes_cli.models`` on the cores between 2026-09-23 and that date.
    """
    for module_name in ("hermes_cli.models_catalog_static", "hermes_cli.models"):
        try:
            marker = getattr(importlib.import_module(module_name), "CuratedFallbackModels", None)
        except Exception:  # a core without that module
            continue
        if isinstance(marker, type):
            return marker
    return None


_MODEL_ALIASES = {
    "default": "gemini-3.8-flash",
    "flash": "gemini-3.8-flash",
    "gemini-flash": "gemini-3.8-flash",
    "gemini-3.8": "gemini-3.8-flash",
    "pro": "gemini-3.1-pro",
    "gemini-pro": "gemini-3.1-pro",
    "gemini-3.1": "gemini-3.1-pro",
    "sonnet": "claude-sonnet-4-6",
    "claude-sonnet": "claude-sonnet-4-6",
    "claude-sonnet-5-5": "claude-sonnet-4-6",
    "opus": "claude-opus-4-6-thinking",
    "claude-opus": "claude-opus-4-6-thinking",
    "claude-opus-5-5": "claude-opus-4-6-thinking",
}

# Effort suffixes agy appends to a base model id. `-xhigh` is a level of its
# own above `high`: issue #47 took it for a listing duplicate of `-high`, but
# agy 1.5.16 accepts `--effort xhigh` for gemini-4-hydrogen and thinks about
# 75% longer than at `high` on the same prompt. A model agy lists without it
# maps a request for it to `high` (`_nearest_effort`).
_EFFORT_SUFFIXES = (
    ("-xhigh", "xhigh"),
    ("-high", "high"),
    ("-medium", "medium"),
    ("-low", "low"),
)
_EFFORT_RANK = {"low": 0, "medium": 1, "high": 2, "xhigh": 3}

_SPINNER_CHARS = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_SKIP_LINE_PREFIXES = ("error:", "usage:", "available models:", "warning:", "--")

# A successful `agy models` result is reused for this long. Short enough that a
# family agy added, renamed or moved to another effort set stops resolving
# through the heuristics within minutes, not an hour.
_CATALOG_TTL_SECONDS = 900.0
_CATALOG_FAILURE_TTL_SECONDS = 60.0
# A model the cached snapshot does not list triggers one re-probe at most this
# often, so a mistyped name still costs no process spawn per request.
_CATALOG_UNKNOWN_REPROBE_SECONDS = 60.0
# The picker's refresh reuses a snapshot this fresh, so parallel callers (several windows, a refresh loop)
# cost one `agy models` per account, not one per caller.
_PICKER_REUSE_SECONDS = 30.0
_catalog_lock = threading.Lock()  # the upstream (no account) slot
# One lock per account: probing one account must not queue behind another's `agy models` (up to 15 s each),
# or a cold picker open with N accounts would cost the sum of N spawns.
_account_locks: dict[str, threading.Lock] = {}
_account_locks_guard = threading.Lock()
# (expires_at, catalog, probed_at) on the monotonic clock.
_catalog_cache: tuple[float, dict[str, tuple[str, ...]], float] | None = None
_catalog_warned_at = float("-inf")

# Account mode: one snapshot per registered account, keyed by label, so a catalog
# probed for one account is never served for another. The default slot above stays
# the upstream single-account cache and is used only when no account is selected.
_account_catalog_cache: dict[str, tuple[float, dict[str, tuple[str, ...]], float]] = {}

# Scope arguments: ``_AMBIENT`` resolves the selection now (Hermes-side callers that
# have no client), an Account scopes to that account, None is upstream behaviour.
_AMBIENT = object()
# The selected account cannot be used (unknown label, unreadable pool): no probe, no snapshot.
_BLOCKED = object()


def _scope(account: Any) -> Any:
    """Account, None (upstream single account) or _BLOCKED for the given scope argument."""
    if account is _AMBIENT:
        try:
            return _accounts.resolve_selected()
        except _accounts.AccountError:
            logger.debug("Antigravity account selection unusable; no catalog", exc_info=True)
            return _BLOCKED
    return account


def _lock_for(scope: Any) -> threading.Lock:
    if scope is None:
        return _catalog_lock
    with _account_locks_guard:
        return _account_locks.setdefault(scope.label, threading.Lock())


def _get_cache(scope: Any):
    if scope is None:
        return _catalog_cache
    if scope is _BLOCKED:
        return None
    return _account_catalog_cache.get(scope.label)


def _set_cache(scope: Any, value) -> None:
    global _catalog_cache
    if scope is None:
        _catalog_cache = value
    elif scope is not _BLOCKED:
        _account_catalog_cache[scope.label] = value


def _normalize_effort(effort: str | None) -> str | None:
    if not effort:
        return None
    e = str(effort).strip().lower()
    if e in ("none", "off", "minimal"):
        return "low"
    if e in ("xhigh", "max", "ultra"):
        # The strongest level agy takes. A model without it gets `high`
        # from `_nearest_effort`, as before.
        return "xhigh"
    if e in ("low", "medium", "high"):
        return e
    return "medium"


class UnknownModelError(ValueError):
    """The requested model id is not one this account (or the default login) can serve.

    Raised before any agy process is started. The wording contains "unknown model", which Hermes'
    error classifier reads as a permanent model-not-found error, so its retry ladder does not
    engage (it only retries transient verdicts).
    """

    code = "unknown_model"

    def __init__(
        self, model: str, account_label: str | None, available: list[str], live: bool = True
    ) -> None:
        who = f'Antigravity account "{account_label}"' if account_label else "the default Antigravity login"
        shown = ", ".join(available[:12]) + (", ..." if len(available) > 12 else "")
        if live:
            message = (
                f'Unknown model "{model}" for {who}: it is not in that login\'s model list'
                f"{f' ({shown})' if shown else ''}. Pass -m with one of those."
            )
        else:
            message = (
                f'Unknown model "{model}": it is not a known Antigravity model (built-in list'
                f"{f': {shown}' if shown else ''}) and the model list of {who} could not be read. "
                "Pass -m with one of those."
            )
        super().__init__(message)
        self.model = model
        self.account_label = account_label
        self.live = live


def split_effort_suffix(model: str) -> tuple[str, str | None]:
    """Split `gemini-3.8-flash-high` into (`gemini-3.8-flash`, `high`).

    A trailing `-xhigh` splits as the `xhigh` effort, so `gemini-4-hydrogen-xhigh`
    groups into its base model instead of surfacing as a bare-name model.
    """
    for suffix, effort in _EFFORT_SUFFIXES:
        if model.endswith(suffix):
            return model[: -len(suffix)], effort
    return model, None


def parse_catalog(text: str) -> dict[str, tuple[str, ...]]:
    """Group `agy models` output as {base model: supported efforts}.

    `gemini-3.8-flash-{low,medium,high}` becomes one `gemini-3.8-flash` entry
    with three efforts; an id with no effort suffix maps to an empty tuple.
    A trailing `-xhigh` groups into its base as the `xhigh` effort, so
    `gemini-4-hydrogen-xhigh` never surfaces as a separate bare-name model.
    Insertion order follows the order agy printed the models in.
    """
    grouped: dict[str, list[str]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "fetching" in line.lower() or line.startswith(_SPINNER_CHARS):
            continue
        lower_line = line.lower()
        if any(lower_line.startswith(prefix) for prefix in _SKIP_LINE_PREFIXES):
            continue
        model_id = line.split()[0]
        if "@" in model_id:
            # "@" separates a model from its account in "<model>@<label>" ids: an agy id with one would be
            # ambiguous there, so it gets no row.
            logger.warning("Dropping agy model id %r: it contains \"@\"", model_id)
            continue
        if not re.match(r"^[a-zA-Z0-9_\-\.]+$", model_id):
            continue
        base, effort = split_effort_suffix(model_id)
        efforts = grouped.setdefault(base, [])
        if effort and effort not in efforts:
            efforts.append(effort)
    return {
        base: tuple(sorted(efforts, key=_EFFORT_RANK.__getitem__))
        for base, efforts in grouped.items()
    }


def _run_models_probe(scope: Any, timeout: float):
    """Run `agy models`. In account mode it runs in an isolated HOME holding only that account's token."""
    try:
        from .process import _no_tty, _no_window, build_child_env, resolve_agy_command, setup_isolated_home
    except ImportError:
        from process import _no_tty, _no_window, build_child_env, resolve_agy_command, setup_isolated_home

    if scope is None:
        return subprocess.run(
            [resolve_agy_command(), "models"],
            capture_output=True,
            text=True,
            timeout=timeout,
            **_no_tty(),
            **_no_window(),
        )
    if not _accounts.has_token(scope):
        raise RuntimeError(f'account "{scope.label}" has no sign-in')
    tmp_dir = tempfile.mkdtemp(prefix="hermes_agy_models_")
    try:
        isolated_home, _ = setup_isolated_home(tmp_dir, config_dir=scope.config_dir)
        return subprocess.run(
            [resolve_agy_command(), "models"],
            env=build_child_env(isolated_home, account_mode=True),
            cwd=tmp_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            **_no_tty(),
            **_no_window(),
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def load_catalog(
    timeout: float = 15.0,
    *,
    only_if_stale: bool = False,
    max_age: float | None = None,
    account: Any = _AMBIENT,
) -> dict[str, tuple[str, ...]]:
    """Run `agy models`, cache the parsed result, and return it.

    Returns an empty dict when agy is missing, slow, or prints nothing usable.
    Failures are cached briefly so an absent agy does not cost a process
    spawn per request, and are logged at `warning` once per failure window
    (the traceback stays at `debug`). With `only_if_stale`, a thread that
    waited on the lock reuses the result the previous holder just cached
    instead of spawning agy again; `max_age` makes it re-probe a snapshot
    probed longer ago than that.

    A failed probe keeps the last good snapshot in the cache (under the
    failure TTL), so effort resolution keeps answering from the account's
    real catalog instead of the built-in table while agy is unavailable.

    ``account`` scopes the probe and the cache to one registered account (an
    Account), to upstream behaviour (None), or, by default, to whatever the
    selection is right now. An unusable selection returns {} and never probes.
    """
    global _catalog_warned_at
    scope = _scope(account)
    if scope is _BLOCKED:
        return {}

    with _lock_for(scope):
        if only_if_stale:
            fresh = _cached_catalog(max_age=max_age, account=scope)
            if fresh is not None:
                return fresh
        previous = _get_cache(scope)
        try:
            res = _run_models_probe(scope, timeout)
            catalog = parse_catalog(res.stdout)
            failure = "" if catalog else f"exit {res.returncode}, no model ids in output"
        except Exception as exc:
            catalog = {}
            failure = str(exc) or type(exc).__name__
            logger.debug("Antigravity model catalog probe failed", exc_info=True)
        now = time.monotonic()
        if catalog:
            _set_cache(scope, (now + _CATALOG_TTL_SECONDS, catalog, now))
            return catalog
        if now - _catalog_warned_at >= _CATALOG_FAILURE_TTL_SECONDS:
            _catalog_warned_at = now
            logger.warning(
                "Antigravity model catalog unavailable (%s); serving built-in fallback, "
                "retrying in %ss",
                failure,
                int(_CATALOG_FAILURE_TTL_SECONDS),
            )
        kept = previous[1] if previous is not None and previous[1] else {}
        _set_cache(scope, (now + _CATALOG_FAILURE_TTL_SECONDS, kept, now))
        return catalog


def account_model_rows(timeout: float = 15.0) -> list[str]:
    """``<agy model id>@<label>`` rows: one block per signed-in account, from that account's OWN `agy models`.

    Only with two or more registered accounts (one account keeps bare ids; ``m@L`` typed still resolves).
    Accounts are probed in parallel, each under its own lock and cache. No rows for an account that has no
    sign-in, whose probe failed with no earlier snapshot, or whose label the desktop would fold
    (``-fast``, ``-<8 digits>``). With ANTIGRAVITY_CONFIG_DIR set there are none (accounts are ignored);
    with ANTIGRAVITY_ACCOUNT set only that account's. Never a built-in list under an account's label and
    never another account's list. An agy id that contains "@" is dropped with a warning.
    """
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        return []
    try:
        registered = _accounts.list_accounts()
    except _accounts.AccountError:
        return []
    if len(registered) < 2:
        return []
    override = os.environ.get("ANTIGRAVITY_ACCOUNT", "").strip()
    candidates = [
        a
        for a in registered
        if (not override or a.label == override) and _accounts.is_row_safe(a.label) and _accounts.has_token(a)
    ]
    if not candidates:
        return []
    from concurrent.futures import ThreadPoolExecutor

    def probe(account: Any) -> dict[str, tuple[str, ...]]:
        try:
            return load_catalog(timeout=timeout, only_if_stale=True, max_age=_PICKER_REUSE_SECONDS, account=account)
        except Exception:  # one account's failure must not hide the others
            logger.debug("Antigravity catalog probe for account %s failed", account.label, exc_info=True)
            return {}

    with ThreadPoolExecutor(max_workers=len(candidates), thread_name_prefix="agy-models") as pool:
        catalogs = list(pool.map(probe, candidates))
    rows: list[str] = []
    for account, catalog in zip(candidates, catalogs):
        for base in catalog:  # agy's order
            if "@" in base:
                logger.warning("Dropping agy model id %r for account %s: it contains \"@\"", base, account.label)
                continue
            rows.append(f"{base}@{account.label}")
    return rows


def _cached_catalog(*, max_age: float | None = None, account: Any = _AMBIENT) -> dict[str, tuple[str, ...]] | None:
    """The cached catalog while it is unexpired and, with `max_age`, recently probed."""
    cache = _get_cache(_scope(account))
    if cache is None:
        return None
    now = time.monotonic()
    if now >= cache[0]:
        return None
    if max_age is not None and len(cache) > 2 and now - cache[2] >= max_age:
        return None
    return cache[1]


def _unknown_probe_due(account: Any = _AMBIENT) -> bool:
    """True when the cached snapshot is older than the unknown-model re-probe interval."""
    cache = _get_cache(_scope(account))
    if cache is None or len(cache) < 3:
        return False
    return time.monotonic() - cache[2] >= _CATALOG_UNKNOWN_REPROBE_SECONDS


def model_efforts(base_model: str, *, refresh: bool = True, account: Any = _AMBIENT) -> tuple[str, ...] | None:
    """Efforts agy accepts for `base_model`; () means bare name, None means unknown.

    Order: a fresh `agy models` result, then the built-in table, then (when
    `refresh` is true) a new `agy models` call. While a cached result is
    fresh, a model it does not list is not looked up again until the cache
    expires, so an unknown name costs no process spawn per request.
    """
    scope = _scope(account)
    cached = _cached_catalog(account=scope)
    if cached is not None and base_model in cached:
        return cached[base_model]
    if base_model in _KNOWN_EFFORTS:
        return _KNOWN_EFFORTS[base_model]
    if refresh and cached is None:
        return load_catalog(only_if_stale=True, account=scope).get(base_model)
    return None


def _heuristic_efforts(base_model: str, has_suffix: bool) -> tuple[str, ...]:
    """Efforts for a model that neither agy nor the built-in table lists."""
    if base_model.startswith("gemini-") and "pro" in base_model:
        return ("low", "high")
    if base_model.startswith("gemini-") and "flash" in base_model:
        return ("low", "medium", "high")
    # A suffixed id is an effort variant; a bare unknown id takes no --effort.
    return ("low", "medium", "high") if has_suffix else ()


def _nearest_effort(requested: str, supported: tuple[str, ...]) -> str:
    """Closest supported effort; on a tie the stronger one wins."""
    target = _EFFORT_RANK[requested]
    return min(
        supported,
        key=lambda e: (abs(_EFFORT_RANK[e] - target), -_EFFORT_RANK[e]),
    )


def resolve_model_alias(
    model: str, catalog: dict[str, tuple[str, ...]] | None = None
) -> str:
    """Resolve user alias to concrete base model, prioritizing the live agy catalog."""
    m = (model or "gemini-3.8-flash").strip()
    lower_m = m.lower()

    if catalog:
        # Exact match or base match already exists in catalog
        if lower_m in catalog:
            return lower_m
        base, suffix = split_effort_suffix(lower_m)
        if base in catalog:
            return lower_m

        lookup_term = "flash" if base == "default" else base

        # Dynamic family matching against whatever models agy actually returned
        family_keywords = {
            ("sonnet", "claude-sonnet"): "sonnet",
            ("opus", "claude-opus"): "opus",
            ("pro", "gemini-pro", "gemini-3.1"): "pro",
            ("flash", "gemini-flash", "gemini-3.8"): "flash",
            ("gpt", "gpt-oss", "oss"): "gpt",
        }
        for triggers, kw in family_keywords.items():
            if lookup_term in triggers:
                matches = [k for k in catalog if kw in k.lower()]
                if matches:
                    # Sort descending so newer versions win if multiple exist (5-5 before 4-6, 3.8 before 3.7)
                    best = sorted(matches, reverse=True)[0]
                    return f"{best}-{suffix}" if suffix else best

        # General substring match against catalog
        matches = [k for k in catalog if lookup_term in k.lower()]
        if matches:
            best = sorted(matches, reverse=True)[0]
            return f"{best}-{suffix}" if suffix else best

        # Check explicit fallback aliases if not matched dynamically in catalog
        if lookup_term in _MODEL_ALIASES:
            aliased = _MODEL_ALIASES[lookup_term]
            if aliased in catalog:
                return f"{aliased}-{suffix}" if suffix else aliased

    base, suffix = split_effort_suffix(lower_m)
    fallback = _MODEL_ALIASES.get(base, base)
    if suffix and fallback != base:
        return f"{fallback}-{suffix}"
    return _MODEL_ALIASES.get(lower_m, m)


def resolve_model_and_effort(
    model: str | None,
    reasoning_effort: str | None = None,
    account: Any = _AMBIENT,
) -> tuple[str, str | None]:
    """Map user/hermes model request to concrete CLI model ID and effort level.

    Returns (model id, effort). The effort is None for models that agy selects
    by bare name; the client then omits --effort.
    """
    raw_model = str(model or "gemini-3.8-flash").strip()
    scope = _scope(account)
    catalog = _cached_catalog(account=scope)
    if catalog is None:
        catalog = load_catalog(only_if_stale=True, account=scope)

    # agy ids are lower case; fold the case here so a list and no list treat "Gemini-3.8-Flash" alike.
    m = resolve_model_alias(raw_model, catalog).lower()

    base_model, suffix_effort = split_effort_suffix(m)
    supported = model_efforts(base_model, refresh=False, account=scope)
    if supported is None and _unknown_probe_due(scope):
        # The warm snapshot predates this model: agy may have added the family.
        load_catalog(only_if_stale=True, max_age=_CATALOG_UNKNOWN_REPROBE_SECONDS, account=scope)
        base_model, suffix_effort = split_effort_suffix(
            resolve_model_alias(raw_model, _cached_catalog(account=scope)).lower()
        )
        supported = model_efforts(base_model, refresh=False, account=scope)
    if supported is None:
        live = _cached_catalog(account=scope) or catalog
        # A model neither agy's list nor the built-in table knows would only make agy exit and the
        # first write to it fail. With a live list that settles it; without one (agy models is
        # unavailable) only the Gemini and Claude families are given the benefit of the doubt.
        if scope is not _BLOCKED and (live or not base_model.startswith(("gemini-", "claude-"))):
            raise UnknownModelError(
                raw_model,
                getattr(scope, "label", None),
                sorted(live) if live else sorted(_KNOWN_EFFORTS),
                live=bool(live),
            )
        supported = _heuristic_efforts(base_model, suffix_effort is not None)
    if not supported:
        return base_model, None

    # Resolve effort: explicit argument > model suffix > config setting > default
    effort = _normalize_effort(reasoning_effort)
    if not effort and suffix_effort:
        effort = suffix_effort
    if not effort:
        try:
            from hermes_cli.config import load_config_readonly
            cfg_effort = load_config_readonly().get("agent", {}).get("reasoning_effort")
            effort = _normalize_effort(cfg_effort)
        except Exception:
            pass
    if not effort:
        effort = "medium"

    concrete_effort = _nearest_effort(effort, supported)
    return f"{base_model}-{concrete_effort}", concrete_effort
