#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_BIN="${APP_DIR}/.venv-rpi/bin"
PID_FILE="${APP_DIR}/data/dashboard.pid"
LOG_FILE="${APP_DIR}/logs/dashboard.log"

mkdir -p "${APP_DIR}/data" "${APP_DIR}/logs"
export PATH="${VENV_BIN}:${PATH}"

if [ -f "${PID_FILE}" ]; then
  OLD_PID=$(cat "${PID_FILE}" 2>/dev/null || true)
  if [ -n "${OLD_PID}" ] && kill -0 "${OLD_PID}" 2>/dev/null; then
    echo "Dashboard już działa (PID=${OLD_PID})."
    exit 0
  fi
fi

cd "${APP_DIR}"
nohup nice -n 5 "${VENV_BIN}/python" "${APP_DIR}/run_bot.py" dashboard --host 0.0.0.0 --port 8090 >> "${LOG_FILE}" 2>&1 &
NEW_PID=$!
echo "${NEW_PID}" > "${PID_FILE}"
echo "Uruchomiono dashboard RedditBot (PID=${NEW_PID}) na porcie 8090."
