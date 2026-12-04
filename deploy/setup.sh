#!/usr/bin/env bash
# One-time setup on the Oracle Ubuntu VM. Run from the project folder:
#   cd ~/octranspo-tracker && bash deploy/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== Installing Python tools =="
sudo apt-get update -y
sudo apt-get install -y python3-venv python3-pip sqlite3

echo "== Setting the clock to Ottawa time (makes logs easier to read) =="
sudo timedatectl set-timezone America/Toronto

echo "== Creating virtual environment =="
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

if [ ! -f .env ]; then
  echo "!! No .env file found. Copy yours over before starting the service." >&2
  exit 1
fi

echo "== Installing systemd services =="
sudo cp deploy/octranspo-collector.service deploy/octranspo-healthcheck.service deploy/octranspo-healthcheck.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now octranspo-collector.service
sudo systemctl enable --now octranspo-healthcheck.timer

echo
echo "Done. Check it with:"
echo "  systemctl status octranspo-collector"
echo "  journalctl -u octranspo-collector -f     (live log, Ctrl+C to exit)"
