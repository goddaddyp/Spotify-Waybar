#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOGGLE_SCRIPT="${BASE_DIR}/toggle-spotify-waybar.sh"
BIN_DIR="${HOME}/.local/bin"
BIN_LINK="${BIN_DIR}/spotify-waybar"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_FILE="${APPS_DIR}/spotify-waybar.desktop"

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -f "$BIN_LINK" "$DESKTOP_FILE"
  if command -v kwriteconfig6 >/dev/null 2>&1; then
    kwriteconfig6 --file kglobalshortcutsrc --group "services" --group "spotify-waybar.desktop" --key "_launch" --delete || true
  fi
  echo "Uninstalled Spotify Waybar launcher and Meta+N shortcut."
  exit 0
fi

chmod +x "${BASE_DIR}/spotify.py" "$TOGGLE_SCRIPT"

mkdir -p "$BIN_DIR" "$APPS_DIR"
ln -sf "$TOGGLE_SCRIPT" "$BIN_LINK"

cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Spotify Waybar
Comment=Toggle the Spotify Waybar overlay
Exec="${TOGGLE_SCRIPT}"
Icon=spotify
Terminal=false
Categories=AudioVideo;Audio;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

if command -v kwriteconfig6 >/dev/null 2>&1; then
  kwriteconfig6 --file kglobalshortcutsrc --group "services" --group "spotify-waybar.desktop" --key "_launch" "Meta+N"
  echo "Installed launcher and bound Meta+N in KDE Plasma."
  echo "If Meta+N does not trigger immediately, open System Settings -> Keyboard -> Shortcuts -> Spotify Waybar (or log out and back in)."
else
  echo "Installed launcher to ${BIN_LINK} and ${DESKTOP_FILE}."
  echo "Bind Meta+N to 'Spotify Waybar' in your desktop shortcut settings."
fi
