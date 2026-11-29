#!/usr/bin/env bash
# Manual run for development.
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
exec .venv/bin/uvicorn app:app --host 0.0.0.0 --port 8000
