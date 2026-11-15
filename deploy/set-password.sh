#!/usr/bin/env bash
# Set the dashboard's basic-auth login (JUDGE_USER / JUDGE_PASSWORD) in the server's .env.
#
#   ssh -t $JUDGE_SSH bash thejudge/deploy/set-password.sh
#     asks for a username and a password (hidden). Leave the password empty to get a random
#     one, shown once in your terminal.
#
#   ssh $JUDGE_SSH bash thejudge/deploy/set-password.sh   (no terminal)
#     only when no password is set yet: stores user "judge" with a random password and prints
#     nothing secret. Read it later with:  ssh $JUDGE_SSH grep JUDGE_USER thejudge/.env
#
# Restarts thejudge-web if it is running, so the new login applies at once.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
touch .env

current_user=$(sed -n 's/^JUDGE_USER=//p' .env | tail -1)
has_password=$(grep -c '^JUDGE_PASSWORD=.' .env || true)
generated=0

if [ -t 0 ]; then
  read -rp "Username [${current_user:-judge}]: " u
  u=${u:-${current_user:-judge}}
  read -rsp "Password (input hidden, empty = generate one): " p
  echo
  if [ -z "$p" ]; then p=$(head -c 18 /dev/urandom | base64 | tr -d '/+='); generated=1; fi
else
  if [ "$has_password" != "0" ]; then
    echo "A dashboard password is already set; nothing changed. Run with ssh -t to change it."
    exit 0
  fi
  u=${current_user:-judge}
  p=$(head -c 18 /dev/urandom | base64 | tr -d '/+=')
fi

if [[ "$u" == *:* ]]; then echo "The username cannot contain ':'."; exit 1; fi

U="$u" P="$p" awk '
  /^JUDGE_USER=/     { print "JUDGE_USER=" ENVIRON["U"]; du = 1; next }
  /^JUDGE_PASSWORD=/ { print "JUDGE_PASSWORD=" ENVIRON["P"]; dp = 1; next }
  { print }
  END { if (!du) print "JUDGE_USER=" ENVIRON["U"]; if (!dp) print "JUDGE_PASSWORD=" ENVIRON["P"] }
' .env > .env.tmp
mv .env.tmp .env
chmod 600 .env
echo "Saved dashboard login for user '$u' to $(pwd)/.env (mode 600)."
if [ -t 0 ] && [ "$generated" = 1 ]; then
  echo "Generated password (shown once, store it in your password manager): $p"
fi

if systemctl is-active -q thejudge-web; then
  sudo systemctl restart thejudge-web && echo "Restarted thejudge-web."
fi
