#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"; USER_NAME="${SUDO_USER:-$USER}"
sudo apt update && sudo apt install -y python3-venv chromium freerdp3-x11
cd "$DIR"; [ -f .env ] || cp .env.example .env
python3 -m venv .venv; .venv/bin/pip install -r requirements.txt
sudo tee /etc/systemd/system/lesson-gate.service >/dev/null <<EOF
[Unit]
Description=Lesson Gate
After=network-online.target
[Service]
User=$USER_NAME
WorkingDirectory=$DIR
EnvironmentFile=$DIR/.env
ExecStart=$DIR/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000
Restart=always
[Install]
WantedBy=multi-user.target
EOF
mkdir -p "$HOME/.config/autostart"
printf '[Desktop Entry]
Type=Application
Name=Lesson Gate
Exec=chromium --kiosk --no-first-run http://127.0.0.1:8000
' > "$HOME/.config/autostart/lesson-gate.desktop"
sudo systemctl daemon-reload && sudo systemctl enable --now lesson-gate
echo 'Installed. Edit .env, restart the service, and reboot.'
