#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
BRANCH="${LESSON_GATE_BRANCH:-main}"
git fetch origin "$BRANCH" --quiet
if [ "$(git rev-parse HEAD)" = "$(git rev-parse "origin/$BRANCH")" ]; then
  echo "Up to date."
else
  echo "Update available. Run ./update.sh"
  git log --oneline --decorate "HEAD..origin/$BRANCH"
fi
