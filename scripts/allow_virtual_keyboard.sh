#!/usr/bin/env bash
# One-time setup so Lesson Gate can press Start Playing in Steam Link with a real Enter key.
# It makes a short-lived virtual keyboard through /dev/uinput, which only root may use by default.
# This lets the "input" group (the desktop user is normally in it) use /dev/uinput, now and after reboots.
# Run on the Pi:  sudo ./scripts/allow_virtual_keyboard.sh
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run it with sudo: sudo $0"; exit 1; }

echo uinput > /etc/modules-load.d/lesson-gate-uinput.conf
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
  > /etc/udev/rules.d/60-lesson-gate-uinput.rules
modprobe uinput
udevadm control --reload-rules
chgrp input /dev/uinput
chmod 0660 /dev/uinput

user="${SUDO_USER:-}"
if [ -n "$user" ] && ! id -nG "$user" | grep -qw input; then
  usermod -aG input "$user"
  echo "Added $user to the input group. Restart the Pi (sudo reboot) to finish."
fi
ls -l /dev/uinput
echo "Done: Lesson Gate can now press Start Playing."
