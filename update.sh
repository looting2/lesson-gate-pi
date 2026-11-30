#!/usr/bin/env bash
# Safe update from GitHub. Leaves .env, the database, data/ and the Chromium
# profile ($HOME/.config/lesson-gate-chromium) untouched.
#   ./update.sh                 update, restart Lesson Gate and check it answers
#   ./update.sh --no-restart    update only (the dashboard's Update button: scripts/run_update.py restarts it)
#   ./update.sh --stop-guard    only restart the screen-time guard
set -euo pipefail

# The screen-time guard runs in the desktop session (scripts/kiosk.sh runs "python3 <path>/reward_guard.py");
# stop it so the kiosk loop restarts it with the new code within a few seconds. Only that program is signalled
# (not, say, an editor that has the file open), also when one of the two paths goes through a symlink.
stop_guard() {
  local guard pid script
  guard="$(realpath -- "$APP_DIR/scripts/reward_guard.py")"
  for pid in $(pgrep -u "$(id -un)" -x python3 || true); do
    script="$(tr '\0' '\n' 2>/dev/null < "/proc/$pid/cmdline" | sed -n 2p || true)"
    case "$script" in /*) ;; ?*) script="/proc/$pid/cwd/$script" ;; esac   # relative to that program's folder
    if [ -n "$script" ] && [ "$(realpath -q -- "$script" 2>/dev/null || true)" = "$guard" ]; then
      kill "$pid" 2>/dev/null || true
    fi
  done
}

main() {
  APP_DIR="$(cd "$(dirname "$0")" && pwd)"
  BRANCH="${LESSON_GATE_BRANCH:-main}"
  cd "$APP_DIR"
  if [ "${1:-}" = "--stop-guard" ]; then stop_guard; return 0; fi

  [ -d .git ] || { echo "This folder is not a Git clone. Clone the GitHub repository first."; exit 1; }
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "Tracked files have local changes. Commit, stash, or discard them before updating."; exit 1
  fi
  [ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCH" ] || { echo "Not on branch $BRANCH. Run: git checkout $BRANCH"; exit 1; }

  mkdir -p data/backups
  if [ -f data/lesson_gate.db ]; then
    cp data/lesson_gate.db "data/backups/lesson_gate-$(date +%Y%m%d-%H%M%S).db"
    ls -1t data/backups/lesson_gate-*.db | tail -n +21 | xargs -r rm -f   # keep the newest 20
  fi

  git fetch origin "$BRANCH"
  git merge --ff-only "origin/$BRANCH"

  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
  .venv/bin/python -c "import app; app.init_db()"   # create or migrate the schema
  if [ ! -x .venv/bin/piper ]; then   # natural voice (optional): install or move to the current Piper
    ./scripts/install_piper.sh || echo "Natural voice not installed; the robot voice is used. Try ./scripts/install_piper.sh later."
  fi

  if [ "${1:-}" = "--no-restart" ]; then echo "Updated; Lesson Gate restarts next."; return 0; fi
  sudo systemctl restart lesson-gate
  stop_guard
  for _ in $(seq 1 15); do
    if systemctl is-active --quiet lesson-gate && curl -fs -o /dev/null http://127.0.0.1:8000/; then  # quiet while the app is still starting
      echo "Lesson Gate updated and running."; return 0
    fi
    sleep 1
  done
  echo "Service did not come up. Check: journalctl -u lesson-gate -n 50"; exit 1
}
main "$@"
exit
