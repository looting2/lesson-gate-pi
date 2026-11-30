#!/usr/bin/env bash
# One-time setup for the dashboard's Update and Restart the Pi buttons. Run on the Pi:
#   sudo ./scripts/install_updater.sh
# Installs a systemd job that runs scripts/run_update.py (as your user) when the dashboard asks, and lets your
# user restart Lesson Gate and the Pi without a password: only those two commands, nothing else.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run it with sudo: sudo $0"; exit 1; }
DIR="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-}"
[ -n "$USER_NAME" ] && [ "$USER_NAME" != root ] || { echo "Run it with sudo from your own account, not as root."; exit 1; }
SYSTEMCTL="$(command -v systemctl)"

for unit in lesson-gate-update.path lesson-gate-update.service; do
  sed -e "s|@USER@|$USER_NAME|g" -e "s|@DIR@|$DIR|g" "$DIR/scripts/$unit" > "/etc/systemd/system/$unit"
done

RULE="$(mktemp)"
echo "$USER_NAME ALL=(root) NOPASSWD: $SYSTEMCTL restart lesson-gate, $SYSTEMCTL reboot" > "$RULE"
visudo -cf "$RULE" >/dev/null   # never install a rule sudo can't read
install -m 0440 -o root -g root "$RULE" /etc/sudoers.d/lesson-gate-update
rm -f "$RULE"

install -d -o "$USER_NAME" "$DIR/data"
systemctl daemon-reload
systemctl enable --now lesson-gate-update.path
echo "The Update button is ready: Parent > Settings > Updates."
