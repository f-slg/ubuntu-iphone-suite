#!/usr/bin/env bash
set -euo pipefail

clear
echo "================================================================="
echo " HTTPS NATIVO SOBRE TAILSCALE SERVE (TLS LET'S ENCRYPT)"
echo "================================================================="
echo ""

if ! command -v tailscale >/dev/null 2>&1; then
  echo "Tailscale aún no está instalado. Ejecutando activador base primero..."
  "$HOME/herdr-pocket/activar-tailscale-remoto.sh"
fi

DOMAIN="$(tailscale status --json 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); cs=d.get("CertDomains") or []; print(cs[0] if cs else "")' || true)"

if [ -z "$DOMAIN" ]; then
  echo "Para usar HTTPS nativo en tu tailnet (sin certificados manuales en iOS):"
  echo "  1. Abre https://login.tailscale.com/admin/dns en tu navegador."
  echo "  2. Activa 'MagicDNS' y marca 'Enable HTTPS' en la sección HTTPS Certificates."
  echo "  3. Vuelve a ejecutar este lanzador."
  echo ""
  read -rp "Presiona [ENTER] para cerrar..." _
  exit 0
fi

echo "Dominio TLS detectado en tu tailnet: $DOMAIN"
echo "Configurando proxies TLS locales en segundo plano (tailscale serve)..."
echo ""

sudo tailscale serve --bg --https=8443 http://127.0.0.1:8788
sudo tailscale serve --bg --https=8444 http://127.0.0.1:8795
sudo tailscale serve --bg --https=8445 http://127.0.0.1:8796
sudo tailscale serve --bg --https=8446 http://127.0.0.1:8765

echo ""
echo "================================================================="
echo " TLS ACTIVO EN TU TAILNET:"
echo "  - Herdr Pocket & Pack iOS : https://$DOMAIN:8443"
echo "  - VS Code Mobile          : https://$DOMAIN:8444"
echo "  - Ubuntu Pocket Suite     : https://$DOMAIN:8445"
echo "  - iOS GPS Map 3D          : https://$DOMAIN:8446"
echo "================================================================="
echo ""

if [ -x "$HOME/herdr-pocket/.venv/bin/python" ] && [ -f "$HOME/herdr-pocket/config.json" ]; then
  "$HOME/herdr-pocket/.venv/bin/python" - "$DOMAIN" <<'PY'
import json, os, sys, segno
dom = sys.argv[1]
cfg = json.load(open(os.path.expanduser("~/herdr-pocket/config.json")))
tok = cfg.get("token", "")
url = f"https://{dom}:8443/?token={tok}"
print(f"Escanea este QR en tu iPhone para instalar el Pack de 7 Apps con HTTPS:")
print(f"URL: {url}\n")
segno.make(url, micro=False).terminal(compact=True)
PY
fi

echo ""
read -rp "Presiona [ENTER] para cerrar..." _
