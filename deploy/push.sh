#!/usr/bin/env bash
# Push The Judge code from your PC to a Linux server over SSH and sync the env.
# Run from the repo root in Git Bash:  ./deploy/push.sh
#
# Never touches the server's data/, .env, config/config.toml or cookies (all server-owned).
# Set JUDGE_SSH to your SSH target (an alias or user@host).
set -euo pipefail

HOST="${JUDGE_SSH:?set JUDGE_SSH to your SSH target, e.g. JUDGE_SSH=me@myserver}"
DEST="thejudge"
cd "$(dirname "$0")/.."

echo "==> packing code"
tar --exclude=.venv --exclude=data --exclude=.git --exclude=.env --exclude='*.env' \
    --exclude=cookies.txt --exclude=config/config.toml --exclude=__pycache__ \
    --exclude=.pytest_cache -czf - . \
  | ssh "$HOST" "mkdir -p ~/$DEST && tar -xzf - -C ~/$DEST"

echo "==> uv sync (with perception extra)"
ssh "$HOST" "cd ~/$DEST && ~/.local/bin/uv sync --extra perception --group dev -q && \
  test -f .env || (umask 077 && cp .env.example .env && echo 'created empty .env (mode 600)')"

echo "==> services"
# Install or refresh each unit only when it changed; restart it if it is running
# (an in-flight worker job is re-queued on start). sudo here touches only these units.
ssh "$HOST" "set -e; cd ~/$DEST
  for unit in thejudge-worker.service thejudge-web.service thejudge-recommend.service thejudge-recommend.timer; do
    # fill in this server's user and home folder
    sed -e \"s#__USER__#\$(whoami)#g\" -e \"s#__HOME__#\$HOME#g\" deploy/\$unit > /tmp/\$unit
    if ! cmp -s /tmp/\$unit /etc/systemd/system/\$unit; then
      sudo install -m 644 /tmp/\$unit /etc/systemd/system/\$unit && sudo systemctl daemon-reload
      echo \"installed/updated \$unit\"
    fi
    rm -f /tmp/\$unit
    # the recommend service is a oneshot started by its timer: never restart it here
    [ \$unit = thejudge-recommend.service ] && continue
    if systemctl is-active -q \$unit; then sudo systemctl restart \$unit && echo \"restarted \$unit\";
    else echo \"\$unit not running (enable: sudo systemctl enable --now \$unit)\"; fi
  done"

echo "==> done: $HOST:~/$DEST"
