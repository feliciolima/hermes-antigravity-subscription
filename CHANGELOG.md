# Changelog

## 1.0.35+multi.5

- Fix: a 429 or "credits too low" on one account no longer benches, rotates or retries Hermes' credential pool. The plugin raises a typed `AntigravityQuotaError` that names the account, and its classify hook answers a verdict the pool does not act on (`reason=unknown`, no retry, rotation or fallback). The chat shows one line: which account is out of quota, when it resets if known, and how to pick another.
- Same rule for bare model ids (the message names the default account). Transient errors keep today's retry.
- Error and log lines carry the account label only.
- Billing text that arrives untyped now gets the same inert verdict (it was `billing` with fallback).
