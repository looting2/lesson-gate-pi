#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
USER_NAME="${SUDO_USER:-$USER}"
sudo apt update && sudo apt install -y python3-venv chromium curl espeak-ng grim swayidle wlopm fonts-noto-color-emoji
cd "$DIR"
[ -f .env ] || cp .env.example .env
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
sed -e "s|@USER@|$USER_NAME|g" -e "s|@DIR@|$DIR|g" scripts/lesson-gate.service \
  | sudo tee /etc/systemd/system/lesson-gate.service >/dev/null
sudo systemctl daemon-reload && sudo systemctl enable --now lesson-gate
"$DIR/scripts/install_kiosk.sh"
sudo "$DIR/scripts/allow_virtual_keyboard.sh"   # lets Lesson Gate press Start Playing in Steam Link
sudo "$DIR/scripts/install_updater.sh"           # the dashboard's Update and Restart the Pi buttons
"$DIR/scripts/install_piper.sh" || echo "The natural voice could not be installed now; the robot voice will be used. Try ./scripts/install_piper.sh later."
echo "Installed. Edit .env, run: sudo systemctl restart lesson-gate, then reboot."
