"""Plan items 6, 9 and 10: Hermes core keeps `<model>@<label>` ids intact end to end; hooks and wording."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import models  # noqa: E402
from acct_support import PROVIDER, plant_token, reset_plugin_caches  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_state(acct_env, monkeypatch):
    reset_plugin_caches(monkeypatch)


def _two_accounts():
    for label in ("a", "b"):
        accounts.register_account(label)
        plant_token(accounts.account_config_dir(label), label)


# --- 6. core contract (Hermes on the path): picker path, validation, persistence -----------------


def test_core_lists_the_rows_in_the_plugins_order():
    from hermes_cli.models import provider_model_ids

    _two_accounts()
    assert provider_model_ids(PROVIDER, force_refresh=True) == ["a-flash", "a-flash@a", "b-flash@b"]


def test_the_model_switch_parser_keeps_the_id_intact():
    from hermes_cli.model_switch import parse_model_switch_args

    req = parse_model_switch_args(f"b-flash@b --provider {PROVIDER} --session")
    assert req.target == "b-flash@b" and req.explicit_provider == PROVIDER and req.is_session and not req.errors


def test_normalization_and_validation_accept_the_id_unchanged():
    from hermes_cli.model_normalize import normalize_model_for_provider
    from hermes_cli.models_validate import validate_requested_model

    _two_accounts()
    assert normalize_model_for_provider("b-flash@b", PROVIDER) == "b-flash@b"
    verdict = validate_requested_model("b-flash@b", PROVIDER)
    assert verdict["accepted"] and verdict["recognized"] and verdict["persist"]


def test_the_picker_path_switch_succeeds_with_the_id_intact():
    from hermes_cli.model_switch import switch_model

    _two_accounts()
    result = switch_model("b-flash@b", "openai-codex", "gpt-6.2-sol", explicit_provider=PROVIDER)
    assert result.success and result.new_model == "b-flash@b"


def test_a_global_choice_round_trips_through_config_yaml_unquoted(acct_env):
    from hermes_cli.config import load_config
    from hermes_cli.model_switch import persist_model_selection, switch_model

    _two_accounts()
    result = switch_model("b-flash@b", "openai-codex", "gpt-6.2-sol", explicit_provider=PROVIDER, is_global=True)
    persist_model_selection(result)
    assert load_config()["model"]["default"] == "b-flash@b"
    text = (acct_env.hermes_home / "config.yaml").read_text()
    assert "b-flash@b" in text and '"b-flash@b"' not in text and "'b-flash@b'" not in text


# --- 9. hooks give an account id the same answers as the bare id ----------------------------------


@pytest.mark.parametrize("model", ["gemini-3.8-flash", "gemini-3.8-flash-high", "claude-opus-5-5", "gpt-oss-120b", "gemini-3.1-pro"])
def test_hooks_answer_the_same_for_an_account_id_and_the_bare_id(model):
    from providers import get_provider_profile

    import importlib

    profile = get_provider_profile(PROVIDER)
    canonical = importlib.import_module("antigravity_plugin_entry")
    assert profile.get_model_context_length(f"{model}@felicioht2") == profile.get_model_context_length(model)
    assert canonical.resolve_context_length(f"{model}@felicioht2") == canonical.resolve_context_length(model)
    assert profile.supported_reasoning_efforts(f"{model}@felicioht2") == profile.supported_reasoning_efforts(model)
    assert profile.model_capabilities.get(f"{model}@felicioht2") == profile.model_capabilities.get(model)
    assert canonical._full_send_splitting_enabled(f"{model}@x") == canonical._full_send_splitting_enabled(model)


def test_capabilities_do_not_depend_on_the_prefix_rule_alone():
    from providers import get_provider_profile

    caps = get_provider_profile(PROVIDER).model_capabilities
    assert caps.get("gemini-3.8-flash@a") is not None and caps.get("claude-opus-5-5@a") is not None
    assert caps.get("weird@") is None or caps.get("weird@") == caps.get("weird@")  # odd ids never raise


# --- 10. wording and errors --------------------------------------------------------------------------


def test_the_unknown_model_error_of_an_account_row_names_that_account():
    _two_accounts()
    with pytest.raises(models.UnknownModelError) as err:
        models.resolve_model_and_effort("a-flash", account=accounts.Account("b"))  # a's model on b's list
    text = str(err.value)
    assert 'account "b"' in text and "b-flash" in text and "a-flash" in text.split("(")[0]  # names b, lists b's own models only
    assert "(b-flash)" in text


def test_status_and_list_say_default_not_active(capsys):
    import account_auth
    import account_command

    _two_accounts()
    account_auth.auth_handler("status", types.SimpleNamespace(provider=PROVIDER))
    out = capsys.readouterr().out
    assert "default" in out and "active" not in out.lower()
    text = account_command.handle("list")
    assert "default" in text and "active" not in text.lower()
    assert "<model>@<label>" in text  # says how an account is named
    assert "cannot see it" in text  # the session account is the model's, which this command is not given


def test_add_says_default_for_the_first_account(monkeypatch, capsys):
    import account_auth

    monkeypatch.setenv("FAKE_AGY_SIGNIN", "alpha")
    account_auth.auth_handler("add", types.SimpleNamespace(provider=PROVIDER, label="alpha"))
    out = capsys.readouterr().out
    assert "default account" in out and "active" not in out.lower()


def test_use_says_what_bare_ids_and_account_ids_do():
    import account_command

    _two_accounts()
    text = account_command.handle("use b")
    assert "Now serving b" in text
    assert 'without "@"' in text and "<model>@<label>" in text and "history is then sent" in text
