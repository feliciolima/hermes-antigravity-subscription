"""Multiple Antigravity accounts on the native Hermes credential pool.

Each account is one row of the provider's credential pool (``hermes auth list``).
The row holds only a label and a placeholder token; the Google sign-in lives in a
private account home that ``agy`` itself writes (``~/.agy-accounts/<label>/``).
Hermes owns add, list, priority and remove. The account served is the pool's priority-0
row, or the one named by ``ANTIGRAVITY_ACCOUNT``.

Removing any account (active or not) needs a new explicit choice before anything is
served. Hermes renumbers the pool on a removal, so the next row can become priority 0
without anyone choosing it. A small marker file in the accounts directory (labels only,
mode 0600) records the selected account and the labels registered when it was confirmed;
if one of those labels is gone, SelectionRequired is raised until the user runs
``hermes auth refresh <provider> <label>`` (the label at priority 0). The ``ANTIGRAVITY_ACCOUNT``
override serves its own account for that session but does not clear a pending removal.

Fail closed: once at least one account is registered, a request is served by the
selected account's own token or it fails. It is never served by another row, by the
host default login, by ``/root`` or by a keyring session. With no account registered
nothing here applies and the plugin behaves as upstream.

No token content is read here. Paths are derived from the validated label only: a row's
stored ``home`` is display metadata and is never trusted.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from .process import _TOKEN_FILENAMES, _is_existing_file
except ImportError:
    from process import _TOKEN_FILENAMES, _is_existing_file

logger = logging.getLogger(__name__)

PROVIDER_NAME = "antigravity-subscription-directsdk"
# Marks the pool rows that are accounts. Rows from any other source are ignored.
ACCOUNT_SOURCE = "manual:antigravity-account"
# The pool wants a token string; this one is a placeholder, not a credential.
PLACEHOLDER_TOKEN = PROVIDER_NAME

_LABEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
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


_SELECTED_FILE = ".selected"  # a label never starts with '.', so it cannot collide with an account


def _selected_path() -> Path:
    return accounts_root() / _SELECTED_FILE


def _read_marker() -> tuple[str, frozenset[str]] | None:
    """The marker as (selected label, labels known at that time), or None if absent or damaged."""
    path = _selected_path()
    try:
        if path.is_symlink() or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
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
    _make_private_dir(accounts_root(), parents=True)
    path = _selected_path()
    tmp = path.with_name(f"{_SELECTED_FILE}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"selected": selected, "known": labels}, fh)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _clear_selected() -> None:
    try:
        _selected_path().unlink()
    except FileNotFoundError:
        pass


def _pool_rows() -> list[dict[str, Any]]:
    """Every row of the provider's pool, in priority order (ties keep file order)."""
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

    def priority(row: dict[str, Any]) -> int:
        value = row.get("priority")
        return value if isinstance(value, int) and not isinstance(value, bool) else 10**9

    return sorted((r for r in raw if isinstance(r, dict)), key=priority)


def _rows() -> list[dict[str, Any]]:
    """The pool rows that are accounts, in priority order."""
    return [r for r in _pool_rows() if r.get("source") == ACCOUNT_SOURCE]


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
    """The priority-0 account, but only if the user chose it. None means no account registered.

    The marker holds the selected label and the labels that were registered when it was last
    confirmed. If any of those is gone from the pool, an account was removed (active or not):
    raise SelectionRequired, whichever row is priority 0 now. Only ``hermes auth refresh`` (or
    a first ``add``) clears that; a ``hermes auth priority`` switch does not. A switch with no
    removal pending is a choice and the marker follows it, as do newly added accounts.
    """
    active = get_active()
    if active is None:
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
        except OSError:
            logger.warning("Could not record the selected Antigravity account; serving the priority-0 row.")
    return active


def confirm_selected(label: str) -> Account:
    """Record ``label`` as the user's explicit choice. It must be registered and at priority 0."""
    validate_label(label)
    if label not in {a.label for a in list_accounts()}:
        raise UnknownAccount(f'"{label}" is not a registered Antigravity account (see `hermes auth list {PROVIDER_NAME}`).')
    active = get_active()
    if active is None or active.label != label:
        raise AccountError(
            f'"{label}" is not at priority 0. Move it first: hermes auth priority {PROVIDER_NAME} {label} 0'
        )
    _write_marker(label, {a.label for a in list_accounts()})
    return active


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
    """Raise InvalidLabel if ``label`` is unusable as a new account (bad characters, case collision)."""
    validate_label(label)
    existing = [a.label for a in list_accounts()]
    if label not in existing and label.lower() in {e.lower() for e in existing}:
        raise InvalidLabel(f'Account "{label}" collides with an existing label that differs only by case.')


def register_account(label: str) -> tuple[Account, bool]:
    """Create the account home and its pool row. Returns (account, is_first_account).

    Re-registering the same label keeps the existing row. A label that differs only by
    case is refused: Hermes matches labels case-insensitively.
    """
    check_registrable(label)
    existing = [a.label for a in list_accounts()]
    ensure_account_home(label)
    if label in existing:
        return Account(label), False
    marker = _read_marker()
    if existing and (marker is None or marker[1] - set(existing)):
        _clear_selected()  # a pending removal must not be cleared by re-adding the label
        marker = None
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential, load_pool

    pool = load_pool(PROVIDER_NAME)
    pool.add_entry(
        PooledCredential(
            provider=PROVIDER_NAME,
            id=uuid.uuid4().hex[:6],
            label=label,
            auth_type=AUTH_TYPE_API_KEY,
            priority=0,
            source=ACCOUNT_SOURCE,
            access_token=PLACEHOLDER_TOKEN,
            extra={"home": str(account_home(label))},
        )
    )
    if not existing:
        _write_marker(label, {label})  # the first account is the user's explicit choice
    elif marker is not None:
        _write_marker(marker[0], marker[1] | {label})  # a new account is known, nobody else changes
    return Account(label), not existing
