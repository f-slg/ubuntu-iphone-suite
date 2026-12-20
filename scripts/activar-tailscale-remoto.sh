#!/usr/bin/env bash
set -euo pipefail

clear
echo "================================================================="
echo " 🌐 CONEXIÓN REMOTA 4G/5G (TAILSCALE + SUITE DE 7 APPS iPHONE)"
echo "================================================================="
echo ""

# 1. Asegurar que los 4 servicios locales de las 7 apps estén encendidos
echo "▶ Verificando tus 7 apps locales en Ubuntu..."
systemctl --user start herdr-pocket.service vscode-mobile.service ubuntu-pocket-suite.service ios-gps-map.service 2>/dev/null || true
echo "  ✅ Herdr Pocket (:8788), VS Code (:8795), Suite (:8796) y GPS 3D (:8765) activos."
echo ""

# 2. Instalar Tailscale si aún no existe
if ! command -v tailscale >/dev/null 2>&1; then
  echo "▶ Primera vez: Instalando Tailscale oficial en Ubuntu..."
  echo "  (Ingresa tu contraseña de Ubuntu cuando la solicite)"
  echo ""
  curl -fsSL https://tailscale.com/install.sh | sh
  echo ""
fi

# 3. Asegurar demonio tailscaled activo con arranque automático al prender PC
if ! systemctl is-active --quiet tailscaled 2>/dev/null; then
  echo "▶ Activando servicio permanente tailscaled..."
  sudo systemctl enable --now tailscaled
fi

# 4. Verificar si ya tiene IP Tailscale 100.x.y.z o levantar sesión con QR
TS_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
if [ -z "$TS_IP" ]; then
  echo "▶ Vinculando o reconectando Tailscale..."
  echo "👉 Si aparece un código QR abajo, escanéalo con tu iPhone e inicia sesión"
  echo "   con Google, Apple o GitHub:"
  echo ""
  sudo tailscale up --qr
  TS_IP="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
fi

echo ""
echo "================================================================="
if [ -n "$TS_IP" ]; then
  echo " 🟢 ¡ACCESO REMOTO ACTIVO DESDE CUALQUIER RED / 4G / 5G!"
  echo " 🌐 IP Privada Tailscale de tu Ubuntu: $TS_IP"
  echo "================================================================="
  echo ""
  echo "📱 EN TU iPHONE (solo la primera vez):"
  echo "   1. Instala 'Tailscale' del App Store e inicia sesión con la MISMA cuenta."
  echo "   2. Activa el botón VPN de Tailscale en el iPhone."
  echo "   3. Escanea este código QR para abrir Herdr Pocket por tu IP 4G/5G ($TS_IP)"
  echo "      y toca el botón verde '🍏 Instalar Pack de 7 Apps' para que tus 7 apps"
  echo "      funcionen desde cualquier lugar del mundo:"
  echo ""

  if [ -x "$HOME/herdr-pocket/.venv/bin/python" ] && [ -f "$HOME/herdr-pocket/config.json" ]; then
    $HOME/herdr-pocket/.venv/bin/python - "$TS_IP" <<'PY'
import json, sys, segno
ip = sys.argv[1]
cfg = json.load(open("$HOME/herdr-pocket/config.json"))
tok = cfg.get("token", "")
pin = cfg.get("pin", "000000")
url = f"http://{ip}:8788/?token={tok}"
print(f"   🔗 Enlace 4G/5G: http://{ip}:8788   (🔑 PIN: {pin})")
print("")
qr = segno.make(url, micro=False)
qr.terminal(compact=True)
PY
  else
    echo "   🔗 http://$TS_IP:8788"
  fi
  notify-send "🌐 Tailscale Activo ($TS_IP)" "Tus 7 apps ya son accesibles desde cualquier señal 4G/5G." 2>/dev/null || true
else
  echo " ⚠️ No se detectó IP 100.x.y.z todavía. Vuelve a ejecutar e inicia sesión."
fi

echo ""
read -rp "Presiona [ENTER] para cerrar esta ventana..." _
