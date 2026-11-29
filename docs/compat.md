# Compatibility record

The plugin depends on undocumented `agy` behaviour. Record the known-good combination after every successful acceptance run, and compare `agy --version` with it after any update.

## Known-good combinations

| Date | agy | Hermes | Plugin commit | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| 2026-11-28 | 1.5.19 | v0.23.4 (2026.9.24) | `feat/multi-account` (unit tests only) | Phase 1 read-only investigation and the hermetic test suite. **No real sign-in and no live request has been run.** Acceptance on the VPS (owner present for the sign-ins) is pending; this row is not yet a known-good record. |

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
