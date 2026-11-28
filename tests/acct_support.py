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
