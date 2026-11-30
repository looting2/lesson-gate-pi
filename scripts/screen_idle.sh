#!/usr/bin/env bash
# Called by swayidle, which scripts/kiosk.sh starts in the desktop session: notes when the keyboard and mouse
# went quiet (the screen-time guard decides whether the screen may sleep), and wakes the screen on any input.
FLAG="${XDG_RUNTIME_DIR:-/tmp}/lesson-gate-idle"
case "${1:-}" in
  idle) echo $(( $(date +%s) - 60 )) > "$FLAG" ;;   # swayidle calls this after 60 quiet seconds
  active) rm -f "$FLAG"; command -v wlopm >/dev/null && wlopm --on '*' ;;
esac
exit 0
