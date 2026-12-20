#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=================================================================="
echo " 🚀 Instalador de Ubuntu ↔ iPhone Pocket Suite (8 Módulos)"
echo "=================================================================="
echo ""

# 1. Ensure uv & pymobiledevice3
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  echo "▶ Instalando gestor ultrarrápido uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

if ! command -v pymobiledevice3 >/dev/null 2>&1; then
  echo "▶ Instalando pymobiledevice3 (túnel iOS sin root, USB + Wi-Fi)..."
  uv tool install pymobiledevice3
fi

# 2. Deploy standalone app folders into $HOME (preserving existing config.json / data.json)
for app in herdr-pocket ubuntu-pocket-suite ios-gps-map iphone-mirror vscode-mobile; do
  echo "▶ Sincronizando módulo ~/$app ..."
  mkdir -p "$HOME/$app"
  cp -rn "$REPO_DIR/apps/$app/"* "$HOME/$app/" 2>/dev/null || cp -r "$REPO_DIR/apps/$app/"* "$HOME/$app/"
  chmod +x "$HOME/$app/"*.sh 2>/dev/null || true
done

cp "$REPO_DIR/scripts/activar-tailscale-remoto.sh" "$HOME/herdr-pocket/"
cp "$REPO_DIR/scripts/activar-https-tailscale.sh" "$HOME/herdr-pocket/"
cp "$REPO_DIR/scripts/pausar-tailscale-remoto.sh" "$HOME/herdr-pocket/"
cp "$REPO_DIR/assets/icons/tailscale-512.png" "$HOME/herdr-pocket/tailscale-icon.png"
chmod +x "$HOME/herdr-pocket/"*.sh

# 3. Create Python virtual environments
echo "▶ Configurando entornos virtuales Python aislados..."
if [ ! -d "$HOME/herdr-pocket/.venv" ]; then
  uv venv "$HOME/herdr-pocket/.venv"
fi
uv pip install --python "$HOME/herdr-pocket/.venv/bin/python" fastapi uvicorn websockets segno requests

if [ ! -d "$HOME/ubuntu-pocket-suite/.venv" ]; then
  uv venv "$HOME/ubuntu-pocket-suite/.venv"
fi
uv pip install --python "$HOME/ubuntu-pocket-suite/.venv/bin/python" fastapi uvicorn websockets python-multipart psutil pillow requests

# 4. Download standalone code-server for VS Code Mobile if not present
if [ ! -x "$HOME/vscode-mobile/runtime/bin/code-server" ]; then
  echo "▶ Descargando code-server standalone (MIT, compatible Safari iOS HTTP/Tailscale)..."
  mkdir -p "$HOME/vscode-mobile/runtime"
  CS_URL="$(curl -sL https://api.github.com/repos/coder/code-server/releases/latest | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next(a["browser_download_url"] for a in d["assets"] if "linux-amd64.tar.gz" in a["name"]))')"
  curl -fL --progress-bar "$CS_URL" | tar -xz -C "$HOME/vscode-mobile/runtime" --strip-components=1
  cp "$HOME/vscode-mobile/icon-180.png" "$HOME/vscode-mobile/runtime/src/browser/media/pwa-icon-192.png" 2>/dev/null || true
  cp "$HOME/vscode-mobile/icon-512.png" "$HOME/vscode-mobile/runtime/src/browser/media/pwa-icon-512.png" 2>/dev/null || true
fi

# 5. Install & enable systemd --user services (no sudo needed)
echo "▶ Registrando servicios automáticos systemd --user..."
mkdir -p "$HOME/.config/systemd/user"
cp "$REPO_DIR/systemd/"*.service "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now herdr-pocket.service ubuntu-pocket-suite.service ios-gps-map.service vscode-mobile.service

# 6. Install Ubuntu Desktop & App Menu launchers
echo "▶ Creando lanzadores de escritorio Ubuntu..."
mkdir -p "$HOME/.local/share/applications"

cat > "$HOME/.local/share/applications/herdr-pocket.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Herdr Pocket & Modo Cátedra
Comment=Control móvil de agentes IA, presentaciones Quarto y Suite iPhone
Exec=$HOME/herdr-pocket/launch-desktop.sh
Icon=$HOME/herdr-pocket/icon-512.png
Terminal=false
Categories=Development;
StartupNotify=true
EOF

cat > "$HOME/.local/share/applications/ios-gps-map.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=iOS GPS Map 3D
Comment=Simulador GPS 3D estilo videojuego para iPhone por Wi-Fi o USB
Exec=$HOME/ios-gps-map/launch-desktop.sh
Icon=$HOME/ios-gps-map/icon-512.png
Terminal=false
Categories=Utility;
StartupNotify=true
EOF

cat > "$HOME/.local/share/applications/iphone-mirror.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=iPhone Mirroring
Comment=Pantalla, audio, control táctil y portapapeles de tu iPhone en vivo en Ubuntu
Exec=$HOME/iphone-mirror/launch-desktop.sh
Icon=$HOME/iphone-mirror/icon.svg
Terminal=false
Categories=Utility;
StartupNotify=true
Actions=StopMirror;

[Desktop Action StopMirror]
Name=Detener transmisión y liberar cámara
Exec=$HOME/iphone-mirror/stop.sh
EOF

TERM_BIN="$(command -v ptyxis || command -v gnome-terminal || command -v x-terminal-emulator || echo /usr/bin/x-terminal-emulator)"
cat > "$HOME/.local/share/applications/activar-tailscale.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Activar Tailscale (Acceso 4G/5G)
Comment=Activa Tailscale y tus 7 apps iPhone para conectarte desde cualquier señal
Exec=$TERM_BIN -- $HOME/herdr-pocket/activar-tailscale-remoto.sh
Icon=$HOME/herdr-pocket/tailscale-icon.png
Terminal=false
Categories=Network;
StartupNotify=true
Actions=EnableHttps;PauseTailscale;

[Desktop Action EnableHttps]
Name=Activar HTTPS TLS (Tailscale Serve)
Exec=$TERM_BIN -- $HOME/herdr-pocket/activar-https-tailscale.sh

[Desktop Action PauseTailscale]
Name=Pausar conexión remota (Tailscale Down)
Exec=$TERM_BIN -- $HOME/herdr-pocket/pausar-tailscale-remoto.sh
EOF

chmod +x "$HOME/.local/share/applications/"*.desktop
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
if [ -d "$DESKTOP_DIR" ]; then
  cp "$HOME/.local/share/applications/activar-tailscale.desktop" "$DESKTOP_DIR/Activar-Tailscale-4G-5G.desktop"
  chmod +x "$DESKTOP_DIR/Activar-Tailscale-4G-5G.desktop"
  gio set "$DESKTOP_DIR/Activar-Tailscale-4G-5G.desktop" metadata::trusted true 2>/dev/null || true
fi
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

sleep 2
echo ""
echo "=================================================================="
echo " ✅ ¡Instalación completada! Servicios activos:"
echo "    • Herdr Pocket & Modo Cátedra -> http://127.0.0.1:8788"
echo "    • Ubuntu Pocket Suite (4 apps)-> http://127.0.0.1:8796"
echo "    • VS Code Mobile              -> http://127.0.0.1:8795"
echo "    • iOS GPS Map 3D              -> http://127.0.0.1:8765"
echo "=================================================================="
