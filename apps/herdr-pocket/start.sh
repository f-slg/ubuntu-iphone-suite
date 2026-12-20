#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Iniciando Herdr Pocket & Modo Cátedra en puerto 8788..."
exec "$DIR/.venv/bin/python" "$DIR/server.py"
