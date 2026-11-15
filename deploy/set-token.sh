#!/usr/bin/env bash
# Save the Claude subscription token (from `claude setup-token` on the PC) into the
# server's .env without echoing it, then check that headless Claude can use it.
# Run from any shell on the PC (cmd, PowerShell or Git Bash):
#   ssh -t $JUDGE_SSH bash thejudge/deploy/set-token.sh
set -euo pipefail
cd "$(dirname "$0")/.."

read -rsp "Paste the token from 'claude setup-token' (input hidden): " t
echo
if [ -z "$t" ]; then
  echo "Empty input, nothing changed."
  exit 1
fi

umask 077
touch .env
TOKEN="$t" awk '
  /^CLAUDE_CODE_OAUTH_TOKEN=/ { print "CLAUDE_CODE_OAUTH_TOKEN=" ENVIRON["TOKEN"]; done = 1; next }
  { print }
  END { if (!done) print "CLAUDE_CODE_OAUTH_TOKEN=" ENVIRON["TOKEN"] }
' .env > .env.tmp
mv .env.tmp .env
chmod 600 .env
echo "Saved to $(pwd)/.env (${#t} characters, mode 600)."

echo "Checking that headless Claude accepts it..."
cd /tmp
if out=$(CLAUDE_CODE_OAUTH_TOKEN="$t" timeout 120 ~/.local/bin/claude -p --tools "" \
    --no-session-persistence --model sonnet "Reply with exactly: TOKEN_OK" 2>&1) \
    && grep -q TOKEN_OK <<<"$out"; then
  echo "OK: Claude answered."
else
  echo "Claude did not answer as expected:"
  echo "$out" | head -5
  exit 1
fi
