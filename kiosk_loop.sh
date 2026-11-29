#!/usr/bin/env bash
# Compatibility shim for older installs whose autostart still points here.
exec "$(cd "$(dirname "$0")" && pwd)/scripts/kiosk.sh" "$@"
