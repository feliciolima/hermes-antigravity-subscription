"""Fail-closed token resolution for a selected account (process.py)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import process  # noqa: E402
from acct_support import plant_token  # noqa: E402


@pytest.fixture
def two_logins(acct_env):
    """An account config dir with a token, and a different host login in the fake ~/.gemini."""
    acct_cfg = acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli"
    host_cfg = acct_env.home / ".gemini" / "antigravity-cli"
    acct_token = plant_token(acct_cfg, "alpha")
    host_token = plant_token(host_cfg, "host")
    return acct_env, acct_cfg, host_cfg, acct_token, host_token


def test_account_dir_resolves_only_its_own_token(two_logins):
    _, acct_cfg, _, acct_token, _ = two_logins
    assert process.resolve_real_token_path(config_dir=acct_cfg) == acct_token


def test_account_without_token_does_not_fall_through_to_host_or_root(acct_env, monkeypatch):
    acct_cfg = acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli"
    acct_cfg.mkdir(parents=True)
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")  # fake ~/.gemini login
    probed: list[Path] = []
    real = process._is_existing_file

    def spy(path):
        probed.append(Path(path))
        return real(path)

    monkeypatch.setattr(process, "_is_existing_file", spy)
    assert process.resolve_real_token_path(config_dir=acct_cfg) is None
    assert probed, "the account dir must be probed"
    # Only the account's own config dir is ever consulted: no ~/.gemini, no /root.
    assert all(p.parent == acct_cfg for p in probed), probed


def test_no_account_keeps_the_upstream_search_order(two_logins):
    _, _, _, _, host_token = two_logins
    assert process.resolve_real_token_path() == host_token


def test_explicit_env_config_dir_still_wins_without_an_account(two_logins, monkeypatch):
    acct_env, _, _, _, _ = two_logins
    explicit = acct_env.tmp / "explicit"
    explicit.mkdir()
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(explicit))
    assert process.resolve_real_token_path() is None


def test_is_authenticated_for_an_account_never_probes_the_keyring(acct_env, monkeypatch):
    acct_cfg = acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli"
    acct_cfg.mkdir(parents=True)
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    calls: list[str] = []
    for name in ("_linux_keyring_present", "_macos_keychain_present", "_windows_credential_present"):
        monkeypatch.setattr(process, name, lambda n=name: calls.append(n) or True)
    assert process.is_authenticated(config_dir=acct_cfg) is False
    assert calls == []


def test_is_authenticated_for_an_account_with_its_own_token(two_logins):
    _, acct_cfg, _, _, _ = two_logins
    assert process.is_authenticated(config_dir=acct_cfg) is True


def test_account_child_env_forces_file_storage_and_blocks_the_keyring(acct_env, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1/bus")
    env = process.build_child_env(acct_env.tmp / "iso", account_mode=True)
    assert env["SSH_CONNECTION"]
    assert "DBUS_SESSION_BUS_ADDRESS" not in env
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    assert env["HOME"] == str(acct_env.tmp / "iso")


def test_account_child_env_survives_strict_env_mode(acct_env, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_ENV_STRICT", "1")
    env = process.build_child_env(acct_env.tmp / "iso", account_mode=True)
    assert env["SSH_CONNECTION"]


def test_account_child_env_overrides_an_inherited_ssh_value(acct_env, monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "9.9.9.9 1 9.9.9.9 22")
    env = process.build_child_env(acct_env.tmp / "iso", account_mode=True)
    assert env["SSH_CONNECTION"] and "9.9.9.9" not in env["SSH_CONNECTION"]


def test_default_child_env_is_unchanged_without_an_account(acct_env, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1/bus")
    monkeypatch.setenv("SSH_CONNECTION", "1.1.1.1 1 2.2.2.2 22")
    env = process.build_child_env(acct_env.tmp / "iso")
    # No token anywhere: upstream strips the SSH variables so agy can use the keyring.
    assert "SSH_CONNECTION" not in env
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1/bus"


def test_isolated_home_links_the_account_token_not_the_host_one(two_logins):
    acct_env, acct_cfg, _, acct_token, host_token = two_logins
    home, gemini = process.setup_isolated_home(acct_env.tmp / "cwd", config_dir=acct_cfg)
    link = gemini / acct_token.name
    assert link.resolve() == acct_token.resolve()
    assert link.resolve() != host_token.resolve()


def test_isolated_home_of_a_tokenless_account_has_no_token(acct_env):
    acct_cfg = acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli"
    acct_cfg.mkdir(parents=True)
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    _, gemini = process.setup_isolated_home(acct_env.tmp / "cwd", config_dir=acct_cfg)
    assert [p.name for p in gemini.iterdir()] == []


def test_sync_isolated_token_for_a_tokenless_account_links_nothing(acct_env):
    acct_cfg = acct_env.accounts_dir / "alpha" / ".gemini" / "antigravity-cli"
    acct_cfg.mkdir(parents=True)
    plant_token(acct_env.home / ".gemini" / "antigravity-cli", "host")
    iso = acct_env.tmp / "iso"
    assert process.sync_isolated_token(iso, config_dir=acct_cfg) is False
    assert not (iso / ".gemini").exists()


def test_sync_isolated_token_follows_the_account_token(two_logins):
    acct_env, acct_cfg, _, acct_token, _ = two_logins
    iso = acct_env.tmp / "iso"
    assert process.sync_isolated_token(iso, config_dir=acct_cfg) is True
    assert (iso / ".gemini" / "antigravity-cli" / acct_token.name).resolve() == acct_token.resolve()


def test_both_token_file_names_sign_an_account_in(acct_env):
    """A real sign-in on agy 1.5.19 wrote `antigravity-oauth-token`; the older code assumed `jetski-...`."""
    import accounts

    for label, name in (("legacy", "antigravity-oauth-token"), ("jetski", "jetski-standalone-oauth-token")):
        account = accounts.Account(label)
        assert not accounts.has_token(account)
        path = plant_token(account.config_dir, label, name=name)
        assert accounts.token_path(account) == path
        assert accounts.has_token(account)
        assert process.resolve_real_token_path(config_dir=account.config_dir) == path
        assert accounts.require_signed_in(account) is account


def test_when_both_names_exist_the_jetski_one_wins(acct_env):
    import accounts

    account = accounts.Account("both")
    plant_token(account.config_dir, "old", name="antigravity-oauth-token")
    new = plant_token(account.config_dir, "new", name="jetski-standalone-oauth-token")
    assert accounts.token_path(account) == new
