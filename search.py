#!/usr/bin/env python3
"""Floating GTK3 search bar that opens Spotify search results."""

from __future__ import annotations

import subprocess
import sys
import urllib.parse

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

CSS = b"""
window {
    background-color: #18181b;
    border: 1px solid #1db954;
    border-radius: 12px;
}
entry {
    background-color: #27272a;
    color: #f4f4f5;
    border: 1px solid #3f3f46;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 14px;
    caret-color: #1db954;
}
entry:focus {
    border-color: #1db954;
}
label {
    color: #1db954;
    font-weight: bold;
    font-size: 13px;
}
"""


class SpotifySearchWindow(Gtk.Window):
    """Minimal floating search popup for Spotify."""

    def __init__(self) -> None:
        super().__init__(title="Search Spotify")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_resizable(False)
        self.set_default_size(380, -1)
        self.move(10, 68)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        header = Gtk.Label(label="Search Spotify (Enter to open, Esc to close)")
        header.set_xalign(0.0)
        box.pack_start(header, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Song, artist, or album...")
        self.entry.connect("activate", self.on_activate)
        box.pack_start(self.entry, False, False, 0)

        self.add(box)
        self.connect("key-press-event", self.on_key_press)
        self.connect("destroy", Gtk.main_quit)

    def on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False

    def on_activate(self, _entry: Gtk.Entry) -> None:
        query = self.entry.get_text().strip()
        if query:
            uri = f"spotify:search:{urllib.parse.quote(query)}"
            subprocess.Popen(
                ["xdg-open", uri],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        self.destroy()


def main() -> int:
    win = SpotifySearchWindow()
    win.show_all()
    win.entry.grab_focus()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
