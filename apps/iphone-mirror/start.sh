#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
PORT="${IPHONE_MIRROR_PORT:-8790}"

# Auto-detect paired iPhone UDID from env, saved GPS session, or RemotePairing records
UDID="${IPHONE_UDID:-}"
if [ -z "$UDID" ] && [ -f "$HOME/ios-gps-map/data.json" ]; then
  UDID="$(python3 -c 'import json, os; d=json.load(open(os.path.expanduser("~/ios-gps-map/data.json"))); print((d.get("session",{}).get("device",{}) or {}).get("udid",""))' 2>/dev/null || true)"
fi
if [ -z "$UDID" ]; then
  UDID="$(python3 -c 'import pathlib; ps=sorted(pathlib.Path.home().glob(".pymobiledevice3/remote_*.plist")); print(ps[0].stem.replace("remote_","") if ps else "")' 2>/dev/null || true)"
fi

UDID_ARGS=()
if [ -n "$UDID" ]; then
  UDID_ARGS=(--udid "$UDID")
fi

# Prefer USB if connected (lower latency), otherwise use wireless Wi-Fi RemotePairing
if [ -S /var/run/usbmuxd ] && pymobiledevice3 --no-color usbmux list --usb 2>/dev/null | grep -q "${UDID:-UniqueDeviceID}"; then
  echo "Iniciando iPhone Mirroring por USB en http://127.0.0.1:$PORT ..."
  exec pymobiledevice3 --reconnect developer core-device display serve-web "${UDID_ARGS[@]}" --http-port "$PORT"
else
  echo "Iniciando iPhone Mirroring inalámbrico por Wi-Fi en http://127.0.0.1:$PORT ..."
  exec pymobiledevice3 --reconnect developer core-device display serve-web --remotepairing "${UDID_ARGS[@]}" --http-port "$PORT"
fi
