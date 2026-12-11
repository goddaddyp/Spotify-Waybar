#!/usr/bin/env bash
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
BASE_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
WIDGET_SCRIPT="${BASE_DIR}/widget.py"
PID_FILE="${XDG_RUNTIME_DIR:-/tmp}/spotify-waybar.pid"

if [[ -f "$PID_FILE" ]]; then
  old_pid="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [[ -n "$old_pid" ]] && kill -0 "$old_pid" 2>/dev/null; then
    kill "$old_pid" 2>/dev/null || true
    rm -f "$PID_FILE"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

if pkill -f "python3 ${WIDGET_SCRIPT}" 2>/dev/null; then
  exit 0
fi

setsid -f python3 "$WIDGET_SCRIPT" </dev/null >/dev/null 2>&1
sleep 0.2
pgrep -n -f "python3 ${WIDGET_SCRIPT}" > "$PID_FILE" || true
