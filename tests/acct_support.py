"""Shared constants and helpers for the multi-account tests."""

from __future__ import annotations

from pathlib import Path

PROVIDER = "antigravity-subscription-directsdk"


def plant_token(config_dir: Path, marker: str, name: str = "jetski-standalone-oauth-token") -> Path:
    """Create a fake token file; its content is only the marker the fake agy echoes."""
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / name
    path.write_text(f"{marker} fake-token-body")
    return path


def reset_plugin_caches(monkeypatch) -> None:
    """Empty the catalog and quota caches of every copy of the plugin's modules.

    The plugin loads under two names (flat and the canonical package, see the root conftest), and the
    registered profile uses the canonical copy: a test that goes through the profile must reset that one
    too, or an earlier test's snapshot answers for it.
    """
    import importlib

    for prefix in ("", "antigravity_plugin_entry."):
        models = importlib.import_module(prefix + "models")
        usage = importlib.import_module(prefix + "usage")
        accounts = importlib.import_module(prefix + "accounts")
        monkeypatch.setattr(models, "_catalog_cache", None)
        monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
        monkeypatch.setattr(usage, "_cached_usage", None)
        monkeypatch.setattr(usage, "_cached_timestamp", 0.0)
        monkeypatch.setattr(usage, "_account_usage_cache", {}, raising=False)
        monkeypatch.setattr(accounts, "_warned_migration", False, raising=False)
