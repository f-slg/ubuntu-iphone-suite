#!/usr/bin/env bash
set -euo pipefail

clear
echo "================================================================="
echo " ⏸️ PAUSAR ACCESO REMOTO EXTERNO (TAILSCALE DOWN)"
echo "================================================================="
echo ""
if command -v tailscale >/dev/null 2>&1; then
  sudo tailscale down
  echo ""
  echo "✅ Acceso remoto pausado (tus apps siguen funcionando en tu Wi-Fi de casa)."
  notify-send "⏸️ Tailscale Pausado" "Acceso externo 4G/5G desactivado temporalmente." 2>/dev/null || true
else
  echo "Tailscale aún no está instalado."
fi
echo ""
read -rp "Presiona [ENTER] para cerrar..." _
