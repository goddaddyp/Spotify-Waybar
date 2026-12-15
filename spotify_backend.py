#!/usr/bin/env python3
"""Spotify MPRIS (in-process D-Bus + playerctl fallback) & Web API backend."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

try:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    HAS_GIO = True
except Exception:
    HAS_GIO = False

PLAYER = "spotify"
MPRIS_BUS = f"org.mpris.MediaPlayer2.{PLAYER}"
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
PROPS_IFACE = "org.freedesktop.DBus.Properties"

SEP = "\x1f"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ART_PATH = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "spotify-widget-art.jpg")
CONFIG_DIR = os.path.expanduser("~/.config/spotify-waybar")
AUTH_FILE = os.path.join(CONFIG_DIR, "auth.json")
POSITION_FILE = os.path.join(CONFIG_DIR, "position.json")
LOCAL_PLAYLISTS_FILE = os.path.join(BASE_DIR, "playlists.json")
REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "playlist-read-private playlist-read-collaborative"

FORMAT_STR = (
    f"{{{{status}}}}{SEP}{{{{artist}}}}{SEP}{{{{title}}}}{SEP}"
    f"{{{{album}}}}{SEP}{{{{mpris:artUrl}}}}{SEP}{{{{position}}}}{SEP}{{{{mpris:length}}}}"
)

_dbus_bus: Gio.DBusConnection | None = None
_last_track_id: str = ""


def _get_bus() -> Gio.DBusConnection | None:
    global _dbus_bus
    if not HAS_GIO:
        return None
    if _dbus_bus is None or _dbus_bus.is_closed():
        try:
            _dbus_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception:
            _dbus_bus = None
    return _dbus_bus


def _dbus_call(method: str, params: GLib.Variant | None = None) -> bool:
    bus = _get_bus()
    if bus is None:
        return False
    try:
        bus.call_sync(
            MPRIS_BUS,
            MPRIS_PATH,
            MPRIS_PLAYER_IFACE,
            method,
            params,
            None,
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        return True
    except Exception:
        return False


def _dbus_get_prop(prop: str):
    bus = _get_bus()
    if bus is None:
        return None
    try:
        res = bus.call_sync(
            MPRIS_BUS,
            MPRIS_PATH,
            PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (MPRIS_PLAYER_IFACE, prop)),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        return res.unpack()[0]
    except Exception:
        return None


def _dbus_set_prop(prop: str, value: GLib.Variant) -> bool:
    bus = _get_bus()
    if bus is None:
        return False
    try:
        bus.call_sync(
            MPRIS_BUS,
            MPRIS_PATH,
            PROPS_IFACE,
            "Set",
            GLib.Variant("(ssv)", (MPRIS_PLAYER_IFACE, prop, value)),
            None,
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        return True
    except Exception:
        return False


@dataclass
class TrackState:
    status: str = "stopped"
    artist: str = ""
    title: str = "Spotify Offline"
    album: str = ""
    art_path: str = ""
    art_url: str = ""
    position_sec: float = 0.0
    length_sec: float = 0.0
    shuffle: bool = False
    loop: str = "None"

    @property
    def progress(self) -> float:
        if self.length_sec <= 0:
            return 0.0
        return max(0.0, min(1.0, self.position_sec / self.length_sec))

    @property
    def remaining_text(self) -> str:
        if self.length_sec <= 0:
            return ""
        rem = max(0, int(self.length_sec - self.position_sec))
        mins, secs = divmod(rem, 60)
        return f"-{mins}:{secs:02d}"


def _sync_art(art_url: str, status: str, last_url: str) -> tuple[str, str]:
    if status not in ("playing", "paused") or not art_url.strip():
        return "", ""

    url = art_url.strip()
    if url == last_url and os.path.exists(ART_PATH):
        return url, ART_PATH

    try:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == "file":
            src = urllib.parse.unquote(parsed.path)
            if os.path.isfile(src):
                shutil.copyfile(src, ART_PATH)
                return url, ART_PATH
        elif parsed.scheme in ("http", "https"):
            req = urllib.request.Request(url, headers={"User-Agent": "SpotifyCard/1.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = resp.read()
            tmp = f"{ART_PATH}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, ART_PATH)
            return url, ART_PATH
    except Exception:
        pass

    return last_url, ART_PATH if os.path.exists(ART_PATH) else ""


def _fetch_state_dbus(last_art_url: str) -> tuple[TrackState, str] | None:
    global _last_track_id
    bus = _get_bus()
    if bus is None:
        return None
    try:
        res = bus.call_sync(
            MPRIS_BUS,
            MPRIS_PATH,
            PROPS_IFACE,
            "GetAll",
            GLib.Variant("(s)", (MPRIS_PLAYER_IFACE,)),
            GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE,
            500,
            None,
        )
        props: dict = res.unpack()[0]
    except Exception:
        return TrackState(), ""

    status = str(props.get("PlaybackStatus", "Stopped")).strip().lower()
    if status not in ("playing", "paused"):
        _last_track_id = ""
        return TrackState(), ""

    meta = props.get("Metadata", {}) or {}
    _last_track_id = str(meta.get("mpris:trackid") or "")
    artists = meta.get("xesam:artist") or []
    if isinstance(artists, (list, tuple)):
        artist = ", ".join(str(a) for a in artists if a).strip()
    else:
        artist = str(artists).strip()

    title = str(meta.get("xesam:title") or "").strip()
    album = str(meta.get("xesam:album") or "").strip()
    art_url = str(meta.get("mpris:artUrl") or "").strip()
    pos_sec = float(props.get("Position", 0) or 0) / 1_000_000.0
    len_sec = float(meta.get("mpris:length", 0) or 0) / 1_000_000.0
    shuffle_on = bool(props.get("Shuffle", False))
    loop_mode = str(props.get("LoopStatus", "None") or "None")

    new_url, art_path = _sync_art(art_url, status, last_art_url)
    return (
        TrackState(
            status=status,
            artist=artist or "Unknown Artist",
            title=title or "Spotify",
            album=album,
            art_path=art_path,
            art_url=new_url,
            position_sec=pos_sec,
            length_sec=len_sec,
            shuffle=shuffle_on,
            loop=loop_mode,
        ),
        new_url,
    )


def fetch_state(last_art_url: str = "") -> tuple[TrackState, str]:
    """Query current Spotify track, progress, and album art."""
    dbus_result = _fetch_state_dbus(last_art_url)
    if dbus_result is not None:
        return dbus_result

    try:
        res = subprocess.run(
            ["playerctl", f"--player={PLAYER}", "metadata", "--format", FORMAT_STR],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return TrackState(title="playerctl missing"), ""

    if res.returncode != 0 or not res.stdout.strip():
        return TrackState(), ""

    parts = res.stdout.rstrip("\n").split(SEP, 6)
    while len(parts) < 7:
        parts.append("")

    raw_status, artist, title, album, art_url, pos_raw, len_raw = parts
    status = raw_status.strip().lower()
    if status not in ("playing", "paused"):
        return TrackState(), ""

    try:
        pos_sec = float(pos_raw) / 1_000_000.0 if pos_raw.strip() else 0.0
    except ValueError:
        pos_sec = 0.0

    try:
        len_sec = float(len_raw) / 1_000_000.0 if len_raw.strip() else 0.0
    except ValueError:
        len_sec = 0.0

    new_url, art_path = _sync_art(art_url, status, last_art_url)
    return (
        TrackState(
            status=status,
            artist=artist.strip() or "Unknown Artist",
            title=title.strip() or "Spotify",
            album=album.strip(),
            art_path=art_path,
            art_url=new_url,
            position_sec=pos_sec,
            length_sec=len_sec,
        ),
        new_url,
    )


def send_command(action: str) -> None:
    """Run a playback command (previous, play-pause, next) via D-Bus with playerctl fallback."""
    dbus_methods = {
        "previous": "Previous",
        "play-pause": "PlayPause",
        "next": "Next",
    }
    method = dbus_methods.get(action)
    if method and _dbus_call(method):
        return
    subprocess.Popen(
        ["playerctl", f"--player={PLAYER}", action],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def seek_to(seconds: float) -> None:
    """Seek Spotify playback to the given position in seconds."""
    pos_us = int(max(0.0, seconds) * 1_000_000)
    track_id = _last_track_id
    if not track_id and HAS_GIO:
        meta = _dbus_get_prop("Metadata")
        if isinstance(meta, dict):
            track_id = str(meta.get("mpris:trackid") or "")
    if track_id and HAS_GIO and _dbus_call("SetPosition", GLib.Variant("(ox)", (track_id, pos_us))):
        return
    subprocess.Popen(
        ["playerctl", f"--player={PLAYER}", "position", f"{max(0.0, seconds):.2f}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def adjust_volume(delta: float) -> int | None:
    """Adjust Spotify volume by delta and return new percentage."""
    if HAS_GIO:
        cur = _dbus_get_prop("Volume")
        if cur is not None:
            new_vol = max(0.0, min(1.0, float(cur) + delta))
            if _dbus_set_prop("Volume", GLib.Variant("d", new_vol)):
                return max(0, min(100, int(round(new_vol * 100))))

    sign = "+" if delta >= 0 else "-"
    step = f"{abs(delta):.2f}{sign}"
    try:
        res = subprocess.run(
            [
                "sh",
                "-c",
                f'playerctl --player="{PLAYER}" volume "{step}" && playerctl --player="{PLAYER}" volume',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return max(0, min(100, int(round(float(res.stdout.strip().splitlines()[-1]) * 100))))
    except Exception:
        pass
    return None


def toggle_shuffle() -> None:
    """Toggle Spotify shuffle mode."""
    if HAS_GIO:
        cur = _dbus_get_prop("Shuffle")
        if cur is not None and _dbus_set_prop("Shuffle", GLib.Variant("b", not bool(cur))):
            return
    subprocess.Popen(
        ["playerctl", f"--player={PLAYER}", "shuffle", "Toggle"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def cycle_loop(current_loop: str) -> None:
    """Cycle Spotify loop mode: None -> Playlist -> Track -> None."""
    order = {"None": "Playlist", "Playlist": "Track", "Track": "None"}
    next_mode = order.get(current_loop, "Playlist")
    if HAS_GIO and _dbus_set_prop("LoopStatus", GLib.Variant("s", next_mode)):
        return
    subprocess.Popen(
        ["playerctl", f"--player={PLAYER}", "loop", next_mode],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def start_follow_listener(on_change) -> None:
    """Watch playerctl metadata --follow in a daemon thread and call on_change()."""

    def _worker() -> None:
        while True:
            try:
                proc = subprocess.Popen(
                    [
                        "playerctl",
                        f"--player={PLAYER}",
                        "metadata",
                        "--follow",
                        "--format",
                        "{{status}}|{{title}}|{{artist}}|{{mpris:artUrl}}",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                assert proc.stdout is not None
                for _line in proc.stdout:
                    on_change()
                proc.wait()
                on_change()
            except Exception:
                pass
            time.sleep(2)

    threading.Thread(target=_worker, daemon=True).start()


def open_uri(uri: str) -> None:
    """Open or play a Spotify URI via D-Bus, playerctl, spotify CLI, or xdg-open."""
    if uri.startswith(("spotify:track:", "spotify:album:", "spotify:playlist:")):
        if HAS_GIO and _dbus_call("OpenUri", GLib.Variant("(s)", (uri,))):
            return
        res = subprocess.run(
            ["playerctl", f"--player={PLAYER}", "open", uri],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0:
            return

    if shutil.which("spotify"):
        subprocess.Popen(
            ["spotify", f"--uri={uri}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return

    subprocess.Popen(
        ["xdg-open", uri],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _load_auth() -> dict:
    if not os.path.isfile(AUTH_FILE):
        return {}
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_auth(data: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(AUTH_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def load_position(default_x: int = 14, default_y: int = 14) -> tuple[int, int]:
    """Load saved (x, y) screen margin for the widget."""
    if not os.path.isfile(POSITION_FILE):
        return default_x, default_y
    try:
        with open(POSITION_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return int(data.get("x", default_x)), int(data.get("y", default_y))
    except Exception:
        return default_x, default_y


def save_position(x: int, y: int) -> None:
    """Persist (x, y) screen margin for the widget."""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(POSITION_FILE, "w", encoding="utf-8") as fh:
            json.dump({"x": int(x), "y": int(y)}, fh)
    except Exception:
        pass


def has_api_auth() -> bool:
    auth = _load_auth()
    return bool(auth.get("client_id") and auth.get("refresh_token"))


def _get_access_token() -> str | None:
    auth = _load_auth()
    client_id = auth.get("client_id")
    refresh_token = auth.get("refresh_token")
    if not client_id or not refresh_token:
        return None

    if auth.get("access_token") and auth.get("expires_at", 0) > time.time() + 30:
        return auth["access_token"]

    body = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://accounts.spotify.com/api/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
        auth["access_token"] = tok["access_token"]
        auth["expires_at"] = time.time() + tok.get("expires_in", 3600)
        if tok.get("refresh_token"):
            auth["refresh_token"] = tok["refresh_token"]
        _save_auth(auth)
        return auth["access_token"]
    except Exception:
        return None


def _api_get(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def start_pkce_auth(client_id: str, on_done) -> None:
    """Run Spotify PKCE OAuth flow in a background thread and invoke on_done(success, error_msg)."""
    cid = client_id.strip()
    if not cid:
        on_done(False, "Client ID is empty")
        return

    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(16)

    auth_url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(
        {
            "client_id": cid,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPES,
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )

    def _worker() -> None:
        result_code: list[str] = []

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)
                if params.get("state", [""])[0] == state and "code" in params:
                    result_code.append(params["code"][0])
                    msg = b"<h2>Spotify connected! You can close this tab.</h2>"
                else:
                    msg = b"<h2>Authorization failed.</h2>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(msg)

            def log_message(self, *_args) -> None:
                return

        try:
            try:
                server = http.server.HTTPServer(("127.0.0.1", 8888), CallbackHandler)
            except OSError:
                on_done(False, "Port 8888 is in use")
                return

            server.timeout = 90
            subprocess.Popen(["xdg-open", auth_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            server.handle_request()
            server.server_close()

            if not result_code:
                on_done(False, "Timed out or denied")
                return

            body = urllib.parse.urlencode(
                {
                    "client_id": cid,
                    "grant_type": "authorization_code",
                    "code": result_code[0],
                    "redirect_uri": REDIRECT_URI,
                    "code_verifier": verifier,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "https://accounts.spotify.com/api/token",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                tok = json.loads(resp.read().decode("utf-8"))

            _save_auth(
                {
                    "client_id": cid,
                    "access_token": tok["access_token"],
                    "refresh_token": tok["refresh_token"],
                    "expires_at": time.time() + tok.get("expires_in", 3600),
                }
            )
            on_done(True, "")
        except Exception as exc:
            on_done(False, str(exc)[:40] or "Auth failed")

    threading.Thread(target=_worker, daemon=True).start()


def search_tracks(query: str, limit: int = 5) -> list[tuple[str, str]]:
    """Search for matching tracks and return [(display_label, spotify_uri), ...]."""
    q = query.strip()
    if not q:
        return []

    token = _get_access_token()
    if token:
        try:
            url = "https://api.spotify.com/v1/search?" + urllib.parse.urlencode(
                {"q": q, "type": "track", "limit": limit}
            )
            data = _api_get(url, token)
            results: list[tuple[str, str]] = []
            for item in data.get("tracks", {}).get("items", []):
                name = (item.get("name") or "").strip()
                artists = ", ".join(
                    a.get("name", "") for a in item.get("artists", []) if a.get("name")
                )
                uri = (item.get("uri") or "").strip()
                if name and uri:
                    label = f"{name} — {artists}" if artists else name
                    results.append((label, uri))
            if results:
                return results
        except Exception:
            pass

    try:
        itunes_url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"term": q, "entity": "song", "limit": limit}
        )
        req = urllib.request.Request(itunes_url, headers={"User-Agent": "SpotifyCard/1.0"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        seen: set[str] = set()
        results = []
        for item in data.get("results", []):
            name = (item.get("trackName") or "").strip()
            artist = (item.get("artistName") or "").strip()
            if not name:
                continue
            label = f"{name} — {artist}" if artist else name
            key = label.lower()
            if key in seen:
                continue
            seen.add(key)
            search_term = f"{name} {artist}".strip()
            results.append((label, f"spotify:search:{urllib.parse.quote(search_term)}"))
        if results:
            return results
    except Exception:
        pass

    return [(f'Search "{q}" in Spotify', f"spotify:search:{urllib.parse.quote(q)}")]


def search_and_play(query: str) -> None:
    """Play the top matching track or open Spotify search."""
    results = search_tracks(query, limit=1)
    if results:
        open_uri(results[0][1])


def get_playlists() -> list[tuple[str, str]]:
    """Return a list of (playlist_name, spotify_uri) for the user."""
    playlists: list[tuple[str, str]] = []

    token = _get_access_token()
    if token:
        try:
            url: str | None = "https://api.spotify.com/v1/me/playlists?limit=50"
            while url and len(playlists) < 100:
                data = _api_get(url, token)
                for item in data.get("items", []):
                    name = (item.get("name") or "").strip()
                    uri = (item.get("uri") or "").strip()
                    if name and uri:
                        playlists.append((name, uri))
                url = data.get("next")
            if playlists:
                return playlists
        except Exception:
            pass

    if os.path.isfile(LOCAL_PLAYLISTS_FILE):
        try:
            with open(LOCAL_PLAYLISTS_FILE, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            for item in raw:
                name = str(item.get("name", "")).strip()
                uri = str(item.get("uri", "")).strip()
                if name and uri:
                    playlists.append((name, uri))
        except Exception:
            pass

    return playlists


def get_quick_actions() -> list[tuple[str, str]]:
    """Built-in Spotify shortcuts that work without API auth."""
    return [
        ("Liked Songs", "spotify:collection:tracks"),
        ("Made For You", "spotify:genre:made-for-x-hub"),
        ("Open Spotify App", "spotify:"),
    ]