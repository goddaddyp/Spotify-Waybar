#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run this script as your normal user (without sudo). It will ask for sudo only when needed."
  exit 1
fi

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="/opt/spotify-waybar"
TOGGLE_SCRIPT="${INSTALL_DIR}/toggle-spotify-waybar.sh"
GLOBAL_BIN="/usr/local/bin/spotify-waybar"
OLD_BIN_LINK="${HOME}/.local/bin/spotify-waybar"
APPS_DIR="${HOME}/.local/share/applications"
DESKTOP_FILE="${APPS_DIR}/spotify-waybar.desktop"

if [[ "${1:-}" == "--uninstall" ]]; then
  rm -f "$OLD_BIN_LINK" "$DESKTOP_FILE"
  sudo rm -rf "$INSTALL_DIR" "$GLOBAL_BIN"
  if command -v kwriteconfig6 >/dev/null 2>&1; then
    kwriteconfig6 --file kglobalshortcutsrc --group "services" --group "spotify-waybar.desktop" --key "_launch" --delete || true
  fi
  echo "Uninstalled Spotify Waybar from ${INSTALL_DIR} and removed Meta+N shortcut."
  exit 0
fi

sudo mkdir -p "$INSTALL_DIR"
sudo cp -r "${BASE_DIR}/." "$INSTALL_DIR/"
sudo chmod +x "${INSTALL_DIR}/spotify.py" "${INSTALL_DIR}/widget.py" "$TOGGLE_SCRIPT"
sudo ln -sf "$TOGGLE_SCRIPT" "$GLOBAL_BIN"

rm -f "$OLD_BIN_LINK"

mkdir -p "$APPS_DIR"
cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Spotify Waybar
Comment=Toggle the Spotify Waybar overlay
Exec=${TOGGLE_SCRIPT}
Icon=spotify
Terminal=false
Categories=AudioVideo;Audio;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

if command -v kwriteconfig6 >/dev/null 2>&1; then
  kwriteconfig6 --file kglobalshortcutsrc --group "services" --group "spotify-waybar.desktop" --key "_launch" "Meta+N"
  echo "Installed to ${INSTALL_DIR} and bound Meta+N in KDE Plasma."
else
  echo "Installed to ${INSTALL_DIR}, ${GLOBAL_BIN}, and ${DESKTOP_FILE}."
  echo "Bind Meta+N to 'Spotify Waybar' in your desktop shortcut settings."
fi