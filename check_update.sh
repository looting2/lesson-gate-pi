#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
git fetch origin main --quiet
LOCAL="$(git rev-parse HEAD)"
REMOTE="$(git rev-parse origin/main)"
if [ "$LOCAL" = "$REMOTE" ]; then
  echo "Up to date."
else
  echo "Update available. Run ./update.sh"
  git log --oneline --decorate HEAD..origin/main
fi
