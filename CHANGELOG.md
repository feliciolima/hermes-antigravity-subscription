# Changelog

## 1.0.35+multi.6

- Fix: the classify hook is total and pool-inert. It never raises or returns nothing, answers only reasons from an allowlist (`ANTIGRAVITY_VERDICT_REASONS`, all names that exist in core's `FailoverReason`), and never asks for rotation or fallback. An ambiguous 429 (`RESOURCE_EXHAUSTED`/`code 429` without a quota phrase) is `upstream_rate_limit`, an overload text is `overloaded`; both keep a bounded retry (3 dispatches at most) and mark no pool row. Confirmed quota/credits stay `unknown`, not retryable.
- Fix: quota or credits evidence now wins over an incomplete tool frame, a stall and the original error, in one place (`AntigravityStream._final_error`), also for non-stream calls (they consume the same stream). The `finish_reason=stop` tail is gone: the turn ends as a failed turn (exit 2) with the partial text and the account line, after one dispatch.
- New: a 60 s in-memory latch per account and model. After a confirmed quota/credits error the same account and model is refused without starting agy ("not re-sent; checked N s ago"). A pinned `model@label` and a bare model that resolves to the same account share the entry. The latch is process memory only.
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
