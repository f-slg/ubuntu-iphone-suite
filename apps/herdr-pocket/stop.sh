#!/usr/bin/env bash
set -euo pipefail

systemctl --user stop herdr-pocket.service 2>/dev/null || true
pkill -f "[h]erdr-pocket/server.py" 2>/dev/null || true
echo "Servidor Herdr Pocket detenido."
