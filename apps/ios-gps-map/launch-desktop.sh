#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="http://127.0.0.1:8765"

if ! curl -sf "$URL/api/status" >/dev/null 2>&1; then
  nohup "$DIR/start.sh" >"$DIR/server.log" 2>&1 &
  for _ in $(seq 1 25); do
    if curl -sf "$URL/api/status" >/dev/null 2>&1; then
      break
    fi
    sleep 0.3
  done
fi

exec xdg-open "$URL"
