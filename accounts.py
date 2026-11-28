"""Multiple Antigravity accounts on the native Hermes credential pool.

Each account is one row of the provider's credential pool (``hermes auth list``).
The row holds only a label and a placeholder token; the Google sign-in lives in a
private account home that ``agy`` itself writes (``~/.agy-accounts/<label>/``).
Hermes owns add, list, priority and remove. The account served is always the pool's
priority-0 row, or the one named by ``ANTIGRAVITY_ACCOUNT``.

Fail closed: once at least one account is registered, a request is served by the
selected account's own token or it fails. It is never served by another row, by the
host default login, by ``/root`` or by a keyring session. With no account registered
nothing here applies and the plugin behaves as upstream.

No token content is read here. Paths are derived from the validated label only: a row's
stored ``home`` is display metadata and is never trusted.
"""

from __future__ import annotations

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
        or label.startswith(".")
    ):
        raise InvalidLabel(
            "Account label must be 1-64 characters of letters, digits, '.', '_' or '-', "
            "and must not start with '.'."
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


def ensure_account_home(label: str) -> Path:
    """Create the private account home (mode 0700) and return it."""
    home = account_home(label)
    root = accounts_root()
    root.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    for path in (root, home):
        os.chmod(path, stat.S_IRWXU)
    return home


def _rows() -> list[dict[str, Any]]:
    """The pool rows that are accounts, in priority order (ties keep file order)."""
    try:
        from hermes_cli.auth import read_credential_pool
    except ImportError:  # not running under Hermes: no accounts feature
        return []
    try:
        raw = read_credential_pool(PROVIDER_NAME)
    except Exception as exc:
        raise AccountPoolError(
            f"Cannot read the Hermes credential pool ({type(exc).__name__}); "
            "refusing to serve an unselected account."
        ) from exc
    rows = [r for r in raw if isinstance(r, dict) and r.get("source") == ACCOUNT_SOURCE]

    def priority(row: dict[str, Any]) -> int:
        value = row.get("priority")
        return value if isinstance(value, int) and not isinstance(value, bool) else 10**9

    return sorted(rows, key=priority)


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
    """The account the pool puts first (priority 0), ignoring the session override."""
    rows = _rows()
    if not rows:
        return None
    try:
        return Account(validate_label(rows[0].get("label")))
    except InvalidLabel as exc:
        raise NoAccountSelected(
            "The first Antigravity account row has an invalid label. "
            f"Fix it with `hermes auth list {PROVIDER_NAME}` and `hermes auth remove`."
        ) from exc


def resolve_selected() -> Account | None:
    """The account that must serve requests, or None for upstream single-account behaviour.

    1. ``ANTIGRAVITY_CONFIG_DIR`` set: explicit upstream override, accounts are ignored.
    2. ``ANTIGRAVITY_ACCOUNT=<label>``: that registered account, or an error.
    3. Otherwise the priority-0 account; no registered account returns None.

    Raises an AccountError subclass for an unknown label, an unreadable pool or an
    unusable first row. It never returns an account other than the selected one.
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
    return get_active()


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
    return Account(label), not existing
