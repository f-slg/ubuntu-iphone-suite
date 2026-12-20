#!/usr/bin/env bash
set -euo pipefail

systemctl --user stop vscode-mobile.service 2>/dev/null || true
pkill -f "[v]scode-mobile/runtime" 2>/dev/null || true
echo "VS Code Web Móvil detenido."
