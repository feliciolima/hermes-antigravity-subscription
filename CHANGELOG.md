# Changelog

## 1.0.35+multi.7

- Fix: confirmed quota/credits evidence in agy's log is never hidden by a newer ambiguous `RESOURCE_EXHAUSTED ... code 429` line. One helper (`process._check_early_quota_error`) picks the newest confirmed line first, else the newest ambiguous one, and returns it with its kind (`QuotaHit.kind`). The watchdog, both exit-code paths and `_final_error` all read that kind; none re-infers it from the text. Confirmed is the typed quota error and sets the latch; ambiguous stays the retryable `upstream_rate_limit`, with no latch. The watchdog still ends agy early on either kind.
- Fix: the log is read per turn. The client snapshots each `cli-*.log` (device, inode, size) before the turn is written to agy or agy is spawned (`snapshot_agy_logs`, `client.py`), and the scan reads only bytes written after it: appended bytes of known files, whole new files, and a truncated or replaced file from its start (16 KiB cap per file on the new bytes). A line a previous turn left in the same file can no longer latch the account. Without a snapshot the old newest-file scan with the `min_mtime` filter stays.
- Known limit: a file rewritten in place to a size at least as large as before, with the same inode, is not seen as new.
- Tests: `tests/test_quota_round5.py`; `loop_probe.py` can run a second turn (`PROBE_TURN2`).

## 1.0.35+multi.6

- Fix: the classify hook is total and pool-inert. It never raises or returns nothing, answers only reasons from an allowlist (`ANTIGRAVITY_VERDICT_REASONS`, all names that exist in core's `FailoverReason`), and never asks for rotation or fallback. An ambiguous 429 (`RESOURCE_EXHAUSTED`/`code 429` without a quota phrase) is `upstream_rate_limit`, an overload text is `overloaded`; both keep a bounded retry (3 dispatches at most) and mark no pool row. Confirmed quota/credits stay `unknown`, not retryable.
- Fix: quota or credits evidence now wins over an incomplete tool frame, a stall and the original error, in one place (`AntigravityStream._final_error`), also for non-stream calls (they consume the same stream). The `finish_reason=stop` tail is gone: the turn ends as a failed turn (core's one-shot exit code, 1) with the partial text and the account line, after one dispatch.
- New: a 60 s in-memory latch per account and model. After a confirmed quota/credits error the same account and model is refused without starting agy ("not re-sent; checked N s ago"). A pinned `model@label` and a bare model that resolves to the same account share the entry. The latch is process memory only.
- Fix (round 4): every evidence source is judged before a generic error wins: a result such as "interrupted" no longer hides a quota line in the agy log of that request (the log directory is captured when the stream is created).
- Fix (round 4): the config-directory override and the legacy default login store and look up the latch under one internal key (`DEFAULT_ACCOUNT_KEY`), separate from the display label "default"; a registered account named "default" cannot collide.
- Fix (round 4): a structured 429 (status code, error code, SDK `RateLimitError`) is `upstream_rate_limit`, after confirmed quota and explicit overload.
- Tests (round 4): the loop probe calls core's real one-shot exit mapper (value 1, not a hardcoded 2); the fake agy reads the user turn before answering, which removes a load-dependent 19th dispatch in the overload count (BrokenPipe respawn); `tests/test_quota_round4.py`.
- Known and accepted: once core's retries run out on a transient error it may try a configured fallback model; never for quota or credits.
- Fix: indentation of the `account_pinned=` arguments in `client.py`.
- Tests: T1-T4 in `tests/test_quota_round3.py`; T5-T8 run whole `AIAgent` turns in a child process (`tests/loop_probe.py`, `tests/test_quota_loops.py`). The two in-process loop tests were removed.

## 1.0.35+multi.5

- Fix: a 429 or "credits too low" on one account no longer benches, rotates or retries Hermes' credential pool. The plugin raises a typed `AntigravityQuotaError` that names the account, and its classify hook answers a verdict the pool does not act on (`reason=unknown`, no retry, rotation or fallback). The chat shows one line: which account is out of quota, when it resets if known, and how to pick another.
- Same rule for bare model ids (the message names the default account). Transient errors keep today's retry.
- Error and log lines carry the account label only.
- Billing text that arrives untyped now gets the same inert verdict (it was `billing` with fallback).
- Fix: a quota result that arrives after text was already streamed ends the reply with the account line instead of triggering core's continuation request (one dispatch).
- Fix: a quota/billing result that lands while the stall watchdog ends agy is typed and redacted like any other; ordinary hangs keep the stall diagnosis (also redacted).
- Fix: only confirmed quota/credits text is inert. An overload carrying `RESOURCE_EXHAUSTED` or `code 429` keeps today's retry.
- Copy: a fixed `model@label` request is told to pick another account's row or `/model <model>@<other-label>`; `/antigravity use` is described as the bare-model default. Credits get their own line.
