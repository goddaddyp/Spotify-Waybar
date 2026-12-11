#!/usr/bin/env python3
"""Waybar custom/spotify module script using playerctl."""

from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request

PLAYER = "spotify"
MAX_TITLE_LENGTH = 34
MAX_SUBTITLE_LENGTH = 40
SEP = "\x1f"
ART_PATH = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "spotify-waybar-art.jpg")
PLAYERCTL_FORMAT = (
    f"{{{{status}}}}{SEP}{{{{artist}}}}{SEP}{{{{title}}}}{SEP}{{{{album}}}}{SEP}{{{{mpris:artUrl}}}}"
)


def truncate(value: str, max_len: int) -> str:
    """Truncate text to max_len characters, adding an ellipsis if needed."""
    if len(value) <= max_len:
        return value
    return value[: max_len - 1].rstrip() + "…"


def sync_album_art(art_url: str, state: str, last_art_url: str) -> str:
    """Download or copy album art to ART_PATH when the track artwork changes."""
    if state not in ("playing", "paused") or not art_url.strip():
        if os.path.exists(ART_PATH):
            try:
                os.remove(ART_PATH)
            except OSError:
                pass
        return ""

    url = art_url.strip()
    if url == last_art_url and os.path.exists(ART_PATH):
        return url

    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == "file":
            src = urllib.parse.unquote(parsed.path)
            if os.path.isfile(src):
                shutil.copyfile(src, ART_PATH)
                return url
        elif parsed.scheme in ("http", "https"):
            req = urllib.request.Request(url, headers={"User-Agent": "SpotifyWaybar/1.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read()
            tmp_path = f"{ART_PATH}.tmp"
            with open(tmp_path, "wb") as fh:
                fh.write(data)
            os.replace(tmp_path, ART_PATH)
            return url
    except Exception:
        pass

    return last_art_url


def build_payload(status: str, artist: str, title: str, album: str) -> dict[str, str]:
    """Build a Waybar-compatible JSON payload from track metadata."""
    state = status.strip().lower()
    if state not in ("playing", "paused"):
        return {
            "text": "Spotify Offline",
            "tooltip": "Spotify is not running",
            "class": "stopped",
            "alt": "stopped",
        }

    artist_clean = artist.strip()
    title_clean = title.strip() or "Spotify"
    album_clean = album.strip()

    title_line = f"<b>{html.escape(truncate(title_clean, MAX_TITLE_LENGTH), quote=False)}</b>"

    sub_parts = [p for p in (artist_clean, album_clean) if p]
    if sub_parts:
        subtitle_raw = " • ".join(sub_parts)
        subtitle_escaped = html.escape(truncate(subtitle_raw, MAX_SUBTITLE_LENGTH), quote=False)
        display_text = f"{title_line}\n<span size='small' alpha='80%'>{subtitle_escaped}</span>"
    else:
        display_text = title_line

    tooltip_lines = [f"<b>{html.escape(title_clean, quote=False)}</b>"]
    if artist_clean:
        tooltip_lines.append(f"Artist: {html.escape(artist_clean, quote=False)}")
    if album_clean:
        tooltip_lines.append(f"Album: {html.escape(album_clean, quote=False)}")
    tooltip_lines.append(f"Status: {state.capitalize()}")

    return {
        "text": display_text,
        "tooltip": "\n".join(tooltip_lines),
        "class": state,
        "alt": state,
    }


def emit(payload: dict[str, str]) -> None:
    """Write a single JSON line to stdout and flush immediately."""
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def query_once() -> dict[str, str]:
    """Query current Spotify metadata once via playerctl."""
    try:
        result = subprocess.run(
            [
                "playerctl",
                f"--player={PLAYER}",
                "metadata",
                "--format",
                PLAYERCTL_FORMAT,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return {
            "text": "playerctl missing",
            "tooltip": "Install playerctl to use the Spotify Waybar module.",
            "class": "stopped",
            "alt": "stopped",
        }

    if result.returncode != 0 or not result.stdout.strip():
        sync_album_art("", "stopped", "")
        return build_payload("stopped", "", "", "")

    parts = result.stdout.rstrip("\n").split(SEP, 4)
    while len(parts) < 5:
        parts.append("")
    status, artist, title, album, art_url = parts
    sync_album_art(art_url, status.strip().lower(), "")
    return build_payload(status, artist, title, album)


def stream_spotify() -> None:
    """Continuously stream Spotify metadata updates to Waybar."""
    last_payload: dict[str, str] | None = None
    last_art_url = ""

    while True:
        try:
            proc = subprocess.Popen(
                [
                    "playerctl",
                    f"--player={PLAYER}",
                    "metadata",
                    "--follow",
                    "--format",
                    PLAYERCTL_FORMAT,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except FileNotFoundError:
            emit(query_once())
            time.sleep(5)
            continue

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\n")
            if not line:
                continue
            parts = line.split(SEP, 4)
            while len(parts) < 5:
                parts.append("")
            status, artist, title, album, art_url = parts
            state = status.strip().lower()
            last_art_url = sync_album_art(art_url, state, last_art_url)
            payload = build_payload(status, artist, title, album)
            if payload != last_payload:
                emit(payload)
                last_payload = payload

        proc.wait()
        last_art_url = sync_album_art("", "stopped", last_art_url)
        stopped_payload = build_payload("stopped", "", "", "")
        if stopped_payload != last_payload:
            emit(stopped_payload)
            last_payload = stopped_payload

        time.sleep(2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Waybar Spotify status module")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print current status once and exit",
    )
    parser.add_argument(
        "--art-path",
        action="store_true",
        help="Print album art path if it exists and exit",
    )
    args = parser.parse_args()

    signal.signal(signal.SIGPIPE, signal.SIG_DFL)

    if args.art_path:
        if os.path.exists(ART_PATH):
            print(ART_PATH)
        return 0

    if args.once:
        emit(query_once())
        return 0

    try:
        stream_spotify()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
