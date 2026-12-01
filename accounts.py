"""Multiple Antigravity accounts on the native Hermes credential pool.

Each account is one row of the provider's credential pool (``hermes auth list``).
The row holds only a label and a placeholder token; the Google sign-in lives in a
private account home that ``agy`` itself writes (``~/.agy-accounts/<label>/``).
Hermes owns add, list, priority and remove. The account served is the pool's priority-0
row, or the one named by ``ANTIGRAVITY_ACCOUNT``.

Removing any account (active or not) needs a new explicit choice before anything is
served. Hermes renumbers the pool on a removal, so the next row can become priority 0
without anyone choosing it. A small marker file in the Hermes home (one per profile; labels only,
mode 0600) records the selected account and the labels registered when it was confirmed;
if one of those labels is gone, SelectionRequired is raised until the user runs
``hermes auth refresh <provider> <label>`` (the label at priority 0). The ``ANTIGRAVITY_ACCOUNT``
override serves its own account for that session but does not clear a pending removal.

Fail closed: once at least one account is registered, a request is served by the
selected account's own token or it fails. It is never served by another row, by the
host default login, by ``/root`` or by a keyring session. With no account registered
nothing here applies and the plugin behaves as upstream.

Each account row carries its own non-secret placeholder token, ``<provider>:<label>``: core
tells pool rows apart by a hash of the token, so rows sharing one placeholder would count as a
single account in the desktop picker, and the placeholder also tells the quota hook which account
core is asking about. Rows written before that are migrated once (see migrate_placeholders).

No token content is read here. Paths are derived from the validated label only: a row's
stored ``home`` is display metadata and is never trusted.
"""

from __future__ import annotations

import collections
import contextlib
import json
import logging
import os
import re
import stat
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

try:
    from .process import _TOKEN_FILENAMES, _is_existing_file
except ImportError:
    from process import _TOKEN_FILENAMES, _is_existing_file

try:
    import fcntl
except ImportError:  # Windows: no advisory lock; the marker write is still atomic
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

PROVIDER_NAME = "antigravity-subscription-directsdk"
# Marks the pool rows that are accounts. Rows from any other source are ignored.
ACCOUNT_SOURCE = "manual:antigravity-account"
# The pool wants a token string; these are placeholders, not credentials. Rows written before
# per-account placeholders all carried the bare provider name (PLACEHOLDER_TOKEN).
PLACEHOLDER_TOKEN = PROVIDER_NAME
_PLACEHOLDER_PREFIX = PROVIDER_NAME + ":"

_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# The desktop folds "<id>-fast" into "<id>" (its fast toggle) and drops "<id>-<8 digits>" when "<id>"
# exists. With model ids "<model>@<label>" a label ending that way would make one account's row the
# "fast" variant of another's, and a click would cross accounts. Such labels get no model rows.
_ROW_UNSAFE_LABEL_RE = re.compile(r"(?:-fast|-\d{8})$", re.IGNORECASE)
_warned_config_dir = False


class AccountError(RuntimeError):
    """Base of every typed account error. ``code`` is stable for callers and tests."""

    code = "account_error"


class InvalidLabel(AccountError, ValueError):
    code = "invalid_label"


class UnknownAccount(AccountError):
    code = "unknown_account"


class NoAccountSelected(AccountError):
    code = "no_account_selected"


class AccountNotSignedIn(AccountError):
    code = "account_not_signed_in"


class AccountPoolError(AccountError):
    code = "account_pool_error"


class SelectionRequired(AccountError):
    """The active row was not chosen by the user (its predecessor was removed)."""

    code = "selection_required"


class SelectionStateError(AccountError):
    """The selection marker cannot be written or cleared (for example a directory sits in its place)."""

    code = "selection_state_error"


class InvalidModelAccount(AccountError, ValueError):
    """The account part of a model id ``<model>@<label>`` is malformed.

    The wording says "unknown model", which Hermes' error classifier reads as a permanent
    model-not-found error, so its retry ladder stays out.
    """

    code = "invalid_model_account"


class AccountConflict(AccountError):
    """Two explicit selectors name different accounts (or the config dir excludes accounts).

    A request must never be served by something other than what it names, so this is an error,
    not a precedence rule.
    """

    code = "account_conflict"


class AntigravityQuotaError(AccountError):
    """One account is out of quota (429) or credits. Names the account; never carries a credential.

    Hermes' pool blames the entry it dispatched, not the ``@label`` account that answered, so this
    error's classify verdict is one the pool does not act on (see ``_classify_antigravity_error``).
    ``detail`` is agy's redacted log text, kept for diagnostics and out of ``str()``.
    """

    code = "antigravity_quota"

    def __init__(
        self, account_label: str, model: str, detail: str = "", *, pinned: bool = False, checked_ago: float | None = None
    ):
        self.account_label = account_label
        self.model = model
        self.detail = detail
        reset = re.search(r"resets? in (\d+h)?(\d+m)?(\d+(?:\.\d+)?s)?", detail or "", re.IGNORECASE)
        when = f"; resets in {''.join(g for g in reset.groups() if g)}" if reset and any(reset.groups()) else ""
        # /antigravity use changes the default only: a fixed model@label request ignores it.
        other = (
            f"pick another account's row in the model picker, or /model {model}@<other-label>"
            if pinned
            else "pick another account in the model picker, or /antigravity use <other-label> "
            "(it switches the default for model names without @)"
        )
        if re.search(r"credits balance is too low|billing cap", detail or "", re.IGNORECASE):
            super().__init__(f"AI credits too low on account {account_label} for {model}. Add credits there, or {other}.")
        else:
            super().__init__(f"Antigravity account {account_label} is out of quota for {model}{when}. {other[0].upper()}{other[1:]}.")
        if checked_ago is not None:
            self.args = (f"{self.args[0]} (not re-sent; checked {int(checked_ago)} s ago)",)


# A confirmed quota/credits error on (account, model) is remembered for QUOTA_LATCH_SECONDS, so the
# retry loop and the continuation request core sends after partial text are refused locally instead of
# starting agy again. In memory only; a restart forgets it, which is the safe direction.
QUOTA_LATCH_SECONDS = 60.0
# Internal key of the login no registered account serves (legacy default login and the
# ANTIGRAVITY_CONFIG_DIR override). Empty cannot be a label (validate_label needs 1+ characters),
# so it never collides with a registered one, including an account literally named "default".
DEFAULT_ACCOUNT_KEY = ""
DEFAULT_ACCOUNT_LABEL = "default"  # display only; never a latch key
_quota_latch: dict[tuple[str, str], tuple[float, str]] = {}
_quota_latch_lock = threading.Lock()
_quota_latch_clock = time.monotonic  # tests inject their own


def latch_quota(account_key: str, model: str, detail: str = "") -> None:
    """Remember a confirmed quota/credits error. The key is the internal account key (DEFAULT_ACCOUNT_KEY for the unregistered login) and the bare model id."""
    now = _quota_latch_clock()
    with _quota_latch_lock:
        for key in [k for k, (until, _d) in _quota_latch.items() if until <= now]:
            del _quota_latch[key]
        _quota_latch[(account_key, model)] = (now + QUOTA_LATCH_SECONDS, detail)


def latched_quota(account_key: str, model: str, *, pinned: bool = False) -> AntigravityQuotaError | None:
    """The typed error to raise instead of starting agy, or None when the pair is not latched."""
    now = _quota_latch_clock()
    with _quota_latch_lock:
        hit = _quota_latch.get((account_key, model))
        if hit is None:
            return None
        until, detail = hit
        if until <= now:
            del _quota_latch[(account_key, model)]
            return None
    return AntigravityQuotaError(
        account_key or DEFAULT_ACCOUNT_LABEL,
        model,
        detail,
        pinned=pinned,
        checked_ago=QUOTA_LATCH_SECONDS - (until - now),
    )


class MigrationError(AccountError):
    """Rewriting the placeholder tokens failed; the pool was left as it was."""

    code = "placeholder_migration_failed"


class UnsafeAccountDir(AccountError):
    code = "unsafe_account_dir"


@dataclass(frozen=True)
class Account:
    """One registered account. Everything is derived from the validated label."""

    label: str

    @property
    def home(self) -> Path:
        return account_home(self.label)

    @property
    def config_dir(self) -> Path:
        return account_config_dir(self.label)


def validate_label(label: Any) -> str:
    """Return ``label`` if it is a safe directory name, else raise InvalidLabel."""
    if (
        not isinstance(label, str)
        or not _LABEL_RE.fullmatch(label)
        or label.startswith((".", "-"))
    ):
        raise InvalidLabel(
            "Account label must be 1-64 characters of letters, digits, '.', '_' or '-', "
            "and must not start with '.' or '-'."
        )
    return label


def is_row_safe(label: str) -> bool:
    """True when ``<model>@<label>`` rows cannot be folded together by the desktop's family collapse."""
    return not _ROW_UNSAFE_LABEL_RE.search(label)


def split_model_id(raw: Any) -> tuple[str, str | None]:
    """Split ``<agy model id>@<label>`` at the LAST ``@`` of the raw string (labels keep their case).

    No ``@`` returns ``(model, None)``. An empty model, a second ``@`` in the model part or an invalid label
    raises InvalidModelAccount. ``@`` is outside the label alphabet, so the split is unambiguous.
    """
    text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
    if "@" not in text:
        return text, None
    model, _, label = text.rpartition("@")
    try:
        if not model or "@" in model:
            raise InvalidLabel("model part")
        validate_label(label)
    except InvalidLabel:
        raise InvalidModelAccount(
            f'Unknown model "{text}": a model id with an account is "<model>@<label>", with one "@" and a '
            "valid account label (letters, digits, '.', '_' or '-')."
        ) from None
    return model, label


def strip_account(raw: Any) -> str:
    """The model id without its ``@<label>`` part, for hooks that must not fail on odd input."""
    text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
    try:
        return split_model_id(text)[0]
    except InvalidModelAccount:
        return text


def placeholder_for(label: str) -> str:
    """The non-secret pool token of one account row: provider and label, stable and distinct."""
    return _PLACEHOLDER_PREFIX + validate_label(label)


def label_for_placeholder(token: Any) -> str | None:
    """The label a placeholder names, or None when ``token`` is not one of ours (or malformed)."""
    if not isinstance(token, str) or not token.startswith(_PLACEHOLDER_PREFIX):
        return None
    try:
        return validate_label(token[len(_PLACEHOLDER_PREFIX):])
    except InvalidLabel:
        return None


def accounts_root() -> Path:
    override = os.environ.get("ANTIGRAVITY_ACCOUNTS_DIR", "").strip()
    return Path(override) if override else Path.home() / ".agy-accounts"


def account_home(label: str) -> Path:
    return accounts_root() / validate_label(label)


def account_config_dir(label: str) -> Path:
    """Where agy keeps its state inside the account home (the layout setup_isolated_home already uses)."""
    return account_home(label) / ".gemini" / "antigravity-cli"


def _make_private_dir(path: Path, *, parents: bool = False) -> None:
    """Create ``path`` with mode 0700. An existing directory is left exactly as it is.

    A symlink is refused, so a chmod or a sign-in can never land in the link's target.
    """
    if path.is_symlink():
        raise UnsafeAccountDir(f"{path} is a symlink; refusing to use it as an Antigravity accounts directory.")
    if path.exists():
        if not path.is_dir():
            raise UnsafeAccountDir(f"{path} exists and is not a directory.")
        return
    path.mkdir(parents=parents)
    os.chmod(path, stat.S_IRWXU)


def ensure_account_home(label: str) -> Path:
    """Create the private account home (mode 0700) and return it.

    Only directories created here get their mode set; an existing accounts directory is
    never chmod-ed, and a symlinked directory is refused.
    """
    home = account_home(label)
    _make_private_dir(accounts_root(), parents=True)
    _make_private_dir(home)
    return home


_MARKER_FILE = "antigravity-selected.json"


def _hermes_home() -> Path:
    """The Hermes home (profile) the credential pool belongs to, by Hermes' own helper."""
    try:
        from hermes_constants import get_hermes_home
    except ImportError:  # not under Hermes
        return Path(os.environ.get("HERMES_HOME", "").strip() or Path.home() / ".hermes")
    return Path(get_hermes_home())


def selection_marker_path() -> Path:
    """One marker per Hermes home, next to the pool it describes (accounts dir is shared by profiles)."""
    return _hermes_home() / _MARKER_FILE


@contextlib.contextmanager
def _marker_lock(required: bool = True) -> Iterator[None]:
    """Exclusive lock around a read-modify-write of the marker, one lock per Hermes home.

    ``required=False`` (a request that only reads) proceeds without it if the lock file cannot be
    opened, so a read-only Hermes home does not stop serving; a writer fails with SelectionStateError.
    """
    lock_path = selection_marker_path().with_suffix(".lock")
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as exc:
        if fd is not None:
            os.close(fd)
            fd = None
        if required:
            raise SelectionStateError(f"Cannot lock the Antigravity selection file ({type(exc).__name__}).") from exc
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)  # closing releases the flock


def _read_marker() -> tuple[str, frozenset[str]] | None:
    """The marker as (selected label, labels known at that time), or None if absent or damaged."""
    path = selection_marker_path()
    try:
        if path.is_symlink() or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data["known"], list):
            return None
        selected = validate_label(data["selected"])
        known = frozenset(validate_label(x) for x in data["known"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (selected, known) if selected in known else None


def read_selected() -> str | None:
    """The label the user last selected, or None."""
    marker = _read_marker()
    return marker[0] if marker else None


def _write_marker(selected: str, known: Any) -> None:
    """Record the selected label and the registered labels seen then: labels only, mode 0600, atomic."""
    labels = sorted({validate_label(x) for x in known} | {validate_label(selected)})
    path = selection_marker_path()
    tmp = path.with_name(f"{_MARKER_FILE}.{uuid.uuid4().hex}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"selected": selected, "known": labels}, fh)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise SelectionStateError(
            f"Cannot record the Antigravity account selection at {path} ({type(exc).__name__}); "
            "fix or remove that path."
        ) from exc
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _clear_selected() -> None:
    try:
        selection_marker_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise SelectionStateError(
            f"Cannot clear the Antigravity account selection at {selection_marker_path()} "
            f"({type(exc).__name__}); fix or remove that path."
        ) from exc


def reset_selection() -> bool:
    """Return to single-account mode: drop the marker, but only when no account is registered.

    True if a marker was removed. With accounts registered it changes nothing.
    """
    with _marker_lock():
        if list_accounts() or not os.path.lexists(selection_marker_path()):
            return False
        _clear_selected()
        return True


def _read_pool() -> list[dict[str, Any]]:
    """The provider's pool rows exactly as core returns them (file order), or [] outside Hermes."""
    try:
        import hermes_cli  # noqa: F401
    except ImportError:  # not running under Hermes: no accounts feature
        return []
    try:
        from hermes_cli.auth import read_credential_pool
    except ImportError as exc:
        # Hermes is here but the reader moved or was renamed. Zero rows would mean upstream
        # single-account mode (the host login): that is the unselected-account case, so fail.
        raise AccountPoolError(
            "Hermes is installed but hermes_cli.auth.read_credential_pool is not available "
            "(a newer Hermes may have renamed it); refusing to serve an unselected account."
        ) from exc
    try:
        raw = read_credential_pool(PROVIDER_NAME)
    except Exception as exc:
        raise AccountPoolError(
            f"Cannot read the Hermes credential pool ({type(exc).__name__}); "
            "refusing to serve an unselected account."
        ) from exc
    return [r for r in raw if isinstance(r, dict)]


def _pool_rows() -> list[dict[str, Any]]:
    """Every row of the provider's pool, in priority order (ties keep file order)."""

    def priority(row: dict[str, Any]) -> int:
        value = row.get("priority")
        return value if isinstance(value, int) and not isinstance(value, bool) else 10**9

    return sorted(_read_pool(), key=priority)


def _rows() -> list[dict[str, Any]]:
    """The pool rows that are accounts, in priority order."""
    return [r for r in _pool_rows() if r.get("source") == ACCOUNT_SOURCE]


def _stale_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Account rows whose token is not their own placeholder (and whose label is usable)."""
    out = []
    for row in rows:
        if row.get("source") != ACCOUNT_SOURCE:
            continue
        try:
            wanted = placeholder_for(row.get("label"))
        except InvalidLabel:
            continue
        if row.get("access_token") != wanted:
            out.append(row)
    return out


def _store_owns_rows() -> bool:
    """True when this Hermes home's own store holds the provider's rows (not the global-root fallback)."""
    try:
        from hermes_cli.auth import _load_auth_store

        pool = (_load_auth_store() or {}).get("credential_pool")
    except Exception as exc:
        raise MigrationError(f"Cannot tell whose store holds the pool ({type(exc).__name__}); nothing was changed.") from exc
    rows = pool.get(PROVIDER_NAME) if isinstance(pool, dict) else None
    return isinstance(rows, list) and bool(rows)


def _migrate_locked() -> int:
    """migrate_placeholders without taking the selection lock (the caller holds it).

    The rewrite is one transaction with core's own pool writers: it runs under core's auth-store lock
    (reentrant, so ``write_credential_pool`` takes it again inside), from the re-read of the rows to the
    end of the rollback. Without it a ``hermes auth remove`` or ``priority`` landing between our read and
    our write was undone by the write, which put back the removed account or the old order. Lock order is
    the selection lock first, core's lock second, as in register_account.
    """
    if not _stale_rows(_read_pool()):
        return 0  # the hot path: nothing to migrate, nothing locked
    try:
        from hermes_cli.auth import _auth_store_lock, write_credential_pool
    except ImportError as exc:
        raise MigrationError("Hermes' pool lock or writer is not available; nothing was changed.") from exc
    try:
        with _auth_store_lock():
            return _migrate_under_store_lock(write_credential_pool)
    except AccountError:
        raise
    except Exception as exc:  # the lock timed out, or the store could not be read
        raise MigrationError(f"Cannot run the pool rewrite under core's lock ({type(exc).__name__}); nothing was changed.") from exc


def _migrate_under_store_lock(write_credential_pool: Any) -> int:
    raw = _read_pool()  # again, now that no core writer can move under us: the plan comes from this read
    stale = _stale_rows(raw)
    if not stale:
        return 0
    if not _store_owns_rows():
        # A profile that reads the global rows must not write them into its own store (that would fork
        # them and shadow the global ones). The owning home migrates them when it runs.
        logger.debug("Antigravity account rows come from the global root; placeholder migration skipped here.")
        return 0

    stale_ids = {id(row) for row in stale}
    planned = [
        {**row, "access_token": placeholder_for(row["label"])} if id(row) in stale_ids else row for row in raw
    ]
    # Only the token of an account row may differ from what is stored now.
    for before, after in zip(raw, planned):
        if {k: v for k, v in before.items() if k != "access_token"} != {k: v for k, v in after.items() if k != "access_token"}:
            raise MigrationError("Internal check failed: more than the token would change; nothing was changed.")

    def bases(rows: list[dict[str, Any]]) -> dict[str, tuple[Any, Any]]:
        return {r["id"]: (r.get("access_token"), r.get("refresh_token")) for r in rows if r.get("id")}

    try:
        write_credential_pool(PROVIDER_NAME, planned, token_bases=bases(raw))
        landed = _read_pool()
    except Exception as exc:
        raise MigrationError(f"Cannot rewrite the pool ({type(exc).__name__}); nothing was changed.") from exc
    if landed == planned:
        return len(stale)
    # The store does not read back as planned (a core change): put the old rows back, still under the lock.
    try:
        write_credential_pool(PROVIDER_NAME, raw, token_bases=bases(landed))
        restored = _read_pool() == raw
    except Exception:
        restored = False
    raise MigrationError(
        "The pool did not read back as planned after the placeholder rewrite; "
        + ("the previous rows were restored (rolled back)." if restored else "restoring the previous rows FAILED: check `hermes auth list`.")
    )


def migrate_placeholders() -> int:
    """Give every account row its own placeholder token. Returns how many rows were rewritten.

    One-time and idempotent: rows that already carry ``<provider>:<label>`` are not touched and the
    store is not rewritten when nothing is stale. Only the ``access_token`` of an account row
    (source ``manual:antigravity-account`` with a usable label) changes; ids, labels, priorities,
    order, extras and every non-account row stay byte-for-byte as stored. Fails closed: on any error
    the previous rows are left (or put back) and a MigrationError is raised. Rows a profile only
    reads from the global root are skipped, not copied.
    """
    with _marker_lock():
        return _migrate_locked()


_warned_migration = False


def _migrate_quietly() -> None:
    """For the request path: migrate if needed, and keep serving if it cannot (warn once)."""
    global _warned_migration
    try:
        _migrate_locked()
    except AccountError as exc:
        if not _warned_migration:
            _warned_migration = True
            logger.warning("Antigravity placeholder migration skipped: %s", exc)


def list_accounts() -> list[Account]:
    """Registered accounts in priority order. Rows with an invalid label are skipped."""
    out: list[Account] = []
    for row in _rows():
        try:
            out.append(Account(validate_label(row.get("label"))))
        except InvalidLabel:
            continue
    return out


def get_active() -> Account | None:
    """The account the pool puts first (priority 0), ignoring the session override and the marker.

    This is the row ``hermes auth list`` marks. None when no account is registered. If the
    pool's first row is not an account, nothing is active: raises NoAccountSelected.
    """
    rows = _pool_rows()
    if not any(r.get("source") == ACCOUNT_SOURCE for r in rows):
        return None
    first = rows[0]
    if first.get("source") != ACCOUNT_SOURCE:
        raise NoAccountSelected(
            f"The first row of `hermes auth list {PROVIDER_NAME}` is not an Antigravity account, "
            "so no account is active. Move one to the top: "
            f"hermes auth priority {PROVIDER_NAME} <label> 0"
        )
    try:
        return Account(validate_label(first.get("label")))
    except InvalidLabel as exc:
        raise NoAccountSelected(
            "The first Antigravity account row has an invalid label. "
            f"Fix it with `hermes auth list {PROVIDER_NAME}` and `hermes auth remove`."
        ) from exc


def get_selected() -> Account | None:
    """The priority-0 account, but only if the user chose it. None means upstream single-account mode.

    The marker holds the selected label and the labels that were registered when it was last
    confirmed. If any of those is gone from the pool, an account was removed (active or not):
    raise SelectionRequired, whichever row is priority 0 now. Only ``hermes auth refresh`` (or
    a first ``add``) clears that; a ``hermes auth priority`` switch does not. A switch with no
    removal pending is a choice and the marker follows it, as do newly added accounts.

    Upstream mode (None) needs no account rows AND no marker. A marker with no account rows
    means the last account was removed: that raises too, until ``hermes auth refresh <provider>``
    (no label) returns to single-account mode explicitly.
    """
    with _marker_lock(required=False):
        _migrate_quietly()
        active = get_active()
        if active is None:
            if os.path.lexists(selection_marker_path()):
                raise SelectionRequired(
                    "All Antigravity accounts were removed, so no account is selected and the host login is "
                    f"not used. Add one: hermes auth add {PROVIDER_NAME} --label <label>. Or return to "
                    f"single-account mode: hermes auth refresh {PROVIDER_NAME} (no label)."
                )
            return None
        registered = {a.label for a in list_accounts()}
        marker = _read_marker()
        if marker is None or marker[1] - registered:
            raise SelectionRequired(
                "No Antigravity account is selected: an account was removed, or no selection was recorded. "
                f"Registered: {', '.join(sorted(registered))}. "
                f"Pick one: hermes auth refresh {PROVIDER_NAME} <label> "
                "(the label must be at priority 0; move it first with "
                f"`hermes auth priority {PROVIDER_NAME} <label> 0`), or set ANTIGRAVITY_ACCOUNT=<label>."
            )
        if marker[0] != active.label or marker[1] != registered:
            try:
                _write_marker(active.label, registered)
            except SelectionStateError:
                logger.warning("Could not record the selected Antigravity account; serving the priority-0 row.")
        return active


def _confirm_locked(label: str) -> Account:
    """confirm_selected without taking the lock (the caller holds it)."""
    registered = {a.label for a in list_accounts()}
    if label not in registered:
        raise UnknownAccount(f'"{label}" is not a registered Antigravity account (see `hermes auth list {PROVIDER_NAME}`).')
    active = get_active()
    if active is None or active.label != label:
        raise AccountError(
            f'"{label}" is not at priority 0. Move it first: hermes auth priority {PROVIDER_NAME} {label} 0'
        )
    _write_marker(label, registered)
    return active


def confirm_selected(label: str) -> Account:
    """Record ``label`` as the user's explicit choice. It must be registered and at priority 0."""
    validate_label(label)
    with _marker_lock():
        return _confirm_locked(label)


def use_account(label: str) -> Account:
    """Make ``label`` the serving account in one step: ``hermes auth priority <provider> <label> 0`` plus
    ``hermes auth refresh <provider> <label>``.

    Naming a label is an explicit choice, so it also clears a pending removal exactly as refresh does.
    The priority move is core's own (``pool.move_entry``, the call behind ``hermes auth priority``).
    An unknown, non-account or signed-out label raises before anything is changed. Sessions that are
    already open keep the account they were created with (a client binds its account once).
    """
    validate_label(label)
    with _marker_lock():
        _migrate_quietly()
        if label not in {a.label for a in list_accounts()}:
            raise UnknownAccount(f'"{label}" is not a registered Antigravity account (see `hermes auth list {PROVIDER_NAME}`).')
        require_signed_in(Account(label))
        from agent.credential_pool import load_pool

        pool = load_pool(PROVIDER_NAME)
        # By exact label among account rows: core's target lookup would match an entry id first, and a
        # label may look like one.
        matches = [e for e in pool.entries() if e.source == ACCOUNT_SOURCE and e.label == label]
        if len(matches) != 1:
            raise AccountError(f'"{label}" does not match exactly one Antigravity account row; nothing was changed.')
        moved = pool.move_entry(matches[0].id, 0)
        if moved is None or moved.priority != 0:
            raise AccountError(f'Could not move "{label}" to priority 0; nothing else was changed.')
        return _confirm_locked(label)


def resolve_selected() -> Account | None:
    """The account that must serve requests, or None for upstream single-account behaviour.

    1. ``ANTIGRAVITY_CONFIG_DIR`` set: explicit upstream override, accounts are ignored.
    2. ``ANTIGRAVITY_ACCOUNT=<label>``: that registered account, or an error.
    3. Otherwise the priority-0 account if the user chose it (see get_selected); no
       registered account returns None.

    Raises an AccountError subclass for an unknown label, an unreadable pool, an unusable
    first row or a selection that is required. It never returns an account other than the selected one.
    """
    global _warned_config_dir
    wanted = os.environ.get("ANTIGRAVITY_ACCOUNT")
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        if not _warned_config_dir:
            _warned_config_dir = True
            logger.warning(
                "ANTIGRAVITY_CONFIG_DIR is set: it wins and the registered Antigravity accounts "
                "are ignored."
            )
        return None
    if wanted is not None and wanted.strip() != "":
        label = wanted
        try:
            validate_label(label)
        except InvalidLabel as exc:
            raise UnknownAccount("ANTIGRAVITY_ACCOUNT is not a valid account label.") from exc
        registered = {a.label for a in list_accounts()}
        if label not in registered:
            raise UnknownAccount(
                f'ANTIGRAVITY_ACCOUNT="{label}" is not a registered Antigravity account '
                f"(see `hermes auth list {PROVIDER_NAME}`)."
            )
        return Account(label)
    return get_selected()


RequestTarget = collections.namedtuple("RequestTarget", "account model")


def resolve_request(raw_model: Any) -> RequestTarget:
    """The account that must serve one request, and the model id without its account part.

    A bare id uses the default account exactly as ``resolve_selected`` does. ``<model>@<label>`` names the
    account: it is served for that request only, after the same checks as any account (registered plugin
    row, own sign-in, valid label). Nothing is written: no marker, no priority move, no migration, and a
    pending removal is neither cleared nor consulted, so bare ids keep failing until the user chooses.
    At most one explicit selector decides; two that disagree are an AccountConflict, never a precedence.
    """
    model, label = split_model_id(raw_model)
    if label is None:
        return RequestTarget(resolve_selected(), model)
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        raise AccountConflict(
            f'Model "{model}@{label}" names an account, but ANTIGRAVITY_CONFIG_DIR is set: it makes the plugin '
            "ignore registered accounts. Unset it, or use the model id without \"@\"."
        )
    override = os.environ.get("ANTIGRAVITY_ACCOUNT", "").strip()
    if override and override != label:
        raise AccountConflict(
            f'Model "{model}@{label}" names account "{label}", but ANTIGRAVITY_ACCOUNT="{override}" is set. '
            "Unset it, or ask for the account it names."
        )
    if label not in {a.label for a in list_accounts()}:
        raise UnknownAccount(
            f'Model "{model}@{label}" names account "{label}", which is not a registered Antigravity account '
            f"(see `hermes auth list {PROVIDER_NAME}`)."
        )
    return RequestTarget(require_signed_in(Account(label)), model)


def token_path(account: Account) -> Path | None:
    """The account's token file if present, searched only inside its own config dir."""
    for name in _TOKEN_FILENAMES:
        candidate = account.config_dir / name
        if _is_existing_file(candidate):
            return candidate
    return None


def has_token(account: Account) -> bool:
    path = token_path(account)
    if path is None:
        return False
    try:
        return path.stat().st_size > 10
    except OSError:
        return False


def require_signed_in(account: Account) -> Account:
    """Return ``account`` if it has a token of its own, else raise AccountNotSignedIn."""
    if not has_token(account):
        raise AccountNotSignedIn(
            f'Antigravity account "{account.label}" has no sign-in. '
            f"Run: hermes auth add {PROVIDER_NAME} --label {account.label}"
        )
    return account


def check_registrable(label: str) -> None:
    """Raise InvalidLabel if ``label`` is unusable as a new account (bad characters, case collision, row hazard)."""
    validate_label(label)
    existing = [a.label for a in list_accounts()]
    if label not in existing and not is_row_safe(label):
        raise InvalidLabel(
            f'Account label "{label}" ends in "-fast" or in "-" and 8 digits: the desktop would fold its '
            "model rows into another account's. Pick another label (existing accounts with such a label keep working but get no model rows)."
        )
    if label not in existing and label.lower() in {e.lower() for e in existing}:
        raise InvalidLabel(f'Account "{label}" collides with an existing label that differs only by case.')


def register_account(label: str) -> tuple[Account, bool]:
    """Create the account home and its pool row. Returns (account, is_first_account).

    Re-registering the same label keeps the existing row. A label that differs only by
    case is refused: Hermes matches labels case-insensitively. The pool and the selection
    marker are read and written under one lock.
    """
    check_registrable(label)
    ensure_account_home(label)
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    with _marker_lock():
        existing = [a.label for a in list_accounts()]
        if label in existing:
            return Account(label), False
        marker = _read_marker()
        if existing and (marker is None or marker[1] - set(existing)):
            _clear_selected()  # a pending removal must not be cleared by re-adding the label
            marker = None
        pool = load_pool(PROVIDER_NAME)
        pool.add_entry(
            PooledCredential(
                provider=PROVIDER_NAME,
                id=uuid.uuid4().hex[:6],
                label=label,
                auth_type=AUTH_TYPE_API_KEY,
                priority=0,
                source=ACCOUNT_SOURCE,
                access_token=placeholder_for(label),
                extra={"home": str(account_home(label))},
            )
        )
        if not existing:
            _write_marker(label, {label})  # the first account is the user's explicit choice
        elif marker is not None:
            _write_marker(marker[0], marker[1] | {label})  # a new account is known, nobody else changes
        _migrate_quietly()  # rows from before per-account placeholders
        return Account(label), not existing
