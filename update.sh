#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
if [ ! -d .git ]; then
  echo "This folder is not a Git clone. Clone the GitHub repository on the Pi first."
  exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Tracked files have local changes. Commit, stash, or discard them before updating."
  exit 1
fi
mkdir -p data/backups
if [ -f data/lesson_gate.db ]; then
  cp data/lesson_gate.db "data/backups/lesson_gate-$(date +%Y%m%d-%H%M%S).db"
fi
git fetch origin main
git pull --ff-only origin main
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
sudo systemctl restart lesson-gate
sudo systemctl --no-pager --full status lesson-gate | head -20
echo "Lesson Gate updated successfully."
