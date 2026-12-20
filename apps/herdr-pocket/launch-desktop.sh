#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${1:-qr}"

if ! curl -sf "http://127.0.0.1:8788/api/pairing-info" >/dev/null 2>&1; then
  nohup "$DIR/start.sh" >"$DIR/server.log" 2>&1 &
  for _ in $(seq 1 25); do
    if curl -sf "http://127.0.0.1:8788/api/pairing-info" >/dev/null 2>&1; then
      break
    fi
    sleep 0.3
  done
fi

if [ "$MODE" = "projector" ]; then
  exec xdg-open "http://127.0.0.1:8788/projector"
else
  TOK="$("$DIR/.venv/bin/python" -c "import json; print(json.load(open('$DIR/config.json'))['token'])")"
  exec xdg-open "http://127.0.0.1:8788/?token=$TOK"
fi
