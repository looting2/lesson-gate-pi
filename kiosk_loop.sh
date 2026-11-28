#!/usr/bin/env bash
set -u
URL="${LESSON_GATE_URL:-http://127.0.0.1:8000}"
while true; do
  chromium --kiosk --no-first-run --noerrdialogs --disable-session-crashed-bubble --disable-features=TranslateUI "$URL"
  sleep 1
done
