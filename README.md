<<<<<<< HEAD
# Spotify-Waybar
=======
# Spotify Floating Card Widget

A lightweight, draggable Spotify player card for Linux (Wayland & X11) with separate Python, CSS, and shell files.

## Features

- **Compact pill + hover-to-expand**: Minimizes to a small pill with album thumbnail, song title, and animated equalizer bars; smoothly expands when hovered.
- **Dynamic album-art colors**: Automatically extracts the dominant color from the current song's cover art for the borders, seek bar, equalizer, and active toggles.
- **Full playback controls**: Back (`⏮`), Play/Pause (`▶`/`⏸`), Next (`⏭`), Shuffle (`🔀`), Repeat (`🔁`/`🔂`), and click-to-seek progress bar.
- **Scroll-wheel volume**: Scroll up/down on the widget to adjust Spotify's volume.
- **Live song search (`🔍`)**: Shows matching tracks (`Song — Artist`) so you can pick and play the exact track.
- **Playlist drawer (`•••`)**: Quick access to Liked Songs and Spotify shortcuts, with optional Spotify Web API (OAuth PKCE) sync for all your personal playlists.
- **Drag anywhere**: Click and drag the pill or card header to place it anywhere on screen (position is saved locally in `~/.config/spotify-waybar/position.json`).

## Files

- `widget.py` — GTK3 + `GtkLayerShell` floating card UI (with X11 fallback).
- `widget.css` — Card, pill, seek bar, button, and drawer styling.
- `spotify_backend.py` — `playerctl` metadata/controls, album art caching, track search, and optional Spotify OAuth PKCE.
- `toggle-spotify-waybar.sh` — Toggles the widget open/closed without duplicates.
- `install.sh` — Installs `spotify-waybar` to `~/.local/bin`, creates a desktop entry, and binds `Meta+N` on KDE Plasma.
- `config.jsonc`, `style.css`, `spotify.py`, `search.py` — Standalone Waybar `custom/spotify` module alternative.

## Requirements

- **Python 3**
- **GTK3** & **PyGObject** (`python-gobject` / `python3-gi`)
- **playerctl**
- **gtk-layer-shell** (for Wayland layer-shell anchoring; optional on X11)

Example (Arch Linux):
```bash
sudo pacman -S python python-gobject gtk3 playerctl gtk-layer-shell
```

Example (Ubuntu / Debian):
```bash
sudo apt install python3 python3-gi gir1.2-gtk-3.0 playerctl gir1.2-gtklayershell-0.1
```

## Install & Run

```bash
git clone https://github.com/<your-username>/spotify-waybar.git
cd spotify-waybar
bash install.sh
```

Press **`Meta + N`** (or run `spotify-waybar`) to toggle the widget.

To uninstall:
```bash
bash install.sh --uninstall
```
>>>>>>> 3a5ea14 (Initial commit: Spotify floating card widget)
