"""The companion plugin: registers /antigravity and forwards to the provider plugin."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402

COMPANION = plugin_dir / "companion"


def _load_companion():
    spec = importlib.util.spec_from_file_location(
        "antigravity_accounts_companion", COMPANION / "__init__.py", submodule_search_locations=[str(COMPANION)]
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeContext:
    def __init__(self):
        self.commands = {}

    def register_command(self, name, handler, description="", args_hint="", argument_mode=None):
        self.commands[name] = {"handler": handler, "description": description, "args_hint": args_hint}


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)


def _signed_in(*labels):
    for label in labels:
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


def test_the_manifest_is_a_standalone_plugin_with_its_own_name():
    lines = (COMPANION / "plugin.yaml").read_text().splitlines()
    assert "kind: standalone" in lines and "name: antigravity-accounts" in lines
    assert f"name: {PROVIDER}" not in lines


def test_it_registers_one_slash_command_that_core_does_not_already_own():
    from hermes_cli.commands import resolve_command

    ctx = FakeContext()
    _load_companion().register(ctx)
    assert list(ctx.commands) == ["antigravity"]
    assert ctx.commands["antigravity"]["args_hint"] == "list | use <label>"
    assert resolve_command("antigravity") is None  # a built-in of that name would make core skip ours


def test_the_command_forwards_to_the_provider_plugin(acct_env):
    _signed_in("a", "b")
    ctx = FakeContext()
    _load_companion().register(ctx)
    handler = ctx.commands["antigravity"]["handler"]
    assert "default" in handler("list")
    assert handler("use b").startswith("Now serving b")
    assert accounts.resolve_selected().label == "b"
    assert handler("use ghost").startswith("Error")


def test_without_the_provider_plugin_it_answers_instead_of_crashing(monkeypatch):
    import providers

    monkeypatch.setattr(providers, "get_provider_profile", lambda name: None)
    module = _load_companion()
    assert "not loaded" in module._handler("list")


def test_an_older_provider_plugin_without_the_method_gets_the_same_answer(monkeypatch):
    import providers

    monkeypatch.setattr(providers, "get_provider_profile", lambda name: object())
    assert "too old" in _load_companion()._handler("list")


def test_a_failure_inside_the_provider_plugin_never_escapes_the_command(monkeypatch):
    import providers

    class Boom:
        def accounts_command(self, raw):
            raise RuntimeError("secret detail")

    monkeypatch.setattr(providers, "get_provider_profile", lambda name: Boom())
    text = _load_companion()._handler("list")
    assert text.startswith("Error") and "secret detail" not in text
