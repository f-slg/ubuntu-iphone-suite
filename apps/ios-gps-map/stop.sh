#!/usr/bin/env bash
set -euo pipefail

curl -sf -X POST "http://127.0.0.1:8765/api/clear" >/dev/null 2>&1 || true
pkill -f "$HOME/ios-gps-map/server.py" 2>/dev/null || true
echo "Servidor iOS GPS detenido y GPS real restaurado."
