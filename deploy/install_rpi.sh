#!/usr/bin/env bash
set -euo pipefail

# Instalator bota pod Raspberry Pi OS (3B+ / 4 / 5, Bookworm/Bullseye)
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${APP_DIR}/.venv-rpi"
SERVICE_USER="${SUDO_USER:-$USER}"

echo "=== [1/5] Aktualizacja pakietów systemowych (FFmpeg, czcionki, Python venv) ==="
sudo apt-get update -y
sudo apt-get install -y ffmpeg fonts-dejavu-core fonts-liberation fonts-noto-core python3-venv python3-pip

echo "=== [2/5] Sprawdzenie przestrzeni Swap (zalecane >= 1024 MB dla RPi 3B+ 1GB RAM) ==="
SWAP_MB=$(free -m | awk '/^Swap:/ {print $2}')
if [ "${SWAP_MB:-0}" -lt 900 ]; then
  if [ -f /etc/dphys-swapfile ]; then
    echo "Zwiększam dphys-swapfile do 1024 MB..."
    sudo sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=1024/' /etc/dphys-swapfile
    sudo systemctl restart dphys-swapfile || true
  else
    echo "UWAGA: Masz mało swap (${SWAP_MB} MB). Rozważ utworzenie /swapfile 1G."
  fi
fi

echo "=== [3/5] Tworzenie lekkiego środowiska Pythona (.venv-rpi) ==="
python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --upgrade pip wheel
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/requirements-rpi.txt"

mkdir -p "${APP_DIR}/assets/backgrounds" "${APP_DIR}/assets/music" "${APP_DIR}/data" "${APP_DIR}/logs" "${APP_DIR}/output" "${APP_DIR}/uploaded"
if [ -f "${APP_DIR}/klucze.env" ]; then
  echo "Wykryto istniejący plik klucze.env — zachowuję bez nadpisywania."
elif [ ! -f "${APP_DIR}/.env" ] && [ -f "${APP_DIR}/.env.example" ]; then
  cp "${APP_DIR}/.env.example" "${APP_DIR}/klucze.env"
  echo "Utworzono klucze.env z szablonu .env.example — UZUPEŁNIJ KLUCZE przed uruchomieniem!"
fi

echo "=== [4/5] Instalacja systemd service & timer ==="
TMP_SERVICE=$(mktemp)
sed -e "s|__APP_DIR__|${APP_DIR}|g" -e "s|__USER__|${SERVICE_USER}|g" "${APP_DIR}/deploy/redditbot.service" > "${TMP_SERVICE}"
sudo cp "${TMP_SERVICE}" /etc/systemd/system/redditbot.service
rm -f "${TMP_SERVICE}"

sudo cp "${APP_DIR}/deploy/redditbot.timer" /etc/systemd/system/redditbot.timer
sudo systemctl daemon-reload
sudo systemctl enable --now redditbot.timer

echo "=== [5/5] Test diagnostyczny (doctor) ==="
"${VENV_DIR}/bin/python" "${APP_DIR}/run_bot.py" doctor || true

echo ""
echo "Gotowe! Timer status:"
systemctl list-timers redditbot.timer --no-pager || true
echo "Aby ręcznie uruchomić testowy cykl: ${VENV_DIR}/bin/python ${APP_DIR}/run_bot.py generate"
