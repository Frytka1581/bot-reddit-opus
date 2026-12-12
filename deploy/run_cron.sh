#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_BIN="${APP_DIR}/.venv-rpi/bin"
export PATH="${VENV_BIN}:${PATH}"

mkdir -p "${APP_DIR}/logs"

if [ "${1:-}" = "--jitter" ]; then
  # Losowe opóźnienie 0-12 min dla naturalnego czasu publikacji
  sleep "$((RANDOM % 720))"
fi

exec flock -n /tmp/bot-reddit.lock -c \
  "cd '${APP_DIR}' && '${VENV_BIN}/python' '${APP_DIR}/run_bot.py' run >> '${APP_DIR}/logs/cron.log' 2>&1"
