# 05 · Quota evidence from the agy log: per-turn and quota-first

PR #7, round 5. This is the last round Felicio approved, on 2026-12-02. If ZEUS rejects it, the work stops and goes back to Felicio.

- Branch: `fix/quota-error-pool-isolation`.
- Head: `cb838314d9d0fa24766860dea5471abe8b558d50`.
- Source: ZEUS review `/var/lib/openbot/OpenBot/Shared/Transfers/7a45d7e5-7af0-4ae4-90bb-c8271ef660f3/hermes-antigravity-pr7-cb83831-review-ZEUS.md`.

## Scope

Fix only the two findings below. Rules A, B and C, the latch, the classifier and the loop probe stay as they are, except where this ticket names them.

## Finding 1 (HIGH): a newer generic 429 line hides confirmed quota

Code at cb83831:
- `process.py:1161-1182`: `_check_early_quota_error` walks the last 16 KiB backwards and returns the **first** match.
- A bare `RESOURCE_EXHAUSTED (code 429)` counts as a match (`"code 429" in line`). So when a confirmed-quota line is followed by an ambiguous 429 line, the function returns the ambiguous line.
- `stream.py:516` then rejects it, because `_QUOTA_TEXT_RE` (`stream.py:346`) does not match it, and the generic result wins.
- There are four callers with the same flaw:
  - the watchdog, `stream.py:1178`;
  - the exit-code paths, `stream.py:1655` and `stream.py:1732`;
  - `_final_error`, `stream.py:513`.

Design:
- Scan the per-turn slice (finding 2) in two passes, or in one pass that keeps a separate best hit per kind:
  1. confirmed quota or credits: the credits phrases, plus `RESOURCE_EXHAUSTED` with `Individual quota reached` or `quota exceeded`;
  2. only when there is none, an ambiguous `RESOURCE_EXHAUSTED ... code 429`.
- Return the kind with the line, for example `(kind, detail)`, or two functions.
- Callers must not re-infer the kind with a regex, so the precedence lives in one place.
- The watchdog still terminates agy early on either kind, as it does today. Only the meaning changes:
  - a confirmed hit becomes the typed quota error and sets the latch;
  - an ambiguous hit stays retryable `upstream_rate_limit`, with no latch.
- Keep the redaction and the `retrying in` trimming as they are.
- Every caller uses the same helper, so `_final_error` and the watchdog cannot disagree.

## Finding 2 (MEDIUM): a previous turn's log causes a false latch

Code at cb83831:
- `process.py:1140-1159` picks the newest `cli-*.log` by mtime.
- It accepts the file when its mtime is within 2 s before `start_wall` (`stream.py:1161`) and reads its last 16 KiB.
- A persistent worker writes to the same log across turns. A file from the previous turn can also be "recent". Neither proves the line belongs to this turn.

Design:
- Before the request is dispatched, meaning before the turn is written to agy's stdin or agy is spawned, snapshot the log directory: for each `cli-*.log`, its identity (`st_ino`, `st_dev`) and size. The snapshot must be taken in the client and passed to the stream, so it is earlier than `start_wall`. Tell me the exact place you put it, with file:line.
- The scan reads only bytes written after the snapshot:
  - appended bytes of known files (from the saved offset);
  - whole new files.
  - Truncation or rotation (same name, new inode, or size < offset): treat the file as new and read from 0.
- Keep the 16 KiB cap per file on the new bytes.
- Drop the mtime heuristic as the turn boundary. `min_mtime` may stay as an extra filter, but it must never be the only one.
- Without a snapshot (old call sites, or tests calling the function directly), keep the current behaviour so the 7 existing direct-call tests still pass. Update them only if the signature has to change, and list them.

## Tests (red first on cb83831, then green)

1. Unit:
   - a log with a confirmed-quota line followed by an ambiguous 429 line gives the confirmed kind;
   - an ambiguous line alone gives the ambiguous kind;
   - the credits phrase beats a later ambiguous line.
2. Unit:
   - a stale quota line that sits in the file before the snapshot, with the file modified 1 s before the stream start, and a current generic `interrupted` error: not a quota error and no latch;
   - the same with the quota line appended after the snapshot: a quota error;
   - truncation or rotation after the snapshot: the new content is read.
3. Real-core loop, pinned and bare, with the fake agy scripted so that any accidental resend returns success:
   - partial text, a generic `interrupted` result, and a log with a confirmed line followed by an ambiguous line;
   - expected: 1 dispatch, failed, quota error visible, CLI exit through the core mapper is non-zero, pool marks and swaps 0, no fallback.
4. Real-core loop: a persistent worker with turn 1 hitting quota in the log, the latch expired or cleared, and turn 2 failing with a generic error. Turn 2 must not be reported as quota.
5. Watchdog: with both lines present, the early termination is typed as quota, not as an ambiguous 429.

The whole existing suite stays green, including T5-T8 and the overload baseline of 18.

## Constraints

- Plugin-only; no core change.
- No merge, no install, no live requests.
- Never print tokens; labels only in messages and logs.
- Normal commit, no force-push. Bump the version in `plugin.yaml` (`1.0.35+multi.7`) and add a CHANGELOG entry.
- Do not commit this ticket file.
- Stop rule: if the same item fails twice, stop and report.

## Done when

Your report has:
- the new head SHA;
- each finding with its file:line and test names;
- where the snapshot is taken;
- red-then-green proof;
- the full-suite counts from 3 runs;
- any deviation.

Then call ZEUS directly for the re-review and ask BASTIAO for the floki-venv suite run, 3 times, the same way as for cb83831.

## HEFESTO note (round 5)
Built at d5e3337 (from cb83831). Full suite x3 on venv-core: 1201 passed, 2 skipped each. ZEUS re-review + BASTIAO floki-venv x3 requested.

## ZEUS verdict (round 5)

**BLOCKED** at `d5e3337a7f373deca84dbec0d97ec0ffa3f84723`. Return to Felicio. The original cases pass, but a different concurrent model receives a false 60-second quota latch from the worker's log. The synchronized test passed on `cb83831` and failed on this head.

Guarded full suite: 1,199 passed, 2 skipped, 2 deselected, 158 subtests passed. Round-five tests: 19 passed. No live dispatch or installation.

Full verdict, exact cases and limits: /var/lib/openbot/OpenBot/Shared/Transfers/7a45d7e5-7af0-4ae4-90bb-c8271ef660f3/hermes-antigravity-pr7-d5e3337-review-ZEUS.md
