#!/usr/bin/env bash
# Registers the kiosk launcher with labwc autostart and installs the Chromium
# policy that turns off password-saving prompts. Safe to run repeatedly.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
chmod +x "$DIR/scripts/kiosk.sh"

AUTOSTART="$HOME/.config/labwc/autostart"
mkdir -p "$(dirname "$AUTOSTART")"
if [ ! -f "$AUTOSTART" ] && [ -f /etc/xdg/labwc/autostart ]; then
  cp /etc/xdg/labwc/autostart "$AUTOSTART"   # keep the panel/desktop entries
fi
touch "$AUTOSTART"
sed -i '/# lesson-gate begin/,/# lesson-gate end/d' "$AUTOSTART"
cat >> "$AUTOSTART" <<EOT
# lesson-gate begin
"$DIR/scripts/kiosk.sh" >/dev/null 2>&1 &
# lesson-gate end
EOT
rm -f "$HOME/.config/autostart/lesson-gate.desktop"   # old install method

sudo mkdir -p /etc/chromium/policies/managed
sudo tee /etc/chromium/policies/managed/lesson-gate.json >/dev/null <<'EOT'
{
  "PasswordManagerEnabled": false,
  "TranslateEnabled": false,
  "DefaultBrowserSettingEnabled": false
}
EOT
# URL allow-list policy, rewritten by Lesson Gate as rewards open and close.
# Owned by this user so the app can update it without root (see README: Browser lock).
URL_POLICY=/etc/chromium/policies/managed/lesson-gate-urls.json
[ -f "$URL_POLICY" ] || echo '{}' | sudo tee "$URL_POLICY" >/dev/null
sudo chown "$USER" "$URL_POLICY"
sudo chmod 644 "$URL_POLICY"
# "Start Lesson Gate" shortcut on the desktop and in the menu, to leave maintenance mode.
chmod +x "$DIR/scripts/resume_kiosk.sh"
SHORTCUT="[Desktop Entry]
Type=Application
Name=Start Lesson Gate
Comment=Leave maintenance mode and return to the Lesson Gate kiosk
Exec=$DIR/scripts/resume_kiosk.sh
Icon=applications-education
Terminal=false
Categories=Education;"
mkdir -p "$HOME/Desktop" "$HOME/.local/share/applications"
printf '%s\n' "$SHORTCUT" > "$HOME/Desktop/lesson-gate.desktop"
printf '%s\n' "$SHORTCUT" > "$HOME/.local/share/applications/lesson-gate.desktop"
chmod +x "$HOME/Desktop/lesson-gate.desktop" "$HOME/.local/share/applications/lesson-gate.desktop"
echo "Kiosk autostart installed in $AUTOSTART"
