"""``/antigravity list`` and ``/antigravity use <label>``: account visibility and switching inside Hermes.

The logic lives here, in the provider plugin, next to the fail-closed rules and the lock; the companion
plugin (``companion/``) only registers the slash command and forwards its text to
``profile.accounts_command``. Both subcommands return text for the chat; neither raises.
"""

from __future__ import annotations

import os
from typing import Any

try:
    from . import accounts
except ImportError:
    import accounts

PROVIDER = accounts.PROVIDER_NAME

USAGE = (
    "Usage:\n"
    "  /antigravity list            accounts, which one new sessions use, sign-in and quota\n"
    "  /antigravity use <label>     switch to that account"
)

# An account is resolved per request from the model id (client.py `_ensure_bound`): a model name without "@"
# uses the default account at every request, a name ending in "@<label>" keeps that account.
OPEN_CHAT_NOTE = (
    "Chats on a model name without \"@\" use the new default account from their next message, and their "
    "history is then sent to that Google account. Chats on a model named <model>@<label> keep their account."
)


def _quota_summary(snapshot: Any) -> str:
    parts = []
    for group in snapshot.groups:
        buckets = ", ".join(f"{b.window} {round(b.remaining_fraction * 100)}% left" for b in group.buckets)
        parts.append(f"{group.name}: {buckets}" if buckets else group.name)
    return "; ".join(parts) or "no quota data"


def list_text() -> str:
    """The accounts, the one a new session would use (exactly what resolution serves), sign-in and quota."""
    try:
        from .usage import fetch_subscription_usage
    except ImportError:
        from usage import fetch_subscription_usage

    lines = [
        f"Antigravity accounts ({PROVIDER}):",
        '  "default" is the account that model ids without "@" use; "<model>@<label>" names its own account.',
    ]
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        lines.append("  Note: ANTIGRAVITY_CONFIG_DIR is set; it wins and registered accounts are ignored.")
    try:
        listed = accounts.list_accounts()
    except accounts.AccountError as exc:
        return "\n".join([*lines, f"  Cannot read the accounts: {exc}"])
    served = None
    notice = ""
    try:
        served = accounts.resolve_selected()
    except (accounts.SelectionRequired, accounts.NoAccountSelected) as exc:
        notice = str(exc)
    except accounts.UnknownAccount:
        pass  # said below, next to the override
    except accounts.AccountError as exc:
        return "\n".join([*lines, f"  Cannot read the accounts: {exc}"])
    override = os.environ.get("ANTIGRAVITY_ACCOUNT", "").strip()
    if not listed:
        if notice:
            return "\n".join([*lines, f"  Selection required: {notice}"])
        lines.append("  No Antigravity accounts registered; the host default agy login is used.")
        lines.append(f"  Add one in a terminal: hermes auth add {PROVIDER} --label <label>")
        return "\n".join(lines)
    for account in listed:
        marks = []
        if served is not None and account.label == served.label:
            marks.append("default")
        if override and account.label == override:
            marks.append("session override")
        signed = accounts.has_token(account)
        quota = ""
        if signed:
            snapshot = fetch_subscription_usage(account=account)
            quota = _quota_summary(snapshot) if snapshot is not None else "quota unavailable"
        lines.append(
            f"  {account.label:<20} {', '.join(marks):<24} {'signed in' if signed else 'not signed in'}  {quota}".rstrip()
        )
    if override and override not in {a.label for a in listed}:
        lines.append(f'  ANTIGRAVITY_ACCOUNT="{override}" is not registered; requests will fail.')
    if notice:
        lines.append(f"  Selection required: {notice}")
    lines.append("  Switch the default: /antigravity use <label>")
    lines.append(
        "  The account of this chat is the one in its model name (<model>@<label>); this command cannot see it."
    )
    return "\n".join(lines)


def use_text(label: str) -> str:
    """Switch, then say what a new session will actually use (an override can win over the switch)."""
    try:
        account = accounts.use_account(label)
    except accounts.AccountError as exc:
        return f"Error: {exc}"
    try:
        served = accounts.resolve_selected()
    except accounts.AccountError as exc:
        served, problem = None, str(exc)
    else:
        problem = ""
    if os.environ.get("ANTIGRAVITY_CONFIG_DIR", "").strip():
        return (
            f"{account.label} is now the stored choice, but ANTIGRAVITY_CONFIG_DIR is set in this environment "
            "and wins: accounts are ignored and the host login is used. Unset it, and start a new session, "
            f"to use {account.label}."
        )
    override = os.environ.get("ANTIGRAVITY_ACCOUNT", "").strip()
    if override and override != account.label:
        return (
            f"{account.label} is now the stored choice, but ANTIGRAVITY_ACCOUNT={override} is set in this "
            f"environment and wins: new sessions use {override}. Unset it, and start a new session, "
            f"to use {account.label}."
        )
    if served is None or served.label != account.label:
        return f"{account.label} is now the stored choice, but a new session will not use it: {problem or 'see /antigravity list'}"
    return f"Now serving {account.label}. {OPEN_CHAT_NOTE}"


def handle(raw_args: str = "") -> str:
    """Run the command for the chat. Always returns text."""
    parts = (raw_args or "").split()
    if not parts or parts[0].lower() == "list":
        return list_text() if len(parts) <= 1 else USAGE
    if parts[0].lower() == "use":
        if len(parts) != 2:
            return "Usage: /antigravity use <label>"
        return use_text(parts[1])
    return USAGE
