#!/usr/bin/env bash
set -euo pipefail
systemctl --user stop ubuntu-pocket-suite.service 2>/dev/null || true
pkill -f "[u]buntu-pocket-suite/server.py" 2>/dev/null || true
echo "Ubuntu Pocket Suite detenido."
