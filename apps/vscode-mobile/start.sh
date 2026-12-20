#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${VSCODE_MOBILE_PORT:-8795}"
USER_DATA_DIR="$DIR/user-data"

mkdir -p "$USER_DATA_DIR/User"
if [ ! -f "$USER_DATA_DIR/User/settings.json" ] && [ -f "$DIR/settings.mobile.json" ]; then
  cp "$DIR/settings.mobile.json" "$USER_DATA_DIR/User/settings.json"
fi

# Reuse the auto-generated 6-digit PIN from Herdr Pocket
PIN="$(python3 -c 'import json, os; p=os.path.expanduser("~/herdr-pocket/config.json"); print(json.load(open(p)).get("pin","123456") if os.path.exists(p) else "123456")' 2>/dev/null || echo "123456")"

WORKSPACE_DIR="${VSCODE_DEFAULT_DIR:-$HOME/Documentos/GitHub}"
if [ ! -d "$WORKSPACE_DIR" ]; then
  WORKSPACE_DIR="$HOME"
fi

export PASSWORD="$PIN"
echo "Iniciando VS Code Mobile (code-server) en http://0.0.0.0:$PORT ..."
exec "$DIR/runtime/bin/code-server" \
  --bind-addr "0.0.0.0:$PORT" \
  --auth password \
  --cookie-max-age-seconds 7776000 \
  --locale es \
  --disable-workspace-trust \
  --disable-telemetry \
  --disable-update-check \
  --user-data-dir "$USER_DATA_DIR" \
  --extensions-dir "$HOME/.vscode/extensions" \
  "$WORKSPACE_DIR"
