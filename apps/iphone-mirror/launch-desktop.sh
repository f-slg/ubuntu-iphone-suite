#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
export DISPLAY="${DISPLAY:-:0}"
export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="http://127.0.0.1:8790/"
PROFILE_DIR="$DIR/.chrome-profile"

if ! curl -sfI "$URL" >/dev/null 2>&1; then
  "$DIR/start.sh" >"$DIR/mirror.log" 2>&1 &
  for _ in $(seq 1 35); do
    if curl -sfI "$URL" >/dev/null 2>&1; then
      break
    fi
    sleep 0.35
  done
fi

# Dedicated profile ensures Chrome stays bound to THIS window's lifecycle:
# as soon as the user closes the iPhone Mirroring window (X), we automatically
# stop DisplayService so the iPhone camera & microphone unlock immediately!
if command -v google-chrome >/dev/null 2>&1; then
  trap '"$DIR/stop.sh" >/dev/null 2>&1 || true' EXIT INT TERM
  google-chrome \
    --user-data-dir="$PROFILE_DIR" \
    --no-first-run \
    --no-default-browser-check \
    --window-size=1020,900 \
    --app="$URL" >/dev/null 2>&1 || true
else
  xdg-open "$URL" >/dev/null 2>&1 &
fi
