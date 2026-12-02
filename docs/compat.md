# Compatibility record

The plugin depends on undocumented `agy` behaviour. Record the known-good combination after every successful acceptance run, and compare `agy --version` with it after any update.

## Known-good combinations

| Date | agy | Hermes | Plugin commit | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| 2026-11-28 | 1.5.19 | v0.23.4 (2026.9.24) | `feat/multi-account` (unit tests only) | Phase 1 read-only investigation and the hermetic test suite. **No real sign-in and no live request has been run.** Acceptance on the VPS (owner present for the sign-ins) is pending; this row is not yet a known-good record. |

## Observed on floki (2026-11-29, real sign-in of two accounts)

First real run of the installed fork (plugin `1.0.35+multi.1`, Hermes user `hermes`, a real terminal). Observations reported by the owner; nothing here was reproduced by the test suite, which uses a fake agy.

- **Token file name:** `antigravity-oauth-token`, in `<account home>/.gemini/antigravity-cli/`, mode `0600`. The code and the first test fixtures assumed `jetski-standalone-oauth-token` (the name agy 1.2 introduced). Nothing broke: `process._TOKEN_FILENAMES` lists both names, `accounts.token_path()` and `resolve_real_token_path()` scan that tuple, and `hermes auth status` found the account through the second name. Why agy 1.5.19 writes the older name in this mode is not known (UNVERIFIED: it may depend on the storage backend that file storage selects). Tests: `test_both_token_file_names_sign_an_account_in`, `test_when_both_names_exist_the_jetski_one_wins`. If a future agy uses a third name, `hermes auth add` fails and lists the file names it found.
- **Directories:** the account directories are mode `0700`.
- **Storage switch confirmed:** the agy log line `Using file-based token storage because SSH session detected` (`composite_token_storage.go:135`) appears for the account spawns, so `SSH_CONNECTION` does select file storage.
- **Host login untouched:** no token appeared in the host `~/.gemini`.
- **agy version:** take it from `agy --version` on the host and put it in the table below when the acceptance run is recorded. This record does not state a version because it was not captured with the report.
- **Terminal bug found and fixed:** `hermes auth status` printed `^[[>1;4000;49c` before each account row and left `1;4000;49c` in the shell input. That is a terminal Secondary Device Attributes reply: the `/usage` probe run for each account inherited the terminal's stdin, agy queried the terminal and the answer went to the shell. With `< /dev/null` the output was clean. Fix: every non-interactive agy spawn (usage, models, version probes) gets `stdin=DEVNULL` and its own session; `scripts/smoke.sh` redirects stdin from `/dev/null`. Only the sign-in in `hermes auth add` keeps the terminal, because it prompts. Tests in `tests/test_probe_stdin.py` use a real pty.

## Platforms

The account design (file token storage forced by `SSH_CONNECTION`, no D-Bus, token under `<account home>/.gemini/antigravity-cli/`) was observed on Linux with agy 1.5.19 only. On macOS and Windows agy keeps its session in the system keychain or Credential Manager unless it is told otherwise; whether `SSH_CONNECTION` forces file storage there is not verified. Treat multiple accounts as Linux-only until it is.

## What breaks when agy changes

| Dependency | Where it lives | Symptom when it changes |
| :--- | :--- | :--- |
| Token file name and location | `process._TOKEN_FILENAMES`, `resolve_real_token_path()`, `accounts.token_path()` | "not signed in" although sign-in succeeded; `hermes auth add` reports no token file and lists the files it found |
| File vs keyring storage, the SSH-variable switch | `process.build_child_env(account_mode=True)` | Token never appears in the account directory |
| `HOME` isolation | `client.py`, `accounts.py` | Accounts overwrite each other or all resolve to one login |
| `agy models` output format | `models.parse_catalog()` | Empty picker, fallback catalog warning in the log |
| `agy -p "/usage" --output-format json` schema | `usage.py` | `/usage` empty or wrong quota |
| `stream-json` events and CLI flags | `stream.py`, profile `process_args` | Turns end without a result, protocol errors |
| Custom agent gate by `agy` version | `custom_agent.py` | Agent rejected, falls back to agy's default agent |
| Sign-in prompt text and its 60 s wait | `account_auth.py` | `hermes auth add` times out |

## Observed on floki during acceptance (2026-11-29, installed fork `6455a43`, three real accounts)

Reported by the operator unless marked "checked here".

- **agy updated itself before the plugin was installed.** 1.5.19 (sha256 starts `1030610322de1107`) became **1.5.20** (sha256 starts `f4fd2a6b777d25a1`, binary mtime 08:42 on 2026-11-29); the plugin was installed at 09:28. Checked here: the binary on the host still reports `1.5.20` with that sha256 prefix. Nothing in the plugin can have caused it (its own agy children set `AGY_CLI_DISABLE_AUTO_UPDATE=true`, and the install came later), so the update came from an agy started some other way (UNVERIFIED which). Treat 1.5.20 as the version under test; the table above gets a row only when the acceptance run passes.
- **Permissions.** Each account directory is `0700`. Inside it the `.gemini` subdirectories are `0755` and the token file is `0600`. agy creates those subdirectories, not the plugin; the `0700` account directory is what keeps them private.
- **Quota right after a sign-in.** The first `hermes auth status` of a fresh account showed "quota unavailable" once and real values on the next run. The cause was not investigated (UNVERIFIED; a cold first `/usage` call is one candidate). `status` makes one attempt per account and does not retry: run it again before suspecting the account.
- **Unknown model ids.** `hermes -z ... --provider antigravity-subscription-directsdk` without `-m` inherited the configured default model `gpt-6.2-sol`; agy got `--model gpt-6.2-sol`, every write to the worker ended in `BrokenPipeError`, and the CLI waited for its 180 s timeout. What real agy does with an unknown model id after a valid login is **not verified**: checked here with a throwaway HOME and no login, agy exits 1 with "authentication required" for a good and a bad model alike, so the auth check comes first and hides model validation. The plugin therefore no longer asks agy: a model id that is not in the account's `agy models` list (or the built-in table, or, when that list is unavailable, a `gemini-`/`claude-` family name) fails at once with `Unknown model "<id>" for Antigravity account "<label>"`, which Hermes classifies as a permanent model-not-found error. A worker that ends before reading the prompt twice in a row now fails with its exit code and agy's own stderr instead of a raw `BrokenPipeError`.

## Hermes core

| Core | Result |
| :--- | :--- |
| v0.23.4 | Phase 1 and the first acceptance. |
| v0.23.5 (`a428f5344f`) | The whole suite runs against it with no failures (797 passed before the picker work; the count with it is in the pull request). The picker work reads these core paths, so re-check them after a core update: `agent/account_usage_cache.py` (`_identity_id_for`, `remember_account_usage`), `agent/account_usage.py` (`fetch_account_usage`, the plugin hook call), `hermes_cli/inventory.py` (`_pool_usage_accounts`), `hermes_cli/auth.py` (`write_credential_pool`), `agent/credential_pool_admin.py` (`move_entry`) and `agent/client_lifecycle.py` (the request-client slot). `tests/test_placeholder_migration.py` and `tests/test_account_usage_rows.py` run them. |

Per-account model rows (`<model>@<label>`) rely on core leaving the id untouched (`parse_model_switch_args`, `normalize_model_for_provider`, `validate_requested_model`, `switch_model`, `persist_model_selection`; `tests/test_model_rows_core_contract.py` runs them) and on the desktop's family collapse (`apps/desktop/src/store/model-visibility.ts`: `X-fast` folds into `X`, `X-<8 digits>` is dropped when `X` exists), which is why such labels get no rows. Re-run those tests and look at the picker after every Hermes or desktop update.

## Quota errors and the credential pool (1.0.35+multi.6)

The plugin raises `AntigravityQuotaError` (code `antigravity_quota`) for every confirmed quota or credits failure of agy (`Individual quota`, `quota exceeded`, credits too low, billing cap; a bare `RESOURCE_EXHAUSTED`/`code 429` is not enough), and `_classify_antigravity_error` answers `reason=unknown` with no retry, rotation or fallback. Checked against core v0.23.5 (`a428f5344f`) by `tests/test_quota_pool_isolation.py`: `unknown` is not in `RETRYABLE_CLIENT_REASONS` (`agent/error_classifier.py`), so `settle_unrecovered_error` (`agent/turn_api_error.py`) ends the turn after one request, and `recover_with_credential_pool` (`agent/agent_runtime_helpers.py`) returns `(False, ...)` for it without marking a row. `provider_policy_blocked` was the other candidate; `unknown` passes the same test and is the less specific claim. The same hook gives an untyped plugin-prefixed quota message the same verdict. The hook is total: `_classify_antigravity_error` wraps the inner classifier, never raises, answers only reasons in `ANTIGRAVITY_VERDICT_REASONS` (`unknown`, `upstream_rate_limit`, `overloaded`, `timeout`, `server_error`, `context_overflow`, `incomplete_response`, `auth_permanent`) and forces `should_rotate_credential` and `should_fallback` to False. `tests/test_quota_round3.py` (T2) checks that every allowlisted name exists in `FailoverReason` and that none marks or swaps a pool row, using the real `recover_with_credential_pool`. A bare 429 is `upstream_rate_limit` (core returns before any mark) and gets a bounded retry; so is a structured 429 (`status_code`, `error_code`/`code` `429`/`resource_exhausted`, or an SDK class named `RateLimitError`), always after the confirmed-quota and explicit-overload checks (`tests/test_quota_round4.py` runs core's real `classify_api_error`). Precedence lives in `AntigravityStream._final_error`: quota/credits evidence beats an incomplete tool frame, a stall and the original error, and every source is judged before a generic error is returned: the typed error, the early error, the result/error field and the agy log of that request (the log directory is captured when the stream is created, so a later rebinding cannot redirect it), so a generic "interrupted" never hides a quota line; non-stream calls consume the same stream. There is no `finish_reason=stop` tail: after visible text the stream raises the typed error, core logs "Streaming failed after partial delivery", the one-shot exit code is whatever core's `_single_query_exit_code` (`hermes_cli/cli_single_query.py`, via `turn_exit_code`) returns for a failed turn, which is 1 (the probe calls that mapper instead of hardcoding it), and a 60 s latch (`accounts.latch_quota`/`latched_quota`, key = internal account key + resolved model id; the config-directory override and the legacy default login use `DEFAULT_ACCOUNT_KEY` (empty, never a valid label) for both store and lookup, and show the label "default" only in messages) refuses core's continuation request before agy starts. Residual: after core's own retries on a transient error it may switch to a configured fallback model (accepted, never for quota or credits). `tests/test_quota_loops.py` runs real `AIAgent` turns in a child process (`HERMES_DISABLE_LAZY_INSTALLS=1`) and compares dispatch counts with d4860ca for overload, stall and network blip. The fake agy reads the user turn before it answers (as a real worker does): without that a fast scripted exit raced the client's stdin write, BrokenPipe made the plugin respawn once and the overload count was 19 instead of 18 under load; the probe also injects every core wait to zero. Re-run both files after a core update; if core starts acting on `unknown`, switch the reason in the hook and the two assertions that name it.

Round 5 (1.0.35+multi.7): the agy log is read by one helper, `process._check_early_quota_error`, which returns the newest confirmed quota/credits line before any ambiguous 429 line and carries the kind on the result (`QuotaHit.kind`); the watchdog, the exit-code paths and `_final_error` read that kind (confirmed: typed error and latch; ambiguous: retryable `upstream_rate_limit`, no latch). The scan is per turn: `snapshot_agy_logs` (called in `client.py` before the turn is written or agy is spawned) records each `cli-*.log` (device, inode, size) and only bytes written after it count; a truncated or replaced file is read from its start. Known limit: a file rewritten in place, same inode, to a size not smaller than before is not seen as new. `tests/test_quota_round5.py`.

## Shape of `agy -p "/usage"` (read on 2026-11-29, agy 1.5.20, three accounts)

`command.data.groups` is a list with one entry per quota group, each with its own buckets and ids: `Gemini Models` (`gemini-weekly`, `gemini-5h`) and `Claude and GPT models` (`3p-weekly`, `3p-5h`), each bucket with `remaining_fraction` and `reset_time`. The groups are independent: one account had `gemini-weekly` at 0 (and no `gemini-5h` bucket) while both `3p` buckets were 1, and a Gemini model on it answered "Individual quota reached". A group nobody has used reports `reset_time` `1970-01-01T00:00:00Z`. The picker's "Limited" state depends on this (`usage._account_scoped_groups`); re-read the shape after an agy update.

## When agy updates or something breaks

1. **Detect.** Compare `agy --version` with the table. Check `~/.gemini/antigravity-cli/log/` and the Hermes log.
2. **Contain.** Do not run `hermes auth add` or re-login in a loop: repeated failed sign-ins raise the risk of the Google account being flagged. Stop after one failed attempt and investigate.
3. **Smoke test one canary account only:** `scripts/smoke.sh <label>`. Note exactly which step fails. Never test a new agy on every account at once.
4. **Check upstream first:** `git fetch upstream && git log --oneline HEAD..upstream/main`. Upstream usually fixes agy breakage quickly.
5. **Upstream has the fix:** merge `upstream/main` into `feat/multi-account` (normal merge, no force-push). Conflicts should stay within the small hooks in `process.py`, `models.py`, `usage.py`, `client.py`, `custom_agent.py` and `__init__.py`. Run the full suite, then the smoke test on the canary, then the other accounts.
6. **No upstream fix yet:** switch Hermes to another provider, or restore a backed-up agy binary if the owner approves. Do not work around a changed login by reading or copying tokens.
7. **The break is in the account code** (isolation variable, token location): re-run the Phase 1 observations against the new agy, update `accounts.py` and its tests, and record the finding here.
8. Update the table above with the new known-good combination.

## Preventive care

- Keep a copy of the known-good agy binary (`cp -a ~/.local/bin/agy ~/agy-backups/agy-<version>`). Ask the owner before relying on a downgrade: agy may refuse it or migrate state.
- Every agy child the plugin starts sets `AGY_CLI_DISABLE_AUTO_UPDATE=true` (agy logs "Auto-update disabled via environment variable"). Your own interactive `agy` is not covered.
- Keep `hermes plugins auto-update` off for this plugin id; the catalog publishes a plugin with the same id and `hermes plugins update` may replace the fork. After any update run `hermes plugins show antigravity-subscription-directsdk` and confirm the source is still the fork.
- After `hermes update`: `hermes plugins doctor antigravity-subscription-directsdk`, the full suite with the new core on `PYTHONPATH`, and the smoke test. Re-check the `auth_handler` contract if `hermes auth add` starts failing.
- Google signalled a change for Gemini plans in third-party apps for 2026-12-02 with no details published as of 2026-11-28. Re-evaluate this approach after that date.
