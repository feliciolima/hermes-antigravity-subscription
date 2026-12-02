# Decisions

Owner decisions for the quota / pool-isolation work (PR #7). All dated 2026-12-02. Newest last.

| ID | Date | Decision | By |
|---|---|---|---|
| D1 | 2026-12-02 | The fix is plugin-only: no change to Hermes core and no upstream pull requests. | Felicio |
| D2 | 2026-12-02 | No rotation between accounts: a quota or credits error on one account never benches, rotates or swaps another account's credential. | Felicio |
| D3 | 2026-12-02 | A quota or credits error is shown to the user (account named, reset time if known) and the classify verdict never asks for fallback (`should_fallback` is False). | Felicio |
| D-A | 2026-12-02 | Core's fallback model after its own retries run out on a transient error is accepted: floki has no fallback chain configured. It never applies to quota or credits. | Felicio |
| D-B | 2026-12-02 | Not needed: scenario T6 shows the turn failing with exit code 1 (core's own one-shot mapper), so no extra handling of partial text is added. | Felicio |
| D-C | 2026-12-02 | A confirmed quota or credits error latches that account and model for 60 s, in process memory only; the continuation request is refused without starting agy. | Felicio |
| D-R5 | 2026-12-02 | Round 5 is the final review round for PR #7. If the reviewer rejects it, the work stops and goes back to Felicio. | Felicio |

No client or account data is recorded here; tests use synthetic labels and tokens only.
