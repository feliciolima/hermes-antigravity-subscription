"""``hermes auth add|status|logout|refresh`` for the Antigravity provider.

Hermes calls ``auth_handler(action, args)`` first for these four actions and owns
``list``, ``remove`` and ``priority`` on the credential pool. Switching accounts is
``hermes auth priority <provider> <label> 0``; removing one is ``hermes auth remove``.
After removing any account nothing is served until the user picks one:
``hermes auth refresh <provider> <label>`` records that choice (see accounts.get_selected).

Sign-in is agy's own: ``agy`` runs with the account home as HOME, prints its Google
URL and asks for the code, and writes its own token file. Success means that token
file exists afterwards (the exit code is not trusted). This module reads no token
content and never deletes an account directory.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

try:
    from . import accounts
    from .process import _no_window, build_child_env, resolve_agy_command
except ImportError:
    import accounts
    from process import _no_window, build_child_env, resolve_agy_command

logger = logging.getLogger(__name__)

PROVIDER = accounts.PROVIDER_NAME
# Our own upper bound for one sign-in attempt. agy waits only 60 s for the browser
# step ("Waiting for authentication (timeout 60s)", agy 1.5.19); no way to extend
# that wait is confirmed, so a slow sign-in must be repeated, not retried in a loop.
_SIGNIN_TIMEOUT_SECONDS = 600.0


def auth_handler(action: str, args: Any) -> bool:
    """True when this plugin handled the action; False leaves it to the built-in path."""
    if action == "add":
        _add(getattr(args, "label", None))
        return True
    if action == "status":
        _status()
        return True
    if action == "logout":
        print(
            "Antigravity accounts are managed with the credential pool:\n"
            f"  hermes auth list {PROVIDER}\n"
            f"  hermes auth remove {PROVIDER} <label>\n"
            "Removing a row keeps its sign-in directory on disk; delete that directory yourself "
            "to sign the account out for good."
        )
        return True
    if action == "refresh":
        _refresh(getattr(args, "target", None))
        return True
    return False


def _fail(message: str) -> "SystemExit":
    return SystemExit(message)


def _refresh(target: Any) -> None:
    """With a label: record it as the selected account. Without: explain (agy refreshes itself)."""
    label = target.strip() if isinstance(target, str) else ""
    if not label:
        try:
            returned = accounts.reset_selection()
        except accounts.AccountError as exc:
            raise _fail(str(exc)) from exc
        if returned:
            print(
                "No Antigravity account is registered and the selection was cleared: single-account "
                "mode is back (the host default agy login is used)."
            )
            return
        print(
            "agy refreshes its own sign-in. To sign an account in again, remove its token file "
            f"and run: hermes auth add {PROVIDER} --label <label>\n"
            f"To choose the account that serves requests: hermes auth refresh {PROVIDER} <label> "
            "(needed after removing any account)."
        )
        return
    try:
        accounts.confirm_selected(label)
    except accounts.AccountError as exc:
        raise _fail(str(exc)) from exc
    print(f'Selected Antigravity account "{label}". It now serves requests.')


def _add(label: Any) -> None:
    label = (label or "").strip() if isinstance(label, str) or label is None else label
    if not label:
        raise _fail(f"Pass the account name: hermes auth add {PROVIDER} --label <label>")
    try:
        accounts.check_registrable(label)
    except accounts.AccountError as exc:
        raise _fail(str(exc)) from exc

    account = accounts.Account(label)
    if accounts.has_token(account):
        print(f'Account "{label}" is already signed in; registering it without a new sign-in.')
    else:
        try:
            accounts.ensure_account_home(label)
        except accounts.AccountError as exc:
            raise _fail(str(exc)) from exc
        _sign_in(account)
        if not accounts.has_token(account):
            raise _fail(_no_token_message(account))

    _, first = accounts.register_account(label)
    if first:
        print(f'Added Antigravity account "{label}". It is now the default account (the first one).')
    else:
        try:
            active = accounts.get_active()
        except accounts.AccountError:
            active = None
        print(
            f'Added Antigravity account "{label}". '
            f'The default account is still "{active.label if active else "?"}". '
            f"To serve requests from {label}: hermes auth priority {PROVIDER} {label} 0"
        )


def _sign_in(account: accounts.Account) -> None:
    """Run agy once with the account home as HOME. It prompts on this terminal."""
    home = account.home
    print(
        f'Signing in Antigravity account "{account.label}". agy will print a Google URL; '
        "open it and finish within about 60 seconds, or paste the authorization code here."
    )
    try:
        subprocess.run(
            [resolve_agy_command(), "-p", "/usage", "--output-format", "json"],
            env=build_child_env(home, account_mode=True),
            cwd=str(home),
            timeout=_SIGNIN_TIMEOUT_SECONDS,
            check=False,
            **_no_window(),
        )
    except subprocess.TimeoutExpired:
        logger.warning("agy sign-in for account %s exceeded %ss", account.label, _SIGNIN_TIMEOUT_SECONDS)
    except OSError as exc:
        raise _fail(f"Could not start agy: {exc}") from exc


def _no_token_message(account: accounts.Account) -> str:
    """Why the sign-in did not produce a token file, with file names only (never contents)."""
    names: list[str] = []
    root = account.home / ".gemini"
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            try:
                if path.is_file() and path.parent.name != "log":
                    names.append(str(path.relative_to(account.home)))
            except OSError:
                continue
            if len(names) >= 20:
                break
    found = ("Files agy created: " + ", ".join(names)) if names else "agy created no state files."
    return (
        f'Account "{account.label}" has no sign-in (no token file in its directory), so it was not registered. '
        f"{found} Nothing was retried. Run the command once more; if it fails again, check agy's log "
        "before repeating, since repeated failed sign-ins can flag a Google account."
    )


def _status() -> None:
    import os

    try:
        from .usage import fetch_subscription_usage
    except ImportError:
        from usage import fetch_subscription_usage

    print(f"Antigravity accounts ({PROVIDER}):")
    print('  "default" is the account that model ids without "@" use; "<model>@<label>" names its own account.')
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        print("  Note: ANTIGRAVITY_CONFIG_DIR is set; it wins and registered accounts are ignored.")
    try:
        listed = accounts.list_accounts()
    except accounts.AccountError as exc:
        print(f"  Cannot read the accounts: {exc}")
        return
    # Mark exactly what a request would be served by (the override, the config dir, the selection).
    active = None
    notice = ""
    try:
        active = accounts.resolve_selected()
    except (accounts.SelectionRequired, accounts.NoAccountSelected) as exc:
        notice = str(exc)
    except accounts.UnknownAccount:
        pass  # reported below as "ANTIGRAVITY_ACCOUNT ... is not registered"
    except accounts.AccountError as exc:
        print(f"  Cannot read the accounts: {exc}")
        return
    override = os.environ.get("ANTIGRAVITY_ACCOUNT", "").strip()
    if not listed and notice:
        print(f"  Selection required: {notice}")
        return
    if not listed:
        print(
            "  No Antigravity accounts registered; the host default agy login is used.\n"
            f"  Add one: hermes auth add {PROVIDER} --label <label>"
        )
        if override:
            print(f'  ANTIGRAVITY_ACCOUNT="{override}" is set but is not registered; requests will fail.')
        return
    registered = {a.label for a in listed}
    for account in listed:
        marks = []
        if active is not None and account.label == active.label:
            marks.append("default")
        if override and account.label == override:
            marks.append("session override")
        signed = accounts.has_token(account)
        quota = ""
        if signed:
            snapshot = fetch_subscription_usage(account=account)
            quota = _quota_summary(snapshot) if snapshot is not None else "quota unavailable"
        print(
            f"  {account.label:<20} {', '.join(marks):<24} "
            f"{'signed in' if signed else 'not signed in'}  {quota}".rstrip()
        )
    if override and override not in registered:
        print(f'  ANTIGRAVITY_ACCOUNT="{override}" is not registered; requests will fail.')
    if notice:
        print(f"  Selection required: {notice}")
    print(f"  Switch: hermes auth priority {PROVIDER} <label> 0   Remove: hermes auth remove {PROVIDER} <label>")


def _quota_summary(snapshot: Any) -> str:
    parts = []
    for group in snapshot.groups:
        buckets = ", ".join(
            f"{b.window} {round(b.remaining_fraction * 100)}% left" for b in group.buckets
        )
        parts.append(f"{group.name}: {buckets}" if buckets else group.name)
    return "; ".join(parts) or "no quota data"
