#!/usr/bin/env bash
set -euo pipefail

# Send SIGINT (Ctrl-C) first so pymobiledevice3 cleanly stops DisplayService
# and releases iOS's camera/microphone hardware lock immediately.
pkill -INT -f "[c]ore-device display serve-web" 2>/dev/null || true
sleep 0.6
pkill -TERM -f "[c]ore-device display serve-web" 2>/dev/null || true
echo "Espejo de iPhone detenido (cámara y micrófono del iPhone liberados)."
