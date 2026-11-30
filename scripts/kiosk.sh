#!/usr/bin/env bash
# Lesson Gate kiosk launcher: the single place Chromium is started.
#  - one instance only (flock)
#  - waits for the web app
#  - one permanent profile (Google sign-in survives reboots; never deleted here)
#  - relaunches Chromium if it exits or crashes
set -u

URL="${LESSON_GATE_URL:-http://127.0.0.1:8000/}"
PROFILE_DIR="${LESSON_GATE_PROFILE:-$HOME/.config/lesson-gate-chromium}"
LOCK="${XDG_RUNTIME_DIR:-/tmp}/lesson-gate-kiosk.lock"

exec 9>"$LOCK"
flock -n 9 || exit 0   # another launcher is already running

BROWSER="$(command -v chromium || command -v chromium-browser || true)"
[ -n "$BROWSER" ] || { echo "Chromium is not installed" >&2; exit 1; }

until curl -fsS -o /dev/null "$URL"; do sleep 2; done

# Screen-time guard: counts reward time and ends rewards when time runs out.
GUARD="$(cd "$(dirname "$0")" && pwd)/reward_guard.py"
( while true; do python3 "$GUARD"; sleep 5; done ) &

# Screen sleep: swayidle tells scripts/screen_idle.sh when the keyboard and mouse have been quiet for a minute
# (and wakes the screen on input); the guard turns the screen off when Lesson Gate says it may.
IDLE="$(cd "$(dirname "$0")" && pwd)/screen_idle.sh"
if command -v swayidle >/dev/null; then
  ( while true; do swayidle -w timeout 60 "$IDLE idle" resume "$IDLE active"; sleep 5; done ) &
fi

mkdir -p "$PROFILE_DIR/Default"

while true; do
  # Maintenance mode (a parent is using the desktop) or a game is streaming in Steam Link:
  # keep the kiosk browser closed and check again shortly. It returns when that ends.
  if curl -fs "${URL%/}/kiosk/mode" | grep -q -e '"maintenance"' -e '"game"'; then
    sleep 2
    continue
  fi

  # Only when no Chromium is using this profile: drop stale lock links left by a
  # power cut, and clear the crash flag so no "restore pages" bubble appears.
  # Cookies and the rest of the profile are not touched.
  if ! pgrep -f -- "--user-data-dir=$PROFILE_DIR" >/dev/null; then
    rm -f "$PROFILE_DIR/SingletonLock" "$PROFILE_DIR/SingletonCookie" "$PROFILE_DIR/SingletonSocket"
    PREFS="$PROFILE_DIR/Default/Preferences"
    [ -f "$PREFS" ] && sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"Crashed"/"exit_type":"Normal"/' "$PREFS"
  fi

  "$BROWSER" \
    --kiosk \
    --user-data-dir="$PROFILE_DIR" \
    --profile-directory="Default" \
    --password-store=basic \
    --no-first-run \
    --no-default-browser-check \
    --noerrdialogs \
    --disable-infobars \
    --disable-session-crashed-bubble \
    --disable-features=TranslateUI \
    --disable-pinch \
    --overscroll-history-navigation=0 \
    --ozone-platform-hint=auto \
    --autoplay-policy=no-user-gesture-required \
    "$URL"

  sleep 2
done
