# Antigravity Subscription DirectSDK Provider for Hermes Agent

<p align="center">
  <img src="assets/banner.jpg" alt="Antigravity Subscription DirectSDK Banner" width="100%" />
</p>

[![Hermes Agent Plugin](https://img.shields.io/badge/Hermes%20Agent-Plugin-purple.svg)](https://hermes-agent.nousresearch.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Tested with Hermes](https://img.shields.io/badge/Hermes-v0.21%2B-green.svg)](https://github.com/nousresearch/hermes-agent)

Hermes Agent model provider that routes inference through an active Google Antigravity account using the local `agy` binary.

This plugin lets Hermes use Gemini and Claude models through your existing Antigravity quota.

---

## How It Works

- **Token streaming**: Reads stdout chunks from `agy --output-format stream-json` and yields standard completion deltas. With no tool schema, deltas are sent as they arrive. With tools, text and calls are buffered until the turn passes validation, so a late native tool attempt cannot leave a partial answer or tool batch in Hermes. Older Hermes versions without streaming support keep the non-streaming path.
- **Stream timeouts**: Streaming calls use the read budget of the `httpx.Timeout` Hermes passes (for `agy://local`, normally `HERMES_API_TIMEOUT`, 1800 s) as the turn deadline. Scalar timeouts are unchanged; with no timeout the 300 s default applies. A turn that ends without agy's `result` event reports why reading stopped (`stream deadline` or `stdout closed`), the elapsed time, and the age of the last stdout line.
- **Tool call routing**: The model emits `<tool_call>` tags in text. The plugin parses these into OpenAI function call deltas, so Hermes executes tools on the host instead of `agy`. A literal `</tool_call>` inside a JSON argument does not end the frame, multiple calls in one turn get unique indices and ids, and a stream that ends inside an unfinished block fails the turn instead of returning the raw block as assistant text.
- **Prompt size**: Continuation turns skip an unchanged assistant reply that `agy` already has, including tool calls whose JSON was only reformatted by Hermes. On full sends, oversized tool calls older than the last eight assistant tool-call messages become plain historical notes, not executable frames. Recent calls and the active user request stay intact.
- **Early quota detection**: While waiting for the first content event, a log watcher aborts the turn on `RESOURCE_EXHAUSTED`/429 or credit-cap lines written during that turn. Log mtimes are compared in wall-clock time; `init` alone does not disarm the watcher, the first non-init event does.
- **Own agent instead of agy's**: On `agy` 1.5.16 or newer the plugin spawns `agy` with `--agent hermes-inference-backend`, a Markdown agent it writes under the isolated HOME (`.gemini/config/agents/`) with `excludeDefaultComponents: true`. That agent carries none of `agy`'s default prompt sections and none of its built-in tools except `read_file`, which the media pipeline needs. Same one-line question through the plugin on `gemini-3.8-flash-low`: the default agent answers "I am Antigravity", lists 15 native tools and costs 10,749 input tokens; this agent answers "My name is Hermes", lists `read_file` and `manage_task` and costs 1,218. Older `agy` versions, `ANTIGRAVITY_DISABLE_CUSTOM_AGENT=1`, an `--agent` already present in `ANTIGRAVITY_ARGS`, or a spawn `agy` rejects all fall back to the default agent.
- **Tool execution guard**: `agy` registers local system tools by default. This plugin runs `agy` in headless mode without permissions skip flags. If `agy` attempts to execute an internal tool step, the stream closes and terminates the child process. On the first blocked worker turn with host tools, the plugin discards provisional output and Hermes can retry with a concrete `<tool_call>` example. A second blocked attempt raises a provider error eligible for configured fallback instead of delivering a notice as the assistant reply.
- **Thinking effort mapping**: Maps Hermes reasoning effort settings (`low`, `medium`, `high`, and `xhigh` where the model supports it) to backend model variants (`gemini-3.8-flash-low`, `gemini-3.8-flash-high`).
- **Subagent concurrency**: Each completion turn runs in its own process group (`start_new_session=True`). Multiple Hermes subagents can request completions concurrently without shared state.
- **Windows console suppression**: On Windows, every console-subsystem child (`agy`, `cmdkey`, `taskkill`, and `agy models`) is spawned with `CREATE_NO_WINDOW`, so a GUI-hosted Hermes without a console of its own gets no visible console window per call. `AGY_CLI_DISABLE_AUTO_UPDATE=true` is set in the child environment so `agy`'s background updater cannot open one either.
- **Filesystem isolation**: Subprocesses run in an isolated, private temporary working directory per client and slash commands are disabled. Local `GEMINI.md` and `AGENTS.md` project files are not read.
- **Tool output pruning**: Old tool results (diffs, directory trees, test output) dominate wire payload in long sessions. The prompt builder keeps the last 8 tool results intact and caps older tool outputs at 300 characters. A 20k character safety limit with head/tail preservation guards individual tool calls. In a 336-message session, this cut wire payload from 600 KB to 180 KB (70% reduction).
- **Error classification and recovery**: `classify_api_error` detects `agy` PubSub stalls (`subscriber fell behind updates, stalled for 5s`), trajectory limits, and empty SUCCESS status (returning `context_overflow` with `should_compress: True`). It classifies credit balance exhaustion and billing caps as `billing` for immediate failover, and maps account verification and Terms of Service notices to `auth_permanent` to surface resolution links without retry loops.
- **Tool-call argument repair**: models escape shell and Python commands by hand inside `<tool_call>` JSON and slip in two ways: a backslash before a character JSON cannot escape (`find \( ... \)`, `grep 'a\|b'`) and a bare `"` inside a string (`f'{"DIR" if d else "FILE"}'`). The plugin repairs both at the decoder's error position by inserting a backslash (`\'` is the exception: JSON never escapes a single quote, so it becomes a plain `'`) and checks the repaired object against the tool schema. Only repaired arguments are checked against the schema; valid JSON passes through unchanged and Hermes validates it as before. A call it cannot repair is never handed to Hermes: on a worker the model is asked to re-emit only that call (at most twice); otherwise the turn fails without executing anything.
- **Prompt and cache usage**: `agy` reports fresh input and cache reads separately. The Chat Completions response reports their sum as `prompt_tokens` and preserves cache reads in `prompt_tokens_details.cached_tokens`. `total_tokens` adds completion tokens to the full prompt. This is token telemetry, not the subscription quota meter.
- **Usage after a resumed worker**: a worker reaped while idle resumes its agy conversation with `--conversation`, whose usage counters continue from the session total. The respawned worker starts from the previous worker's usage snapshot, so its first turn reports that call only instead of the whole session.

---

## Models

| Model | Suffix | LLM Context | Plugin Declared | Supported Efforts |
| :--- | :--- | :--- | :--- | :--- |
| `gemini-4-hydrogen` | `-low`, `-medium`, `-high`, `-xhigh` | 1M tokens | 460k tokens | `low`, `medium`, `high`, `xhigh` |
| `gemini-3.8-flash` | `-low`, `-medium`, `-high` | 1M tokens | 460k tokens | `low`, `medium`, `high` |
| `gemini-3.7-flash` | `-low`, `-medium`, `-high` | 1M tokens | 460k tokens | `low`, `medium`, `high` |
| `gemini-3.6-flash` | `-low`, `-medium`, `-high` | 1M tokens | 460k tokens | `low`, `medium`, `high` |
| `gemini-3.1-pro` | `-low`, `-high` | 2M tokens | 460k tokens | `low`, `high` |
| `gpt-oss-120b` | `-medium` only | 128k tokens | 128k tokens | `medium` |
| `claude-sonnet-4-6` | None | 200k tokens | 239k tokens | None (agy rejects `--effort`) |
| `claude-opus-4-6-thinking` | None | 200k tokens | 239k tokens | None (agy rejects `--effort`) |

**Dynamic discovery per account.** Available models and supported reasoning efforts are discovered dynamically from `agy models`. The picker reflects the exact models available on the user's account and subscription tier (including preview models or custom models configured in `agy` settings). A model that agy lists by bare name takes no `--effort`. A requested effort that the model lacks maps to the nearest supported one, the stronger on a tie (`medium` on `gemini-3.1-pro` becomes `high`). `xhigh` is a level of its own above `high` on agy 1.5.16: `gemini-4-hydrogen` takes it, a model without it gets `high`, and Hermes' `max` and `ultra` resolve to it. On the same prompt `gemini-4-hydrogen` spent 22.7k tokens thinking at `xhigh` against 13.1k at `high`. The result is cached for 15 minutes; a model the cached snapshot does not list triggers one re-probe per minute, so a family agy added resolves from the catalog instead of the prefix heuristics (issue #56 in `soyelmismo/hermes-antigravity-subscription`). When `agy models` fails, `models.py` serves an emergency fallback marked as a placeholder and logs one `warning` per minute with the cause (issue #55 in `soyelmismo/hermes-antigravity-subscription`), so a failed probe is not served as if it were the account's list. An `-xhigh` variant that `agy models` reports groups into its base model as the `xhigh` effort and is never listed as a separate bare-name model.

> **Claude Model Aliases**: Requests for `claude-sonnet-5-5` or `claude-opus-5-5` resolve dynamically if present in the user's `agy models` catalog; if the account lacks them, they gracefully fall back to `claude-sonnet-4-6` and `claude-opus-4-6-thinking`.

> **Gemini full sends are split into parts**: `agy` silently cuts one long Gemini user message and keeps only its head (a 397k-char history arrived with its middle and end missing). When a full send (new worker, gateway restart, history rewritten by compaction) is heavier than one part (`HERMES_ANTIGRAVITY_SEGMENT_WEIGHT`, default 90,000: one unit per ASCII character, two per non-ASCII character, about 60k tokens), the plugin sends it as consecutive turns of one `agy` conversation. Parts 1..N-1 ask for a bare `ACK`; those replies are consumed and never reach Hermes, and the usage Hermes sees is the final call alone. Cuts fall on message boundaries, so `<tool_call>` frames and tool results stay whole whenever they fit one part; a single message heavier than a part is split at line boundaries with continuation markers, so a frame inside it can straddle two parts. Each part is one extra model call (about 8-10 s each measured on `gemini-4-neon-low`). Gemini routes declare 460,000 tokens: one conversation accepted eleven ~56k-token turns with no error, but after a turn reports more than ~512k context `agy` runs its own checkpoint summary, so Hermes must compact first (460k = 512k - 32k output reserve - ~19k margin). Setting `HERMES_ANTIGRAVITY_SEGMENT_WEIGHT=0` disables splitting and returns Gemini routes to the 75,000-token single-message ceiling.

> **Trajectory Persistence & Context Length**: Multi-turn sessions persist across worker restarts via `agy --conversation <id>`, sending only incremental deltas on each turn. This bypasses `agy`'s single-message prompt trimmer. The plugin declares 239,000 tokens for Claude routes to Hermes (configurable via `HERMES_ANTIGRAVITY_CONTEXT_LENGTH` or `ANTIGRAVITY_CONTEXT_LENGTH`), ensuring Hermes auto-compaction triggers safely below `agy`'s internal checkpoint threshold (239,616 tokens / 256k - 16k output tokens) and preserves sovereign context control. Conversation databases are strictly isolated inside the worker's private temp directory and automatically purged on session resets (`/new`).

### Prompt recovery and delivery diagnostics

Tool-result turns restate the latest real user request in both full prompts and
worker deltas. Empty-response recovery nudges remain in the transcript, but do not
replace that request as the active objective. The provider recognizes the exact
known core nudge when private message markers have been stripped by the transport.
A new real user message still supersedes the previous objective.

Output-token-limit errors are retryable server errors without context compression.
Trajectory/context exhaustion continues to request compression.

The delivery warning from `delivery.py` is a heuristic, not a delivery guarantee.
It compares only fresh-context full sends on the same model/effort route. Worker
deltas and concurrent oneshots are excluded because their character counts cannot
be compared with whole-context usage. Cached input counts toward the diagnostic,
without changing the usage reported to Hermes. Missing usage does not erase the
previous valid sample. Set `ANTIGRAVITY_DISABLE_DELIVERY_WATCH=1` to disable it.

Blind spots: the first request, stable-size truncation, and normal incremental tool
loops. Changes in text density can still cause false positives. This warning does
not prevent or repair the upstream tail truncation tracked in
[issue 29](https://github.com/soyelmismo/hermes-antigravity-subscription/issues/29).
Split large single-shot inputs or use a provider that delivers them intact.
Reasoning text in `stream-json` remains blocked upstream: `agy` exposes no flag for it
([issue 31](https://github.com/soyelmismo/hermes-antigravity-subscription/issues/31)).

### Model Compatibility

`agy`'s default agent embeds its own system prompt ("you are Antigravity, you have `run_command`, `view_file`, ...") before the plugin's preamble. Some models obey `agy`'s prompt over the plugin's `<tool_call>` protocol and attempt native tool calls. The plugin terminates the worker on a disallowed native step and never forwards that invocation to Hermes.

| Model | `<tool_call>` Protocol | Notes |
| :--- | :--- | :--- |
| `gemini-4-hydrogen` | Follows | Runs Hermes' full toolset through the plugin's agent on `agy` 1.5.16 (Linux arm64). Not measured with `agy`'s default agent. |
| `gemini-3.8-flash` | Follows | Tested with full toolset (~40 tools) |
| `gemini-3.7-flash` | Follows | Tested with full toolset |
| `gemini-3.6-flash` | Ignores | Goes native even with a single tool schema |
| `gemini-3.1-pro` | Follows | Tested with full toolset |
| `claude-opus-4-6-thinking` | Follows | Tested with full toolset |
| `claude-sonnet-4-6` | Partial | Works with moderate toolsets (tested up to 10 tools); refuses or flips to native with large toolsets (~40 tools) |
| `gpt-oss-120b` | Follows | Tested with full toolset |

When Hermes supplied tools, a blocked worker turn discards its provisional answer and lets Hermes retry once with a concrete `<tool_call>` example in the prompt. A second native attempt is reported as an incomplete provider response, not assistant text, so Hermes can use a configured fallback. The table describes `agy`'s default agent, which is what runs on `agy` older than 1.5.16.

On `agy` 1.5.16 or newer the plugin runs its own agent instead (see **Own agent instead of agy's** above), so the persona prompt and the `run_command`/`write_file` tools are not there to obey. Measured on `claude-sonnet-4-6` with Hermes' 37-tool schema and a prompt that needs the `terminal` tool, 8 runs each: the default agent emitted `<tool_call>` 6 times and went native (`run_command`, neutralized, turn lost) twice; the plugin's agent emitted `<tool_call>` 8 times. `read_file` stays available for media, so a model can still attempt a native read of a non-media path; that step is neutralized as before. `gemini-3.6-flash` was not on the account used for the measurement, so its row is unverified under the plugin's agent.

---

## Environment passed to `agy`

Hermes often runs with gateway and dashboard secrets in its environment (`SLACK_BOT_TOKEN`, `TELEGRAM_BOT_TOKEN`, `*_API_KEY`, ...). `agy` is a closed-source binary and does not need any of them, so by default the child environment is the parent environment **minus credential-looking variables**: names containing `TOKEN`, `SECRET`, `PASSWORD`, `API_KEY`, `ACCESS_KEY`, `PRIVATE_KEY`, `CREDENTIAL(S)`, `AUTH`, `WEBHOOK`, `DSN` or `COOKIE`, and database/broker URLs (`DATABASE_URL`, `REDIS_URL`, `MONGO_URI`, ...). `SSH_AUTH_SOCK`, proxy and certificate variables are kept.

This default is a **name heuristic**: it cannot know what an arbitrarily named variable holds. For a guarantee of exactly what `agy` sees, use strict mode.

| Variable | Effect |
| :--- | :--- |
| `ANTIGRAVITY_ENV_PASSTHROUGH` | Comma-separated names to keep even if they look like credentials. |
| `ANTIGRAVITY_ENV_STRICT` | `1`, `true`, `yes` or `on`: pass only the baseline below plus `ANTIGRAVITY_ENV_ALLOWLIST` and `ANTIGRAVITY_ENV_PASSTHROUGH`. |
| `ANTIGRAVITY_ENV_ALLOWLIST` | Comma-separated names to add in strict mode. |

Strict baseline: `PATH`, `LANG`, `LANGUAGE`, `LC_*`, `TZ`, `TERM`, `TMPDIR`/`TEMP`/`TMP`, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` (and their lowercase spellings on POSIX), `SSL_CERT_FILE`, `SSL_CERT_DIR`, `SSH_AUTH_SOCK`, `DBUS_SESSION_BUS_ADDRESS` and `XDG_RUNTIME_DIR` (Linux keyring sign-in), `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT` (Windows), `AGY_CLI_DISABLE_AUTO_UPDATE` and `AGY_CLI_MODEL_API_MAX_RETRIES`. Names are matched case-insensitively on Windows.

---

## Security Model

```
┌─────────────────────────────────────────────────────────────┐
│                        Hermes Agent                         │
│  - Prompts and system instructions                          │
│  - Tool definitions and approvals                           │
│  - Host execution                                           │
└──────────────┬───────────────────────────────▲──────────────┘
               │ Prompt + tool schemas         │ Text with <tool_call> tags
               │                               │ parsed into completion chunks
┌──────────────▼───────────────────────────────┴──────────────┐
│       Antigravity Subscription DirectSDK Plugin             │
│                                                             │
│  1. Preamble tells the model to emit tool tags in text.     │
│  2. Omits --dangerously-skip-permissions to deny agy tools. │
│  3. Stream watcher kills agy if it emits a tool step.       │
│  4. Runs in private temp dir to ignore rules files.         │
└──────────────────────────────┬──────────────────────────────┘
                               │ Stdin / stdout (NDJSON pipes)
┌──────────────────────────────▼──────────────────────────────┐
│               Local `agy` CLI binary (Go)                   │
└─────────────────────────────────────────────────────────────┘
```

## Multimodal media

Image, video and audio attachments are embedded natively: the plugin materializes each attachment (local path, `file://` URI or remote URL) to a cache file and references it in the prompt as `[Image](/abs/path)`, which `agy` reads through its native `read_file` tool and uploads to Google as real pixels. No transcription, no auxiliary descriptions.

Hardening of the materialization path (`prompt.py`):

- Remote downloads only from publicly fetchable hosts: loopback, private, link-local, reserved, multicast and metadata addresses are refused, re-validating every redirect hop.
- Downloads stream to a `.part` file with a hard cap (25 MB) and are renamed into the cache only after passing the cap.
- Only `image/*`, `video/*` and `audio/*` content types are accepted; local paths and `file://` URIs must carry a known media extension. Rejected media is dropped fail-closed, never degraded to a raw reference.
- The cache lives under Hermes' own home (`get_hermes_home()/cache/agy_media`) and files are deleted when the session closes.

`agy` reads `settings.json` permissions only at spawn. When a turn references media the live worker's permission set does not cover, the plugin writes exact `read_file(<path>)` rules and respawns the worker with `--conversation`, preserving the agy conversation (verified end to end: red image on turn 1, worker respawn, blue image on turn 2, both read natively). Only the request that owns the worker turn may recycle it: a concurrent oneshot merges its rules into `settings.json` for its own spawn without terminating the active worker, already-authorized media skips the rewrite, and a settings failure releases the turn without discarding a healthy conversation.

The plugin also declares vision capability to Hermes' image router (`agent/models_dev` canonical schema): `gemini-*` and `claude-*` model ids (any effort suffix, aliases resolved, future families included) advertise `supports_vision`, so with `agent.vision_capability_first: true` user-attached images attach natively to the plugin's models and the configured `auxiliary.vision` describer stays reserved for text-only models. The declaration is prefix-based and does not depend on the agy model catalog being warm.

## Ephemeral sessions and cleanup

Every client runs `agy` with an isolated `HOME` inside a temp dir (`hermes_agy_*`); the user's real `~/.gemini` sessions, conversation index and brain are never touched. Cleanup layers:

1. `close()` kills the worker and removes the temp dir plus any materialized media files.
2. A Linux `/proc` sweep on client init (`reap_orphaned_plugin_workers`) terminates leftover plugin workers whose owning temp dir was already deleted — a Hermes process that dies without `close()` would otherwise leave an orphaned worker (PPID 1) holding a conversation open on the account; a 17-hour orphan was observed tangling other sessions' turns (2026-11-11).
3. Leftover temp dirs under Hermes' scratch are pruned by the normal 24h idle sweep.

Hermes Stop calls the client's `cancel()` hook to terminate its worker and concurrent
oneshots. Cancellation rejects buffered output and prevents automatic retries of the
stopped request. It retires that request client: Hermes poisons its request slot and
uses a fresh client for the next turn, sending the current transcript once without
resuming the stopped agy conversation. Workspace and media deletion remain the
responsibility of the owner's later `close()`. Inside an asyncio event loop, process
cleanup runs on a dedicated daemon thread.

Footprint is ~14 MB per live session (conversation DBs and logs). Nothing persists on disk after close, and nothing is created server-side beyond the account's normal conversations.

Multiple agy sessions on one account contend for the shared OAuth token: whoever refreshed last wins, and the loser logs "You are not logged into Antigravity" / "error getting token source" and produces no result. The plugin re-syncs the isolated token before every spawn and retries a turn once when the exact contention signature appears. Concurrent cascades are serialized server-side by subscription capacity: a second simultaneous session can surface a 503 "No capacity available" until the first turn finishes.

---

## Requirements

1. **Antigravity CLI**:
   `agy` must be installed and authenticated on the system.
   ```bash
   agy --version
   ```
2. **Hermes Agent**:
   Version `0.21.4` or higher (the `requires_hermes` floor in `plugin.yaml`).
   ```bash
   hermes --version
   ```
3. **`agy` version**:
   No minimum is enforced. On `agy` 1.5.16 or newer the plugin runs its own agent; older versions fall back to `agy`'s default agent (see **Model Compatibility**). The `xhigh` effort needs 1.5.16.

> **Optional: Linux keyring detection.**
> On Linux with a D-Bus session, `agy` keeps its session in the freedesktop
> Secret Service instead of a token file (credentials `service`/`gemini` +
> `username`/`antigravity`, the go-keyring convention). Detection uses
> `secret-tool`, falling back to `python3` with `secretstorage` when the CLI is
> absent or cannot answer (missing, spawn failure, timeout or non-zero exit).
> `secret-tool` prints the credential on its own stdout, so the plugin closes
> that stream and reads only the attribute lines on stderr; the scripted
> fallback reads attributes and labels and never asks for the secret. Either way
> the plugin never receives the stored secret. Installing `secret-tool` is not
> strictly neutral: the CLI path answers on the exact attribute pair, while the
> scripted path additionally matches a credential whose go-keyring label embeds
> "antigravity". Headless systems without a D-Bus session keep using the token-file
> path, so nothing extra is required there.
> ```bash
> command -v secret-tool   # optional: faster than the python3 fallback
> ```
> Install it with `libsecret-tools` (Debian/Ubuntu) or `libsecret` (Fedora/Arch).

> **SSH session variables.**
> `agy` switches to file-based token storage when it detects `SSH_CONNECTION`,
> `SSH_CLIENT`, or `SSH_TTY`. When no token file exists (credential lives in the
> OS keyring), the plugin strips these variables from the child environment so
> `agy` uses keyring authentication instead of failing. `SSH_AUTH_SOCK` is
> preserved. When a token file exists, the environment is unchanged.

> **macOS keychain.** On macOS `agy` keeps its session in the login keychain
> (a generic password with service `gemini` and account `antigravity`).
> Detection runs `/usr/bin/security find-generic-password` without `-g` or
> `-w`, which prints only the item's attributes, so the plugin never receives
> the secret and no keychain prompt appears. The keychain is found through
> `$HOME/Library/Keychains`, so the plugin links that directory into the
> isolated HOME it gives `agy`; otherwise the child `agy` would ask you to log
> in again. Nothing extra is required. Setting `ANTIGRAVITY_CONFIG_DIR` turns
> both off and keeps the token-file path.

---

## Configuration

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HERMES_ANTIGRAVITY_CONTEXT_LENGTH` | `239000` (Claude), `460000` (Gemini) | Override the declared context window (tokens). Also checks `ANTIGRAVITY_CONTEXT_LENGTH`. Hermes triggers auto-compression based on this value (e.g. at a 0.8 threshold, ~191k tokens for Claude routes and ~368k for Gemini routes). |
| `HERMES_ANTIGRAVITY_CONTEXT_LENGTHS` | (none) | Per-model overrides as a JSON object mapping a model name or family prefix to a token count, e.g. `{"gemini-4-argon": 200000}`. Also checks `ANTIGRAVITY_CONTEXT_LENGTHS`. The global `*_CONTEXT_LENGTH` override wins; malformed entries are ignored. |
| `HERMES_ANTIGRAVITY_SEGMENT_WEIGHT` | `90000` (Gemini), off (Claude) | Largest single message of a full send, in weight units (1 per ASCII character, 2 per non-ASCII character). Heavier full sends are split into consecutive turns of one conversation. Setting it applies to every model; `0` disables splitting (Gemini then declares 75,000). Also checks `ANTIGRAVITY_SEGMENT_WEIGHT`. |
| `ANTIGRAVITY_COMMAND` | `agy` | Path to the `agy` binary. Also checks `AGY_CLI_PATH` and `ANTIGRAVITY_CLI_PATH`. |
| `ANTIGRAVITY_ARGS` | (none) | Extra arguments to pass to the `agy` subprocess. |
| `ANTIGRAVITY_DISABLE_CUSTOM_AGENT` | `false` | `1`, `true`, `yes` or `on`: spawn `agy`'s default agent instead of the plugin's `hermes-inference-backend` agent. The default agent brings back `agy`'s persona prompt and built-in tools. |
| `ANTIGRAVITY_CONFIG_DIR` | (none) | Override the config directory, bypassing keyring and token-file detection. When set it wins and registered accounts are ignored (see [Multiple accounts](#multiple-accounts)). |
| `ANTIGRAVITY_ACCOUNT` | (none) | Serve this session from the named registered account instead of the pool's priority-0 row. An unregistered label is an error. |
| `ANTIGRAVITY_ACCOUNTS_DIR` | `~/.agy-accounts` | Parent directory of the per-account sign-in directories. |
| `ANTIGRAVITY_DEBUG_PROMPT_DIR` | (none) | Directory to dump outgoing prompts sent to `agy` for offline diagnosis. |
| `ANTIGRAVITY_WORKER_IDLE_SECONDS` | `900` | Terminate the persistent `agy` worker after this many seconds without a finished turn. The next turn starts a fresh worker with the full prompt. `0` or a negative value disables the bound. |
| `ANTIGRAVITY_WORKER_ABANDON_SECONDS` | one idle window | Terminate a worker that stays silent **and** burns no CPU for this long while its turn still holds the worker lock — the state an abandoned stream leaves behind, because its `finally` runs only when the reference cycle is collected. Silence alone is not enough: a live turn can be quiet for minutes while it reasons, and callers may set a read deadline longer than the grace, so the check also requires under `1` CPU-second of progress since the worker last spoke (Linux only, `/proc/<pid>/stat`; where CPU time cannot be read the worker is left alone). The default is one idle window floored at one read deadline plus a minute (`360`); an explicit value is honoured verbatim. `0` or a negative value disables the check and restores the old re-arm-forever behaviour. |
| `ANTIGRAVITY_STREAM_STALL_SECONDS` | `300` | Seconds without output from `agy` after which the turn counts as stuck. The `agy` process is terminated and the turn fails with `agy silent for Ns` in its message, so Hermes retries instead of waiting out the whole read budget (1800 s under the gateway's default timeout). `0` disables it. |
| `ANTIGRAVITY_PROXY` | (none) | Proxy URL (e.g. `http://127.0.0.1:8080` or `socks5h://127.0.0.1:1080`) agy's subprocess should use. Sets `HTTP(S)_PROXY` and `ALL_PROXY` (both casings) and adds loopback to `NO_PROXY`. Unset means agy inherits the parent process's proxy environment unchanged. |
| `ANTIGRAVITY_ENV_PASSTHROUGH` | (none) | Comma-separated variable names to preserve in the child environment even if they match secret heuristics. |
| `ANTIGRAVITY_ENV_STRICT` | `false` | When enabled (`1`, `true`), only passes variables from `ANTIGRAVITY_ENV_ALLOWLIST` plus a minimal runtime baseline. |
| `ANTIGRAVITY_ENV_ALLOWLIST` | (none) | Additional variables to pass through when `ANTIGRAVITY_ENV_STRICT` is active. |

---

## Installation

Install through the Hermes plugin manager:

```bash
hermes plugins install https://github.com/soyelmismo/hermes-antigravity-subscription
hermes plugins enable antigravity-subscription-directsdk
```

Or clone into the local plugins folder:

```bash
git clone https://github.com/soyelmismo/hermes-antigravity-subscription.git \
  ~/.hermes/plugins/antigravity-subscription-directsdk

hermes plugins enable antigravity-subscription-directsdk
```

> **Directory naming tip**: Hermes Agent discovers plugins by scanning directories in `~/.hermes/plugins/` alphabetically. If you keep backup copies (such as `antigravity-subscription-directsdk.backup`), place them outside `~/.hermes/plugins/` so a later-sorting directory does not override the active plugin.

---

## Usage

### Interactive model picker

Open the model picker inside Hermes:

```text
/model
```

Select **Antigravity Subscription DirectSDK**, then pick a model and effort level.

### Command line flag

```bash
hermes --provider antigravity-subscription-directsdk --model gemini-3.8-flash
```

> **Model ids.** `-m` (or the configured default model) must be a model the login can serve: one listed by `agy models`, or a built-in id. Anything else fails at once with `Unknown model "<id>" for Antigravity account "<label>"` and the list that works; no `agy` process is started. If a command like `hermes -z ... --provider antigravity-subscription-directsdk` inherits another provider's default model, pass `-m` explicitly. When `agy models` cannot be read, the error says the id is not in the built-in list instead. Ids are matched case-insensitively. If `agy` itself fails, the error shows a short reason with paths, URLs, addresses and token-like strings removed; the longer redacted stderr tail goes to the Hermes log.

### Configuration file

Add to `~/.hermes/config.yaml`:

```yaml
agent:
  provider: antigravity-subscription-directsdk
  model: gemini-3.8-flash
  reasoning_effort: high
```

### Subscription Quota & Usage Tracking

The provider profile implements `fetch_account_usage()`, exposing subscription quota limits to Hermes `/usage`, the TUI status bar, and the desktop app via `AccountUsageSnapshot`.

Note: Custom plugin tools and slash commands are not available for `kind: model-provider` plugins because Hermes core skips calling `register(ctx)` for model providers (`hermes_cli/plugins_discovery.py:286`, `hermes_cli/plugin_validate.py:253-258`). All quota visibility is provided through the native `fetch_account_usage()` interface.

Quota queries execute `agy -p "/usage" --output-format json` under an isolated HOME environment without consuming any model tokens or inference turns. Results are cached thread-safely for 60 seconds. Refreshes use single-flight execution so concurrent callers share a single subprocess. An unforced query failure serves the stale cache. Distinct quota groups reported by `agy` (such as Gemini 4 Argon on paid plans alongside pooled Gemini Models) retain distinct labels in `/usage`.

---

## Multiple accounts

Register several Antigravity accounts, each with its own sign-in, and choose which one serves requests. Accounts live in Hermes' native credential pool, so the commands are Hermes' own.

```bash
hermes auth add antigravity-subscription-directsdk --label work     # sign in (agy prints a Google URL)
hermes auth add antigravity-subscription-directsdk --label second
hermes auth list antigravity-subscription-directsdk                  # accounts, the first row serves
hermes auth status antigravity-subscription-directsdk                # sign-in state and quota per account
hermes auth priority antigravity-subscription-directsdk second 0     # switch: this account now serves
hermes auth remove antigravity-subscription-directsdk second         # unregister (the sign-in directory stays)
hermes auth refresh antigravity-subscription-directsdk second        # choose the serving account after removing any account
ANTIGRAVITY_ACCOUNT=second hermes chat ...                           # this session only; the stored choice is unchanged
```

**Which account serves.** In this order:

1. `ANTIGRAVITY_CONFIG_DIR` set: upstream behaviour, the explicit directory wins and accounts are ignored (one warning is logged).
2. `ANTIGRAVITY_ACCOUNT=<label>`: that registered account, or an error if it is not registered.
3. The credential pool's priority-0 row, if you chose it (`hermes auth priority ... <label> 0` moves an account there). The first account you add is active; later ones are not until you switch. See "Removing an account" below.
4. No account registered: upstream single-account behaviour, byte for byte.

**Removing an account.** Removing any account, the active one or not, needs a new explicit choice before anything is served. Hermes renumbers the pool on a removal, so a row nobody chose can become priority 0 and `hermes auth list` puts its `←` on it; and a removal you did not expect should not go unnoticed. Until you choose, requests and new clients fail with `No Antigravity account is selected`. Choose in either way:

- `hermes auth refresh antigravity-subscription-directsdk <label>` records `<label>` as the selected account. It must already be at priority 0 (move it first with `hermes auth priority ... <label> 0`); otherwise the command says so and changes nothing.
- `ANTIGRAVITY_ACCOUNT=<label>` for one session. It serves that account but does not clear the pending removal: without it, the next session fails again until `refresh`.

How it works: the plugin keeps one small file per Hermes home (profile), `<HERMES_HOME>/antigravity-selected.json`, next to the pool it describes: the selected label and the labels registered when it was last confirmed (JSON, labels only, mode `0600`, replaced atomically; read, changed and written under a lock, `antigravity-selected.lock`). If any of those labels is no longer in the pool, the selection is required, whichever row is priority 0. The accounts directory is shared by profiles; the marker is not, so one profile's choices never vouch for, or break, another's. A profile that has no accounts of its own and no marker of its own stays in upstream mode; a profile that reads the global rows needs one `refresh` of its own.

- Adding an account does not invalidate the selection and does not change who is served; the new label joins the list.
- `hermes auth priority ... <label> 0` is a choice when nothing was removed: it serves at once and the file follows it. It does not clear a pending removal: removal wins until `refresh` (so switch to B, remove B, and A is not served).
- Re-adding a removed label does not count as a choice.
- **Removing the last account** does not fall back to the host login either: the marker is still there, so requests fail with `All Antigravity accounts were removed`. Choose again with `hermes auth add ... --label <label>`, or return to single-account mode on purpose with `hermes auth refresh antigravity-subscription-directsdk` (no label; it only acts when no account is registered). Deleting `<HERMES_HOME>/antigravity-selected.json` by hand does the same. With no account ever registered (no marker), nothing changes: upstream single-account behaviour, byte for byte.
- A damaged, unreadable or symlinked marker is never a selection; it fails closed. A marker path that cannot be written (a directory in its place, for example) gives a clear `selection_state_error`.
- `hermes auth status` shows the real state (no `active` mark while a selection is required); `hermes auth list` only shows pool order.
- A Hermes profile that falls back to the global pool rows, or a pool edited by hand, changes the set of labels the same way a removal does and asks for a new choice.

If the first pool row is not an Antigravity account (a hand-added row), no account is active and requests fail until you move one to the top.

**Fail closed.** With at least one account registered, a request is served by the selected account's own sign-in or it fails with a clear error. It is never served by another registered account, by the host's default `agy` login (`~/.gemini`), by `/root`, or by a keyring session:

- the token is looked up only inside the account's own directory;
- `agy` always runs with `SSH_CONNECTION` set (file token storage, no keyring), without a D-Bus address, with auto-update off, in a throwaway HOME that links only that account's token. This holds for the client, `/usage`, the `agy models` probe, the version probe and sign-in;
- the model catalog, the quota snapshot and the client are bound to the account: one is never reused for another. A client binds its account when it is created; a later switch affects clients created afterwards. Whether a running Hermes process (a gateway, for example) creates a new client for its next session is Hermes' behaviour, not verified here: restart the process to be sure. One process serves one selection at a time.
- an unknown label, an unreadable credential pool, a Hermes whose pool reader (`hermes_cli.auth.read_credential_pool`) is missing, or a selected account without a token raises an error; nothing falls back. Only a process where `hermes_cli` cannot be imported at all (not running under Hermes) has no accounts.

**Where things live.**

| What | Where |
| :--- | :--- |
| Account list and order | Hermes credential pool (`auth.json` under the Hermes home): a label and a placeholder token (`<provider>:<label>`), never a credential. A profile with no rows of its own reads the global root's rows, as for any pooled provider. |
| Sign-in of one account | `~/.agy-accounts/<label>/` (mode `0700`), written by `agy` itself. Override the parent with `ANTIGRAVITY_ACCOUNTS_DIR`. The plugin sets the mode only of directories it creates, never of an existing accounts directory, and refuses a symlinked accounts directory or account directory. |
| Selected account | `<HERMES_HOME>/antigravity-selected.json` (one per profile): the selected label and the registered labels (JSON, labels only), mode `0600`. |

The plugin never reads token contents, never copies a token, stores no e-mail address and never deletes an account directory. The directory is derived from the validated label (`[A-Za-z0-9._-]`, 1 to 64 characters, not starting with `.` or `-`); a `home` value in a pool row is ignored.

**Sign-in.** `hermes auth add ... --label X` runs `agy -p "/usage" --output-format json` with the account directory as HOME and your terminal attached. It succeeds only if agy then leaves a token file in that directory; the exit code is not trusted, there is exactly one attempt, and a failure registers nothing. `agy` waits 60 seconds for the browser step and no way to extend that is confirmed: if it runs out, run the command again instead of looping. Where agy puts the token file after a real sign-in (the name `jetski-standalone-oauth-token` is the one observed in agy 1.5.19) is checked at the first real sign-in; if agy uses another name or place, the command fails and lists the file names it found.

**Not included.** No automatic rotation or failover (a 429 is reported; switch by hand), no `model@label` in `/model`, no stored e-mail addresses. Google's terms treat access through third-party software as a possible breach and its FAQ says automated rotation is not supported on consumer plans; manual selection is the lower-exposure design but does not remove the risk. Do not use a primary Google account.

**The desktop picker shows every account, with its own quota.** Core tells pool rows apart by a hash of their token, so rows that share one placeholder count as one account (the picker said "1 account" for three). Each account row now carries its own non-secret placeholder, `antigravity-subscription-directsdk:<label>`; new accounts get it when they are added, and rows written by the earlier release are migrated once:

- The migration changes only the `access_token` of rows whose source is `manual:antigravity-account`; ids, labels, priorities, order, extras, the selection marker and every other row stay exactly as stored. It runs under core's auth-store lock from the read to the end of any rollback, so a `hermes auth remove` or `hermes auth priority` that happens at the same moment waits and is applied on top of it, never undone by it. It is idempotent (nothing is rewritten when nothing is stale), and it fails closed: on any error the previous rows are left or put back and a `placeholder_migration_failed` error is raised, while requests keep being served. It runs on the first request, `hermes auth status`, `hermes auth add` or `/antigravity` after the update. A profile that only reads the global root's rows does not copy them into its own store; the home that owns them migrates them.
- Core asks the plugin for quota once per pool row, with that row's token, and the token names the account: the plugin answers for that account only (never another one, and nothing for an unknown or signed-out label). That costs one read-only `agy` usage query per account, throttled by core and cached for 60 s per account. `/usage` for the default account is labelled as before.
- **"Limited" means the whole login is out.** agy's `/usage` lists independent quota groups (Gemini; Claude and GPT), each with its own 5h and weekly windows. The plugin marks a group's windows `model`-scoped, so core shows the account as limited ("Limited until <date>") only when every group is exhausted, and then until the group that reopens first (the login is usable again when the first group is). An account with one exhausted group keeps its tightest window in the picker ("Gemini (Weekly): 0% left"); no window is ever dropped, and `/usage` and `hermes auth status` list every window of every group as before. The desktop's account tooltip shows only the tightest window per account (`provider-status-chip.tsx`, `entry.windows[0]`); that is the desktop's design, not the plugin's.

**One model row per account: click to switch.** With two or more registered accounts the model picker lists, after the usual rows, one block per signed-in account, each from that account's own `agy models`, as `<agy model id>@<label>` (the desktop shows `Gemini 3.8 Flash@Felicioht2`):

```text
gemini-3.8-flash            the default account (pool priority 0 plus the selection marker), as before
gemini-3.8-flash@work       account "work"
gemini-3.8-flash@second     account "second"
```

- **The account of a request comes from its model id**, resolved per request, not once when the client is created. `<model>@<label>` is served by that account (it must be a registered account of this plugin, signed in, with the model in its own list); a model name without `@` uses the default account, as before. `-high`, `-low` and the other effort suffixes go in front of the `@`.
- **Nothing is stored.** A picker click or `/model m@label` changes that session only; it never moves priority, never writes the selection marker and never clears a pending removal. A bare id keeps failing with "selection required" until you run `hermes auth refresh` or `/antigravity use`, while `m@label` is served for that request. A resumed chat keeps the account in its model id.
- **At most one explicit selector decides; two that disagree are an error.** `m@label` with `ANTIGRAVITY_CONFIG_DIR` set (accounts are ignored) or with `ANTIGRAVITY_ACCOUNT` naming another label fails with a message that names both; it is never served by the other account. In those modes only the matching rows are listed (none with the config dir, only that account's with the override). Unknown, unregistered, signed-out or non-plugin labels fail too, also with zero accounts: never the host login. Labels are case-sensitive.
- **Which accounts get rows.** Signed-in accounts whose `agy models` answered (failures and signed-out accounts get none, never the built-in list under an account's name). One account registered: only the usual rows, though `m@label` typed still works. An agy model id that contains `@` is dropped with a warning. Accounts are probed in parallel, each under its own lock and 15-minute cache.
- **Labels the desktop would fold.** The desktop treats `X-fast` as the fast variant of `X` and hides `X-<8 digits>` when `X` exists, so `m@a-fast` would become a toggle of `m@a` and a click would cross accounts. `hermes auth add` refuses labels ending in `-fast` or `-` and 8 digits; an existing account with such a label keeps working and is served when named, but gets no rows. Other endings (`-flash`, `-thinking`, `-preview`, `-latest`) only show as a word and are fine.
- **Switching account in an open chat sends that chat's history to the other Google account** (on its next message the client rebuilds its isolated HOME and worker for the new account and resends the conversation; nothing of the old account's state is reused). A chat on a bare model name follows the default account the same way after `/antigravity use`. If another request of the same client is still running, the request for the other account fails closed ("busy") instead of waiting or mixing.
- **`default` replaces "active"** in `hermes auth status`, `/antigravity list` and the add messages: it is the account that model names without `@` use. `hermes auth list` still marks priority 0 with core's own arrow. `/antigravity list` cannot show the session's account (the command is not given the session); the model name shows it.
- **Aux tasks and `/usage` use the default account.** Auxiliary tasks in `auto` mode follow the session's main model, so the same account as the chat; a task configured with this provider and no model, and opt-in fast titling, use the bare `default_aux_model`, so the default account. `/usage` inside a chat shows the default account (core passes the hook no session); `/antigravity list` and the picker chip show every account.
- **Rollback:** check out the previous plugin version and restart the gateway. Sessions or config that hold `m@label` then fail with the unknown-model error; re-pick bare models and remove `m@label` from `config.yaml` first.

**Switching inside Hermes: `/antigravity`.** A small companion plugin adds a slash command; the provider plugin does the work.

```text
/antigravity list            accounts, which one new sessions use, signed in, quota
/antigravity use <label>     switch to that account
```

`use` moves the account to priority 0 with core's own call (what `hermes auth priority <provider> <label> 0` does) and confirms the choice (what `hermes auth refresh <provider> <label>` does), so naming a label also clears a pending removal. An unknown, non-account or signed-out label changes nothing and says why. If `ANTIGRAVITY_ACCOUNT` or `ANTIGRAVITY_CONFIG_DIR` is set in the environment that runs the command, the reply says that it wins over the switch instead of claiming the new account is served. It takes the same lock as every other write to the selection.

**Open chats.** The account is resolved per request (see "One model row per account"): after `/antigravity use b`, a chat on a model name without `@` uses `b` from its next message (its history is then sent to that Google account), and a chat on `<model>@<label>` keeps `<label>`. The command says so.

Install the companion next to the provider plugin (it needs `1.0.35+multi.2` or later; `multi.3` adds the per-account model rows, `multi.4` the quota-group rule for "Limited", `multi.5` the quota-error isolation above):

```bash
cp -r companion ~/.hermes/plugins/antigravity-accounts     # from a clone of this repository
hermes plugins enable antigravity-accounts
hermes plugins validate ~/.hermes/plugins/antigravity-accounts
```

Without the provider plugin loaded, or with an older one, `/antigravity` answers that it needs it instead of failing. The provider plugin works without the companion; the CLI commands above are unchanged.

### Quota errors

A confirmed account quota ("Individual quota reached", "quota exceeded") or "AI credits balance is too low" on one account ends the turn after one request with a single line that names the account:

`Antigravity account <label> is out of quota for <model>; resets in <time, if agy says>. Pick another account's row in the model picker, or /model <model>@<other-label>.`

For a bare model name the last sentence says `Pick another account in the model picker, or /antigravity use <other-label> (it switches the default for model names without @).` `/antigravity use` never changes a fixed `<model>@<label>` request. Credits get their own line: `AI credits too low on account <label> for <model>. Add credits there, or ...`.

Nothing switches silently and nothing is retried: the plugin raises `AntigravityQuotaError` and its classify hook answers `reason=unknown`, `retryable=False`, `should_rotate_credential=False`, `should_fallback=False`, which Hermes' credential pool does not act on. Without this, core benched and rotated its own selected pool row (not the `@label` account that answered) and retried, so one exhausted account took every account offline for about an hour. The same rule holds for a bare model id (the message names the default account), for a quota result that arrives while the stall watchdog ends agy, and after text was already streamed: then the delivered text stays, the account line follows it and the turn fails (non-zero exit). For 60 seconds the same account and model is refused without starting agy (`not re-sent; checked N s ago`), so core's continuation request cannot spend another request; a pinned `model@label` and a bare model for the same account share that window, and it lives in memory only. An overload or an ambiguous 429 (`RESOURCE_EXHAUSTED` or `code 429` with no quota phrase), and a network or server error, keep Hermes' normal bounded retry and mark no pool row. After a transient error core may still use a fallback model you configured; never for quota or credits. The error and the logs carry the label only, never a token or an email. `tests/test_quota_pool_isolation.py`, `tests/test_quota_round3.py` and `tests/test_quota_loops.py` run the real core classifier, pool recovery and whole `AIAgent` turns.

**Fork notes.** This fork keeps the plugin id, so a catalog entry with the same id can replace it on `hermes plugins update`: keep auto-update off for `antigravity-subscription-directsdk` and check `hermes plugins show antigravity-subscription-directsdk` after any update. Known-good versions and the procedure when `agy` updates are in [`docs/compat.md`](docs/compat.md); `scripts/smoke.sh <label>` checks one account.

---

## Tests

Run the test suite:

```bash
PYTHONPATH=/usr/local/lib/hermes-agent:. pytest
```

The suite is hermetic. `conftest.py` isolates two host facts that would
otherwise decide which copy of the plugin answers `get_provider_profile()`:

- `$HERMES_HOME/plugins/` may hold another copy of this plugin, for example on a
  development box where the plugin is installed. Hermes discovers it on the
  first lookup and re-registers it under the same name, so field differences
  between the two copies fail assertions that pass on a clean checkout.
- The repository root is itself a Python package, because the plugin entry
  point is `__init__.py`. pytest imports it while collecting and the test
  modules import it again under their own names. Each import runs
  `register_provider()` and the registry is last-writer-wins, so which copy
  answers depends on collection order.

`HERMES_HOME` is pointed at an empty throwaway directory for the first case,
and the source tree's profile is re-registered before every test for the
second.

---

## License

MIT
