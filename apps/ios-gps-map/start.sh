#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PMD_BIN="$(command -v pymobiledevice3)"
UV_PY="$(head -n 1 "$PMD_BIN" | sed 's/^#!//')"

echo "Iniciando iOS GPS Map Controller 3D en http://127.0.0.1:8765 ..."
exec "$UV_PY" "$DIR/server.py"
