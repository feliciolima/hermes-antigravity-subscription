#!/usr/bin/env bash
# Read-only smoke test of one Antigravity account. No secrets are printed.
#
#   scripts/smoke.sh <label> [--no-prompt]
#   ANTIGRAVITY_ACCOUNT=<label> scripts/smoke.sh [--no-prompt]
#
# Steps, stopping at the first failure (non-zero exit):
#   1. agy --version
#   2. the account has a token file of its own (only its presence and size are checked)
#   3. agy models lists at least one model id
#   4. agy -p "/usage" --output-format json prints parseable JSON
#   5. one minimal Hermes prompt on the account (skipped with --no-prompt)
#
# agy runs in a throwaway HOME that links only this account's token, with
# SSH_CONNECTION set (file token storage, no keyring) and auto-update off: the
# same environment the plugin gives agy. Run it per account, and on one low-value
# canary account first after any agy update. Do not loop it after a failure:
# repeated failed sign-ins can flag a Google account.
set -u

PROVIDER="antigravity-subscription-directsdk"
AGY="${ANTIGRAVITY_COMMAND:-${AGY_CLI_PATH:-${ANTIGRAVITY_CLI_PATH:-agy}}}"
PROMPT=1
LABEL="${ANTIGRAVITY_ACCOUNT:-}"
for arg in "$@"; do
  case "$arg" in
    --no-prompt) PROMPT=0 ;;
    -*) echo "unknown option: $arg" >&2; exit 2 ;;
    *) LABEL="$arg" ;;
  esac
done
[ -n "$LABEL" ] || { echo "usage: smoke.sh <label> [--no-prompt]" >&2; exit 2; }
case "$LABEL" in
  *[!A-Za-z0-9._-]*|.*|-*|"") echo "invalid account label" >&2; exit 2 ;;
esac
[ "${#LABEL}" -le 64 ] || { echo "invalid account label" >&2; exit 2; }

ROOT="${ANTIGRAVITY_ACCOUNTS_DIR:-$HOME/.agy-accounts}"
CONFIG_DIR="$ROOT/$LABEL/.gemini/antigravity-cli"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

fail() { echo "FAIL  $1" >&2; exit 1; }
ok() { echo "ok    $1"; }

# 1. agy --version (no account state needed)
ver="$("$AGY" --version </dev/null 2>/dev/null | head -n 1)" || true
[ -n "$ver" ] || fail "agy --version printed nothing ($AGY)"
ok "agy --version: $ver"

# 2. token file of the account itself
token=""
for name in jetski-standalone-oauth-token antigravity-oauth-token; do
  if [ -f "$CONFIG_DIR/$name" ] && [ "$(wc -c < "$CONFIG_DIR/$name")" -gt 10 ]; then token="$CONFIG_DIR/$name"; break; fi
done
[ -n "$token" ] || fail "account \"$LABEL\" has no token file (run: hermes auth add $PROVIDER --label $LABEL)"
ok "account \"$LABEL\": token file present"

# The plugin's environment for agy: isolated HOME with only this account's token.
mkdir -p "$TMP/home/.gemini/antigravity-cli"
ln -s "$token" "$TMP/home/.gemini/antigravity-cli/$(basename "$token")"
agy_run() {
  env -u DBUS_SESSION_BUS_ADDRESS HOME="$TMP/home" SSH_CONNECTION="127.0.0.1 0 127.0.0.1 22" \
    AGY_CLI_DISABLE_AUTO_UPDATE=true "$AGY" "$@" </dev/null  # never the terminal's stdin
}

# 3. models
models="$(cd "$TMP" && agy_run models 2>/dev/null | awk 'NF && $1 ~ /^[A-Za-z0-9_.-]+$/ && tolower($1) !~ /^(error|usage|warning|available|fetching)/ {n++} END {print n+0}')"
[ "${models:-0}" -ge 1 ] || fail "agy models returned no model ids for \"$LABEL\""
ok "agy models: $models id(s)"

# 4. usage
(cd "$TMP" && agy_run -p "/usage" --output-format json 2>/dev/null) | python3 -c 'import json,sys; json.load(sys.stdin)' 2>/dev/null \
  || fail "agy /usage did not return parseable JSON for \"$LABEL\""
ok "agy /usage: parseable JSON"

# 5. one minimal Hermes prompt on this account
if [ "$PROMPT" -eq 1 ]; then
  out="$(ANTIGRAVITY_ACCOUNT="$LABEL" hermes chat --oneshot -Q --max-turns 1 --provider "$PROVIDER" \
    -m gemini-3.8-flash -q "Reply with the single word OK." 2>/dev/null)" || fail "hermes chat failed for \"$LABEL\""
  [ -n "$out" ] || fail "hermes chat returned no text for \"$LABEL\""
  ok "hermes chat: got a reply (${#out} chars)"
else
  echo "skip  hermes chat (--no-prompt)"
fi
echo "SMOKE PASS: $LABEL ($ver)"
