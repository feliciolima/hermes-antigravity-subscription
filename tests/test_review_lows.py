"""ZEUS's LOW findings on the unknown-model work (PR #3): wording, case, sanitized stderr, a guard test."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

plugin_dir = Path(__file__).resolve().parent.parent
if str(plugin_dir) not in sys.path:
    sys.path.insert(0, str(plugin_dir))

import accounts  # noqa: E402
import client as client_mod  # noqa: E402
import models  # noqa: E402
import process  # noqa: E402
from acct_support import plant_token, reset_plugin_caches  # noqa: E402
from client import AntigravityClient  # noqa: E402

BAD = "gpt-6.2-sol"
MESSAGES = [{"role": "user", "content": "reply OK"}]

# What agy might print on stderr: the account home, a sign-in URL, tokens, an address.
LEAKY = (
    "error: cannot open /home/hermes/.agy-accounts/felicioht4/.gemini/antigravity-cli/state.db "
    "(HOME=/tmp/hermes_agy_ab12cd/home). Sign in at "
    "https://accounts.google.com/o/oauth2/v2/auth?client_id=123&code_challenge=AbCdEf "
    "token ya29.a0AfH6SMBxExampleExampleExample refresh 1//0gExampleExampleExampleExample "
    "key AIzaSyExampleExampleExampleExampleExample user someone@example.com "
    "opaque Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFy"
)
FORBIDDEN = ("/home/hermes", "/tmp/hermes_agy", ".agy-accounts", "https", "oauth2", "accounts.google.com", "ya29.", "1//",
             "AIza", "someone@example.com", "Zm9vYmFy", "state.db")


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    reset_plugin_caches(monkeypatch)


@pytest.fixture
def made():
    clients = []
    yield clients
    for c in clients:
        c.close()


def _signed_in(label="alpha"):
    accounts.register_account(label)
    plant_token(accounts.account_config_dir(label), label)
    return accounts.Account(label)


# L1: the wording matches what was checked ------------------------------------------------


def test_without_a_live_list_the_message_names_the_built_in_list(acct_env, monkeypatch):
    account = _signed_in()
    monkeypatch.setattr(models, "load_catalog", lambda *a, **k: {})  # agy models is unavailable
    with pytest.raises(models.UnknownModelError) as err:
        models.resolve_model_and_effort(BAD, account=account)
    text = str(err.value)
    assert "not a known Antigravity model" in text and "built-in list" in text
    assert "that login's model list" not in text
    assert "gemini-3.8-flash" in text  # the table is what is shown


def test_with_a_live_list_the_message_names_that_login(acct_env):
    account = _signed_in()
    with pytest.raises(models.UnknownModelError) as err:
        models.resolve_model_and_effort(BAD, account=account)
    text = str(err.value)
    assert "that login's model list" in text and "alpha-flash" in text and "built-in" not in text
    assert "unknown model" in text.lower()  # the wording Hermes' classifier keys on stays in both


def test_both_wordings_still_classify_as_model_not_found(acct_env):
    from agent.error_classifier import TRANSIENT_REASONS, FailoverReason, classify_api_error

    for err in (models.UnknownModelError(BAD, "a", ["x"], live=True), models.UnknownModelError(BAD, "a", ["x"], live=False)):
        verdict = classify_api_error(err, provider="p", model=BAD)
        assert verdict.reason is FailoverReason.model_not_found and verdict.reason not in TRANSIENT_REASONS


# L2: case is handled the same with and without a list ------------------------------------


@pytest.mark.parametrize("model", ["Gemini-3.8-Flash", "GEMINI-3.8-FLASH-HIGH", "Claude-Sonnet-4-6"])
def test_mixed_case_ids_resolve_the_same_with_and_without_a_list(acct_env, monkeypatch, model):
    account = _signed_in()
    with_list = models.resolve_model_and_effort(model, account=account)
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(models, "load_catalog", lambda *a, **k: {})
    without_list = models.resolve_model_and_effort(model, account=account)
    assert with_list[0] == without_list[0] == with_list[0].lower()


@pytest.mark.parametrize("model", ["GPT-6.2-SOL", "Gpt-6.2-Sol"])
def test_a_mixed_case_foreign_id_is_rejected_in_both_modes(acct_env, monkeypatch, model):
    account = _signed_in()
    with pytest.raises(models.UnknownModelError):
        models.resolve_model_and_effort(model, account=account)
    monkeypatch.setattr(models, "_catalog_cache", None)
    monkeypatch.setattr(models, "_account_catalog_cache", {}, raising=False)
    monkeypatch.setattr(models, "load_catalog", lambda *a, **k: {})
    with pytest.raises(models.UnknownModelError):
        models.resolve_model_and_effort(model, account=account)


# L3: raw agy stderr never reaches the user ------------------------------------------------


@pytest.mark.parametrize("secret", ["ya29.a0AfH6SMBxExampleExampleExample", "1//0gExampleExampleExampleExample"])
def test_the_redaction_removes_tokens(secret):
    assert secret not in process.redact_agy_text(f"auth failed for {secret} please retry")


def test_the_redaction_removes_paths_urls_tokens_and_addresses_and_keeps_the_reason():
    out = process.redact_agy_text(LEAKY)
    for bad in FORBIDDEN:
        assert bad not in out, bad
    assert "cannot open" in out  # still a readable reason
    assert len(out) <= 240


def test_the_redaction_is_bounded_and_keeps_plain_text_plain():
    assert process.redact_agy_text("model rejected: gemini-3.8-flash") == "model rejected: gemini-3.8-flash"
    assert len(process.redact_agy_text("x " * 5000)) <= 240
    assert process.redact_agy_text("") == "" and process.redact_agy_text(None) == ""


def test_an_early_exit_error_is_sanitized_and_the_redacted_tail_is_logged(acct_env, made, monkeypatch, caplog):
    _signed_in("alpha")
    monkeypatch.setenv("FAKE_AGY_REJECT_MODEL", BAD)
    monkeypatch.setenv("FAKE_AGY_STDERR_EXTRA", LEAKY)
    real = models.resolve_model_and_effort

    def lenient(model, reasoning_effort=None, account=models._AMBIENT):
        try:
            return real(model, reasoning_effort, account)
        except models.UnknownModelError:
            return model, None

    monkeypatch.setattr(client_mod, "resolve_model_and_effort", lenient)
    spawn = AntigravityClient._get_or_spawn_worker

    def spawn_then_wait(self, *a, **k):
        proc = spawn(self, *a, **k)
        proc.wait(timeout=10)
        return proc

    monkeypatch.setattr(AntigravityClient, "_get_or_spawn_worker", spawn_then_wait)
    c = AntigravityClient()
    made.append(c)
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError) as err:
        c.chat.completions.create(model=BAD, messages=MESSAGES)
    text = str(err.value)
    assert "exited before reading the prompt" in text and "exit code 3" in text
    for bad in FORBIDDEN:
        assert bad not in text, bad
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "exited before reading the prompt" in logged or "exited early" in logged
    for bad in FORBIDDEN:
        assert bad not in logged, bad  # the log holds the redacted tail, never the raw one


def test_a_worker_that_fails_after_the_prompt_does_not_leak_stderr_either(acct_env, made, monkeypatch, caplog):
    """The stream.py path: agy read the prompt, wrote stderr and exited without a result event."""
    _signed_in("alpha")
    monkeypatch.setenv("FAKE_AGY_DIE_AFTER_PROMPT", LEAKY)
    c = AntigravityClient()
    made.append(c)
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError) as err:
        c.chat.completions.create(model="gemini-3.8-flash", messages=MESSAGES)
    text = str(err.value)
    assert text.startswith("Antigravity execution failed")
    for bad in FORBIDDEN:
        assert bad not in text, bad
    assert "cannot open" in text  # the reason survives
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    for bad in FORBIDDEN:
        assert bad not in logged, bad


def test_the_user_facing_reason_prefers_agy_s_own_error_field_and_falls_back_cleanly():
    from stream import AntigravityStream

    detail = AntigravityStream._user_failure_detail
    assert detail("quota exceeded for gemini-3.8-flash", LEAKY, "exit 1") == "quota exceeded for gemini-3.8-flash"
    assert detail(None, "", "exit 1") == "exit 1"
    assert detail(None, "   \n", "exit 1") == "exit 1"
    out = detail(None, LEAKY, "exit 1")
    assert all(bad not in out for bad in FORBIDDEN) and "cannot open" in out


# PR #4 L2: paths with spaces, relative paths and short JWT segments -------------------------


@pytest.mark.parametrize(
    "text, gone",
    [
        ("error opening /tmp/my dir/sub dir/state.db: denied", ("my dir", "sub dir", "state.db", "/tmp")),
        ("cannot read /home/some user/.agy-accounts/a b/.gemini/token now", ("some user", "a b", ".agy-accounts", "token")),
        ("failed: .gemini/antigravity-cli/token (missing)", (".gemini", "antigravity-cli", "token")),
        ("see ./logs/agy/today.log for details", ("logs/agy", "today.log")),
        ("wrote ../secrets/key.json", ("secrets", "key.json")),
        ("missing ./credentials now", ("credentials",)),
        ("cannot open ../oauth-token", ("oauth-token",)),
        ("no such file .gemini/oauth-token here", ("oauth-token", ".gemini")),
        ("opened antigravity-cli/state/db.sqlite", ("state/db", "db.sqlite")),
        ("Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln refused", ("eyJ", "c2ln")),
        ("id_token eyJhbGciOi.eyJzdWIiOiJ4.abc rejected", ("eyJ", "abc")),
    ],
)
def test_the_redaction_covers_spaced_relative_paths_and_short_jwt_segments(text, gone):
    out = process.redact_agy_text(text)
    for fragment in gone:
        assert fragment not in out, (fragment, out)
    assert len(out.split()) >= 2  # a readable reason is left


@pytest.mark.parametrize("text", ["use and/or retry", "5/10 buckets left", "run /new now", "model gemini-3.8-flash is fine",
                                  "exit code 3: model rejected", "a.b.c version 1.5.20"])
def test_the_redaction_leaves_ordinary_text_alone(text):
    assert process.redact_agy_text(text) == text


# L5: a blocked selection is the selection's error, not an unknown model ---------------------


def test_a_blocked_selection_does_not_turn_into_an_unknown_model_error(acct_env):
    """With the selection unusable the catalog is empty by design; the selection error surfaces elsewhere."""
    assert models.resolve_model_and_effort(BAD, account=models._BLOCKED) == (BAD, None)
