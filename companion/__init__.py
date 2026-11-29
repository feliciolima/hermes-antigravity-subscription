"""``/antigravity list`` and ``/antigravity use <label>`` for the Antigravity multi-account provider plugin.

A standalone plugin: it registers one slash command and forwards the text to the provider plugin through
the provider registry (``profile.accounts_command``), so there is one implementation of the account rules.
"""

from __future__ import annotations

PROVIDER = "antigravity-subscription-directsdk"
NOT_LOADED = (
    "The Antigravity provider plugin is not loaded or is too old (needs 1.0.35+multi.2 or later). "
    f"Enable it with: hermes plugins enable {PROVIDER}"
)


def _handler(raw_args: str = "") -> str:
    try:
        from providers import get_provider_profile

        profile = get_provider_profile(PROVIDER)
    except Exception:
        profile = None
    command = getattr(profile, "accounts_command", None)
    if not callable(command):
        return NOT_LOADED
    try:
        return str(command(raw_args))
    except Exception as exc:  # a slash command must answer, not crash the session
        return f"Error: /antigravity failed ({type(exc).__name__}). See the Hermes log."


def register(ctx) -> None:
    ctx.register_command(
        "antigravity",
        _handler,
        description="List Antigravity accounts or switch the one new sessions use",
        args_hint="list | use <label>",
    )
