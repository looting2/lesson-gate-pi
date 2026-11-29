#!/usr/bin/env bash
# "Start Lesson Gate" desktop shortcut: end maintenance mode so the kiosk comes back.
curl -fsS -X POST "${LESSON_GATE_URL:-http://127.0.0.1:8000}/kiosk/resume" >/dev/null 2>&1 \
  || notify-send "Lesson Gate" "Lesson Gate is not responding. Try restarting the Pi." 2>/dev/null
