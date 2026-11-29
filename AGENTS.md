# AGENTS.md

Operating guidelines for AI coding assistants working in `soyelmismo/hermes-antigravity-subscription`.

---

## 1. Project Architecture

This repository implements the `antigravity-subscription-directsdk` provider plugin for [Hermes Agent](https://github.com/NousResearch/hermes-agent). The plugin runs Hermes on Google Antigravity subscriptions by driving the `agy` CLI as a managed subprocess in `--input-format stream-json --output-format stream-json` mode.

### Module Responsibilities
- [`__init__.py`](__init__.py): Registers `AntigravitySubscriptionDirectSDKProfile`. Declares model capabilities, context bounds (`get_model_context_length` defaulting to 239,000 tokens to keep Hermes compaction safely ahead of `agy`'s 239,616 checkpoint threshold while maximizing usable context), and error classification (`classify_api_error`).
- [`client.py`](client.py): Manages persistent worker lifecycle, per-turn delta reuse, thread locks (`_lock`, `_worker_lock`), isolated HOME configuration, and cleanup retry budgets.
- [`prompt.py`](prompt.py): Assembles prompts from Hermes messages, prunes historical tool outputs to avoid Go channel backpressure, formats delta prompts, and translates `<tool_call>` blocks.
- [`custom_agent.py`](custom_agent.py): Defines the Markdown agent `agy` is spawned as (`excludeDefaultComponents: true`, `read_file` only), gates it on the verified `agy` version, and drops it for the rest of the process when `agy` rejects it.
- [`process.py`](process.py): Detects the `agy` binary, reads OS keyring tokens (Linux, macOS, Windows), creates isolated HOME symlinks, terminates process trees, and spawns console-subsystem children with `CREATE_NO_WINDOW` on Windows.
- [`stream.py`](stream.py): Parses streaming JSON events from `agy`, emits token chunks, detects native tool abort signals, tracks per-turn usage deltas, and reports why a turn ended without a `result` event (`stream deadline` or `stdout closed`, elapsed time, age of the last stdout line).
- [`accounts.py`](accounts.py): Multiple accounts on the Hermes credential pool. Label validation, account homes (`~/.agy-accounts/<label>/`, derived from the label only), selection (`ANTIGRAVITY_CONFIG_DIR`, `ANTIGRAVITY_ACCOUNT`, pool priority 0 if the user chose it: the per-Hermes-home `antigravity-selected.json` marker, `SelectionRequired` after any removal), typed `AccountError`s, `register_account`. Fail closed: a selected account is served by its own token or not at all.
- [`account_command.py`](account_command.py): `/antigravity list|use <label>` as text (`profile.accounts_command`); [`companion/`](companion/): the standalone plugin that registers the slash command and forwards to it. Each account row has its own placeholder token (`accounts.placeholder_for`), migrated once by `accounts.migrate_placeholders`.
- Model ids `<agy id>@<label>` (accounts.py `split_model_id`, `resolve_request`; models.py `account_model_rows`; client.py `_ensure_bound`): the account of a request comes from its model id, resolved per request. Rules in README "One model row per account"; at most one explicit selector decides, never another account on failure.
- [`account_auth.py`](account_auth.py): The provider's `auth_handler` for `hermes auth add|status|logout|refresh`. Sign-in is agy's own; success is the token file, never the exit code.
- [`plugin.yaml`](plugin.yaml): Plugin manifest for Hermes Agent and the catalog registry.

---

## 2. Development and Testing

- **Test Suite**: Run the test suite before committing:
  ```bash
  PYTHONPATH=/usr/local/lib/hermes-agent:. pytest
  ```
  On the VPS Hermes is at `/home/hermes/.hermes/hermes-agent` and the Hermes venv's Python must run pytest.
  The multi-account tests (`tests/test_account*.py`, `tests/test_pool_gate.py`, `tests/test_smoke_script.py`) are hermetic: a fake `agy`, a fake HOME and a fake Hermes home from `tests/conftest.py`. Two older tests are not: `test_base_model_and_effort_resolution` and `test_an_unrelated_request_drops_the_note` resolve and spawn the host's real `agy`.
- **Multiple accounts**: a selected account must never be served by another account, the host default login, `/root` or the keyring. Keep every account-specific path behind `accounts.py` and `process.py`'s `config_dir` argument, and bind the account when the client is created.
  The suite is hermetic. `conftest.py` isolates `$HERMES_HOME` (so provider
  discovery cannot re-register a copy of the plugin installed there) and
  re-registers the source tree's profile before every test (the repository root
  is a Python package, so pytest and the test modules each import
  `__init__.py` again, and the registry is last-writer-wins).
- **Security Boundaries**:
  - Do not add `--dangerously-skip-permissions` to default arguments.
  - Preserve isolated HOME directory sandboxing and token symlink safeguards.
- **Async Compatibility**: Ensure the facade returns awaitable completions and async-iterable streams (`HERMES_SKIP_ASYNC_WRAP = True`).

---

## 3. Release and Upstream PR Protocol

Before cutting a release or updating the catalog pin, follow the protocol in [`.agents/skills/hermes-catalog-release/SKILL.md`](.agents/skills/hermes-catalog-release/SKILL.md).

### Summary Checklist
1. **Order of Operations**:
   - Update `README.md` to document new features, configuration, model compatibility, or caveats.
   - Update `version:` and `description:` in `plugin.yaml`.
   - Run tests (`pytest`).
   - Commit: `git commit -am "release: vX.Y.Z"`.
   - Push `main` to `origin/main` before creating the tag. CI verifies that the tag commit exists on `origin/main`.
   - Create and push tag `vX.Y.Z`.
   - Verify the published release with `gh release view vX.Y.Z`.
2. **Upstream Catalog PR**:
   - In `/usr/local/lib/hermes-agent`, branch from `main`: `catalog/bump-antigravity-pin-v<slug>`.
   - Update `plugin-catalog/antigravity-subscription-directsdk.yaml` with the 40-character commit SHA, version, and concise description (under 800 chars, no changelog bloat, single unified disclosure).
   - Validate catalog: `python3 scripts/validate_plugin_catalog.py plugin-catalog/antigravity-subscription-directsdk.yaml`.
   - Validate plugin: `hermes plugins validate /root/.hermes/plugins/antigravity-subscription-directsdk`.
   - Push to fork and open a PR against `NousResearch/hermes-agent:main`.
3. **PR Writing Style**:
   - English only.
   - Lead with facts and measurements.
   - Avoid buzzwords: "intelligent", "smart", "crucial", "game-changing", "seamlessly".
   - Avoid throat-clearing: "Here is what changed", "In order to".
   - No em dashes. Use colons or periods.
   - Active voice. Cite file paths, token limits, byte counts, and error signatures.
   - Qualified issue links: never use bare `#15` or `(#16)`. Use `soyelmismo/hermes-antigravity-subscription#15` so GitHub does not link to unrelated upstream issues.
