#!/usr/bin/env python3
"""Floating top-left Spotify card widget with smooth hover animation, search, and playlists."""

from __future__ import annotations

import atexit
import ctypes
import math
import os
import sys
import threading
import time

try:
    import setproctitle

    setproctitle.setproctitle("spotify-waybar")
except Exception:
    try:
        ctypes.CDLL("libc.so.6").prctl(15, b"spotify-waybar", 0, 0, 0)  # PR_SET_NAME = 15
    except Exception:
        pass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell

    HAS_LAYER_SHELL = GtkLayerShell.is_supported()
except (ImportError, ValueError):
    GtkLayerShell = None
    HAS_LAYER_SHELL = False

import spotify_backend as backend  # noqa: E402

CARD_WIDTH = 340
ART_HEIGHT = 112
MINI_ART_SIZE = 26
CORNER_RADIUS = 16
EXPAND_ANIM_MS = 240
DRAWER_ANIM_MS = 280
CSS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "widget.css")
PID_FILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "spotify-waybar.pid")


def _write_pid_file() -> None:
    try:
        with open(PID_FILE, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass


def _remove_pid_file() -> None:
    try:
        if os.path.isfile(PID_FILE):
            with open(PID_FILE, "r", encoding="utf-8") as fh:
                if fh.read().strip() == str(os.getpid()):
                    os.remove(PID_FILE)
    except OSError:
        pass


def draw_rounded_top_rect(ctx, width: float, height: float, radius: float) -> None:
    """Trace a rectangle with rounded top-left and top-right corners."""
    ctx.new_sub_path()
    ctx.arc(width - radius, radius, radius, -math.pi / 2, 0)
    ctx.line_to(width, height)
    ctx.line_to(0, height)
    ctx.arc(radius, radius, radius, math.pi, 3 * math.pi / 2)
    ctx.close_path()


class SpotifyCardWindow(Gtk.Window):
    """Top-left floating Spotify player card with smooth reveal, search, and playlists."""

    def __init__(self) -> None:
        super().__init__(title="Spotify Card")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)

        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        self._pos_x, self._pos_y = backend.load_position(14, 14)

        if HAS_LAYER_SHELL and GtkLayerShell is not None:
            GtkLayerShell.init_for_window(self)
            GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, self._pos_y)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, self._pos_x)
            self._set_keyboard_exclusive(False)
        else:
            self.set_keep_above(True)
            self.move(self._pos_x, self._pos_y)

        self._load_css()
        self._accent_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            self._accent_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
        )
        self._apply_accent_color(29, 185, 84)

        self._last_art_url = ""
        self._pixbuf: GdkPixbuf.Pixbuf | None = None
        self._mini_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._loaded_art_url = ""
        self._accent_rgb = (29, 185, 84)
        self._is_playing = False
        self._track_pos_sec = 0.0
        self._track_length_sec = 0.0
        self._last_tick_mono = time.monotonic()
        self._sync_ticks = 0
        self._seeking = False
        self._loop_mode = "None"
        self._eq_phase = 0.0
        self._eq_timer_id = 0
        self._progress_timer_id = 0
        self._volume_osd_timer_id: int | None = None
        self._search_open = False
        self._playlists_open = False
        self._expanded = False
        self._collapse_timer_id: int | None = None
        self._search_timer_id: int | None = None
        self._search_seq = 0
        self._dragging = False
        self._drag_press_x = 0.0
        self._drag_press_y = 0.0
        self._drag_cur_x = 0.0
        self._drag_cur_y = 0.0
        self._drag_flush_id: int | None = None
        self._fetching = False

        self.event_box = Gtk.EventBox()
        self.event_box.add_events(
            Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.SCROLL_MASK
        )
        self.event_box.connect("leave-notify-event", self._on_pointer_leave)
        self.event_box.connect("button-press-event", self._on_drag_start)
        self.event_box.connect("motion-notify-event", self._on_drag_motion)
        self.event_box.connect("button-release-event", self._on_drag_end)
        self.event_box.connect("scroll-event", self._on_scroll_volume)
        self.add(self.event_box)

        self.view_stack = Gtk.Stack()
        self.view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.view_stack.set_transition_duration(EXPAND_ANIM_MS)
        self.view_stack.set_homogeneous(False)
        self.event_box.add(self.view_stack)

        # Minimized pill (shown when pointer is away)
        self.mini_event_box = Gtk.EventBox()
        self.mini_event_box.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK)
        self.mini_event_box.connect("enter-notify-event", self._on_pointer_enter)

        self.mini_pill = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mini_pill.get_style_context().add_class("mini-pill")
        self.mini_pill.set_halign(Gtk.Align.START)
        self.mini_pill.set_valign(Gtk.Align.START)
        self.mini_event_box.add(self.mini_pill)

        self.mini_art = Gtk.DrawingArea()
        self.mini_art.set_size_request(MINI_ART_SIZE, MINI_ART_SIZE)
        self.mini_art.connect("draw", self._on_draw_mini_art)
        self.mini_pill.pack_start(self.mini_art, False, False, 0)

        self.mini_status = Gtk.Image.new_from_icon_name(
            "audio-x-generic-symbolic", Gtk.IconSize.MENU
        )
        self.mini_status.get_style_context().add_class("mini-status")
        self.mini_pill.pack_start(self.mini_status, False, False, 0)

        self.mini_title = Gtk.Label(label="Spotify Offline")
        self.mini_title.get_style_context().add_class("mini-title")
        self.mini_title.set_max_width_chars(22)
        self.mini_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.mini_pill.pack_start(self.mini_title, False, False, 0)

        self.eq_area = Gtk.DrawingArea()
        self.eq_area.set_size_request(16, 14)
        self.eq_area.connect("draw", self._on_draw_eq)
        self.mini_pill.pack_start(self.eq_area, False, False, 0)

        self.view_stack.add_named(self.mini_event_box, "mini")

        # Expanded full card
        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.card.get_style_context().add_class("card")
        self.card.set_size_request(CARD_WIDTH, -1)
        self.view_stack.add_named(self.card, "card")
        self.view_stack.set_visible_child_name("mini")

        # Top artwork + metadata overlay
        self.overlay = Gtk.Overlay()
        self.overlay.set_size_request(CARD_WIDTH, ART_HEIGHT)

        self.art_area = Gtk.DrawingArea()
        self.art_area.set_size_request(CARD_WIDTH, ART_HEIGHT)
        self.art_area.connect("draw", self._on_draw_art)
        self.overlay.add(self.art_area)

        overlay_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        overlay_box.get_style_context().add_class("art-overlay")
        overlay_box.set_size_request(CARD_WIDTH, ART_HEIGHT)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.meta_top = Gtk.Label(label="Spotify")
        self.meta_top.get_style_context().add_class("meta-top")
        self.meta_top.set_xalign(0.0)
        self.meta_top.set_ellipsize(Pango.EllipsizeMode.END)
        top_row.pack_start(self.meta_top, True, True, 0)

        # Dedicated volume OSD pill (top-right of artwork)
        self.volume_osd_revealer = Gtk.Revealer()
        self.volume_osd_revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        self.volume_osd_revealer.set_transition_duration(150)
        self.volume_osd_revealer.set_reveal_child(False)

        vol_osd_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        vol_osd_box.get_style_context().add_class("volume-osd")
        self.volume_osd_icon = Gtk.Image.new_from_icon_name(
            "audio-volume-high-symbolic", Gtk.IconSize.MENU
        )
        self.volume_osd_label = Gtk.Label(label="100%")
        vol_osd_box.pack_start(self.volume_osd_icon, False, False, 0)
        vol_osd_box.pack_start(self.volume_osd_label, False, False, 0)
        self.volume_osd_revealer.add(vol_osd_box)
        top_row.pack_end(self.volume_osd_revealer, False, False, 0)

        overlay_box.pack_start(top_row, False, False, 0)

        spacer = Gtk.Box()
        overlay_box.pack_start(spacer, True, True, 0)

        bottom_info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)

        self.artist_label = Gtk.Label(label="")
        self.artist_label.get_style_context().add_class("artist-label")
        self.artist_label.set_xalign(0.0)
        self.artist_label.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.pack_start(self.artist_label, False, False, 0)

        self.title_label = Gtk.Label(label="Spotify Offline")
        self.title_label.get_style_context().add_class("title-label")
        self.title_label.set_xalign(0.0)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        text_col.pack_start(self.title_label, False, False, 0)

        bottom_info.pack_start(text_col, True, True, 0)

        self.time_label = Gtk.Label(label="")
        self.time_label.get_style_context().add_class("time-label")
        self.time_label.set_valign(Gtk.Align.END)
        bottom_info.pack_end(self.time_label, False, False, 0)

        overlay_box.pack_start(bottom_info, False, False, 0)
        self.overlay.add_overlay(overlay_box)
        self.card.pack_start(self.overlay, False, False, 0)

        # Interactive seek bar
        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.005)
        self.seek_scale.get_style_context().add_class("seek-bar")
        self.seek_scale.set_draw_value(False)
        self.seek_scale.set_can_focus(False)
        self.seek_scale.connect("button-press-event", self._on_seek_press)
        self.seek_scale.connect("button-release-event", self._on_seek_release)
        self.card.pack_start(self.seek_scale, False, False, 0)

        # Bottom controls bar (GTK symbolic icons)
        self.controls_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.controls_bar.get_style_context().add_class("controls-bar")

        left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        more_btn = self._make_button("open-menu-symbolic", "Select playlist", self._on_toggle_playlists)
        self.shuffle_btn = self._make_button(
            "media-playlist-shuffle-symbolic", "Toggle shuffle", self._on_toggle_shuffle
        )
        self.shuffle_btn.get_style_context().add_class("ctrl-btn-dim")
        left_box.pack_start(more_btn, False, False, 0)
        left_box.pack_start(self.shuffle_btn, False, False, 0)
        self.controls_bar.pack_start(left_box, False, False, 0)

        center_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        center_box.set_halign(Gtk.Align.CENTER)
        prev_btn = self._make_button(
            "media-skip-backward-symbolic", "Previous track", lambda _b: backend.send_command("previous")
        )
        self.play_btn = self._make_button(
            "media-playback-start-symbolic",
            "Play / Pause",
            self._on_play_pause_clicked,
            icon_size=Gtk.IconSize.LARGE_TOOLBAR,
        )
        self.play_btn.get_style_context().add_class("ctrl-btn-play")
        next_btn = self._make_button(
            "media-skip-forward-symbolic", "Next track", lambda _b: backend.send_command("next")
        )

        center_box.pack_start(prev_btn, False, False, 0)
        center_box.pack_start(self.play_btn, False, False, 0)
        center_box.pack_start(next_btn, False, False, 0)
        self.controls_bar.set_center_widget(center_box)

        right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.loop_btn = self._make_button(
            "media-playlist-repeat-symbolic", "Cycle repeat", self._on_cycle_loop
        )
        self.loop_btn.get_style_context().add_class("ctrl-btn-dim")
        search_btn = self._make_button(
            "system-search-symbolic", "Search and play song", self._on_toggle_search
        )
        right_box.pack_start(self.loop_btn, False, False, 0)
        right_box.pack_start(search_btn, False, False, 0)
        self.controls_bar.pack_end(right_box, False, False, 0)

        self.card.pack_start(self.controls_bar, False, False, 0)

        # Inline search drawer
        self.search_revealer = Gtk.Revealer()
        self.search_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.search_revealer.set_transition_duration(DRAWER_ANIM_MS)
        self.search_revealer.set_reveal_child(False)

        self.search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.search_box.get_style_context().add_class("search-box")
        self.search_entry = Gtk.Entry()
        self.search_entry.get_style_context().add_class("search-entry")
        self.search_entry.set_placeholder_text("Type song or artist…")
        self.search_entry.connect("changed", self._on_search_changed)
        self.search_entry.connect("activate", self._on_search_submit)
        self.search_entry.connect("key-press-event", self._on_drawer_key)
        self.search_box.pack_start(self.search_entry, False, False, 0)

        self.search_results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.search_box.pack_start(self.search_results_box, False, False, 0)

        self.search_revealer.add(self.search_box)
        self.card.pack_start(self.search_revealer, False, False, 0)

        # Playlist drawer (triggered by menu button)
        self.playlist_revealer = Gtk.Revealer()
        self.playlist_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.playlist_revealer.set_transition_duration(DRAWER_ANIM_MS)
        self.playlist_revealer.set_reveal_child(False)

        self.playlist_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.playlist_box.get_style_context().add_class("playlist-box")
        self.playlist_revealer.add(self.playlist_box)
        self.card.pack_start(self.playlist_revealer, False, False, 0)

        self.connect("destroy", Gtk.main_quit)
        self.show_all()
        self.resize(1, 1)

        self._refresh_state()
        backend.start_follow_listener(lambda: GLib.idle_add(self._refresh_state))

    def _load_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_path(CSS_PATH)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _extract_accent_color(self, pixbuf: GdkPixbuf.Pixbuf) -> tuple[int, int, int]:
        """Pick a vibrant accent color from the album artwork."""
        sample = pixbuf.scale_simple(16, 16, GdkPixbuf.InterpType.BILINEAR)
        if sample is None:
            return 29, 185, 84
        pixels = sample.get_pixels()
        n_channels = sample.get_n_channels()
        best_score = -1.0
        best_rgb = (29, 185, 84)

        for i in range(0, len(pixels) - (n_channels - 1), n_channels):
            r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
            hi = max(r, g, b)
            lo = min(r, g, b)
            if hi < 60:
                continue
            sat = (hi - lo) / max(1, hi)
            score = sat * 2.0 + (hi / 255.0)
            if score > best_score:
                best_score = score
                best_rgb = (r, g, b)

        r, g, b = best_rgb
        hi = max(r, g, b)
        if 0 < hi < 150:
            factor = 150.0 / hi
            r = min(255, int(r * factor))
            g = min(255, int(g * factor))
            b = min(255, int(b * factor))
        return r, g, b

    def _apply_accent_color(self, r: int, g: int, b: int) -> None:
        self._accent_rgb = (r, g, b)
        css = f"""
        .mini-pill {{
            border-color: rgba({r}, {g}, {b}, 0.80);
        }}
        .mini-status {{
            color: rgb({r}, {g}, {b});
        }}
        .card {{
            border-color: rgba({r}, {g}, {b}, 0.50);
        }}
        scale.seek-bar highlight {{
            background-color: rgb({r}, {g}, {b});
        }}
        .ctrl-btn-active {{
            color: rgb({r}, {g}, {b});
        }}
        .search-entry {{
            border-color: rgba({r}, {g}, {b}, 0.80);
            caret-color: rgb({r}, {g}, {b});
        }}
        .playlist-btn:hover,
        .search-result-btn:hover {{
            background-color: rgba({r}, {g}, {b}, 0.22);
            color: rgb({r}, {g}, {b});
        }}
        .connect-btn {{
            background-color: rgb({r}, {g}, {b});
        }}
        """.encode("utf-8")
        self._accent_provider.load_from_data(css)

    def _make_button(
        self,
        icon_name: str,
        tooltip: str,
        handler,
        icon_size: Gtk.IconSize = Gtk.IconSize.MENU,
    ) -> Gtk.Button:
        btn = Gtk.Button()
        btn.set_image(Gtk.Image.new_from_icon_name(icon_name, icon_size))
        btn.get_style_context().add_class("ctrl-btn")
        btn.set_tooltip_text(tooltip)
        btn.set_can_focus(False)
        btn.connect("clicked", handler)
        return btn

    def _set_button_icon(
        self,
        btn: Gtk.Button,
        icon_name: str,
        icon_size: Gtk.IconSize = Gtk.IconSize.MENU,
    ) -> None:
        img = btn.get_image()
        if isinstance(img, Gtk.Image):
            img.set_from_icon_name(icon_name, icon_size)

    def _set_keyboard_exclusive(self, exclusive: bool) -> None:
        if HAS_LAYER_SHELL and GtkLayerShell is not None:
            mode = (
                GtkLayerShell.KeyboardMode.EXCLUSIVE
                if exclusive
                else GtkLayerShell.KeyboardMode.NONE
            )
            GtkLayerShell.set_keyboard_mode(self, mode)

    def _update_controls_bar_style(self) -> None:
        ctx = self.controls_bar.get_style_context()
        if self._search_open or self._playlists_open:
            ctx.remove_class("controls-bar")
            ctx.add_class("controls-bar-search-open")
        else:
            ctx.remove_class("controls-bar-search-open")
            ctx.add_class("controls-bar")

    def _cancel_collapse_timer(self) -> None:
        if self._collapse_timer_id is not None:
            GLib.source_remove(self._collapse_timer_id)
            self._collapse_timer_id = None

    def _ensure_eq_timer(self) -> None:
        if self._is_playing and not self._expanded:
            if not self._eq_timer_id:
                self._eq_timer_id = GLib.timeout_add(150, self._tick_equalizer)
        elif self._eq_timer_id:
            GLib.source_remove(self._eq_timer_id)
            self._eq_timer_id = 0

    def _ensure_progress_timer(self) -> None:
        if self._is_playing:
            if not self._progress_timer_id:
                self._last_tick_mono = time.monotonic()
                self._sync_ticks = 0
                self._progress_timer_id = GLib.timeout_add(1000, self._tick_progress)
        elif self._progress_timer_id:
            GLib.source_remove(self._progress_timer_id)
            self._progress_timer_id = 0

    def _tick_progress(self) -> bool:
        if not self._is_playing:
            self._progress_timer_id = 0
            return False

        now = time.monotonic()
        dt = max(0.0, now - self._last_tick_mono)
        self._last_tick_mono = now

        if not self._seeking and self._track_length_sec > 0:
            self._track_pos_sec = min(self._track_length_sec, self._track_pos_sec + dt)
            self.seek_scale.set_value(max(0.0, min(1.0, self._track_pos_sec / self._track_length_sec)))
            rem = max(0, int(self._track_length_sec - self._track_pos_sec))
            mins, secs = divmod(rem, 60)
            self.time_label.set_text(f"-{mins}:{secs:02d}")

        self._sync_ticks += 1
        if self._sync_ticks >= 15:
            self._sync_ticks = 0
            self._refresh_state()

        return True

    def _set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        if expanded:
            self.view_stack.set_visible_child_name("card")
        else:
            self.view_stack.set_visible_child_name("mini")
            GLib.timeout_add(EXPAND_ANIM_MS + 30, self._shrink_window_if_collapsed)
        self._ensure_eq_timer()

    def _shrink_window_if_collapsed(self) -> bool:
        if not self._expanded:
            self.resize(1, 1)
        return False

    def _on_pointer_enter(self, _widget: Gtk.Widget, _event: Gdk.EventCrossing) -> bool:
        self._cancel_collapse_timer()
        self._set_expanded(True)
        return False

    def _on_pointer_leave(self, _widget: Gtk.Widget, event: Gdk.EventCrossing) -> bool:
        if (
            event.detail == Gdk.NotifyType.INFERIOR
            or self._search_open
            or self._playlists_open
            or self._dragging
        ):
            return False
        self._cancel_collapse_timer()
        self._collapse_timer_id = GLib.timeout_add(300, self._collapse_after_delay)
        return False

    def _collapse_after_delay(self) -> bool:
        self._collapse_timer_id = None
        if not self._search_open and not self._playlists_open and not self._dragging:
            self._set_expanded(False)
        return False

    def _get_screen_bounds(self) -> tuple[int, int]:
        display = Gdk.Display.get_default()
        monitor = None
        if display is not None:
            monitor = display.get_monitor_at_point(self._pos_x, self._pos_y)
            if monitor is None:
                monitor = display.get_primary_monitor()
            if monitor is None and display.get_n_monitors() > 0:
                monitor = display.get_monitor(0)
        if monitor is not None:
            geom = monitor.get_geometry()
            return max(400, geom.width), max(300, geom.height)
        return 1920, 1080

    def _on_drag_start(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button != 1:
            return False
        self._dragging = True
        self._drag_press_x = event.x
        self._drag_press_y = event.y
        self._drag_cur_x = event.x
        self._drag_cur_y = event.y
        gdk_win = self.get_window()
        if gdk_win is not None:
            gdk_win.set_cursor(
                Gdk.Cursor.new_for_display(gdk_win.get_display(), Gdk.CursorType.FLEUR)
            )
        if self._drag_flush_id is None:
            self._drag_flush_id = self.add_tick_callback(self._on_drag_tick)
        return True

    def _on_drag_motion(self, _widget: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        if not self._dragging:
            return False
        self._drag_cur_x = event.x
        self._drag_cur_y = event.y
        return True

    def _on_drag_tick(self, _widget: Gtk.Widget, _frame_clock: Gdk.FrameClock) -> bool:
        if not self._dragging:
            self._drag_flush_id = None
            return GLib.SOURCE_REMOVE

        dx = int(round(self._drag_cur_x - self._drag_press_x))
        dy = int(round(self._drag_cur_y - self._drag_press_y))
        if dx == 0 and dy == 0:
            return GLib.SOURCE_CONTINUE

        max_w, max_h = self._get_screen_bounds()
        self._pos_x = max(0, min(max_w - 100, self._pos_x + dx))
        self._pos_y = max(0, min(max_h - 60, self._pos_y + dy))

        self._drag_cur_x = self._drag_press_x
        self._drag_cur_y = self._drag_press_y

        if HAS_LAYER_SHELL and GtkLayerShell is not None:
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, self._pos_x)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, self._pos_y)
        else:
            self.move(self._pos_x, self._pos_y)

        return GLib.SOURCE_CONTINUE

    def _on_drag_end(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button != 1 or not self._dragging:
            return False
        self._dragging = False
        if self._drag_flush_id is not None:
            self.remove_tick_callback(self._drag_flush_id)
            self._drag_flush_id = None
        gdk_win = self.get_window()
        if gdk_win is not None:
            gdk_win.set_cursor(None)
        backend.save_position(self._pos_x, self._pos_y)
        return True

    def _on_draw_eq(self, _widget: Gtk.DrawingArea, ctx) -> bool:
        r, g, b = self._accent_rgb
        ctx.set_source_rgb(r / 255.0, g / 255.0, b / 255.0)
        heights = (
            [
                4 + int(5 * (0.5 + 0.5 * math.sin(self._eq_phase + i * 1.4)))
                for i in range(3)
            ]
            if self._is_playing
            else [3, 3, 3]
        )
        for i, h in enumerate(heights):
            x = i * 5
            y = 14 - h
            ctx.rectangle(x, y, 3, h)
            ctx.fill()
        return False

    def _tick_equalizer(self) -> bool:
        if not self._is_playing or self._expanded:
            self._eq_timer_id = 0
            return False
        self._eq_phase += 0.55
        self.eq_area.queue_draw()
        return True

    def _on_seek_press(self, _widget: Gtk.Widget, _event: Gdk.EventButton) -> bool:
        self._seeking = True
        return False

    def _on_seek_release(self, _widget: Gtk.Widget, _event: Gdk.EventButton) -> bool:
        self._seeking = False
        if self._track_length_sec > 0:
            target = self.seek_scale.get_value() * self._track_length_sec
            self._track_pos_sec = target
            self._last_tick_mono = time.monotonic()
            backend.seek_to(target)
        return False

    def _on_scroll_volume(self, _widget: Gtk.Widget, event: Gdk.EventScroll) -> bool:
        if event.direction == Gdk.ScrollDirection.UP:
            delta = 0.05
        elif event.direction == Gdk.ScrollDirection.DOWN:
            delta = -0.05
        elif event.direction == Gdk.ScrollDirection.SMOOTH:
            delta = -0.05 if event.delta_y > 0 else 0.05
        else:
            return False

        def _worker() -> None:
            pct = backend.adjust_volume(delta)
            if pct is not None:
                GLib.idle_add(self._show_volume_osd, pct)

        threading.Thread(target=_worker, daemon=True).start()
        return True

    def _show_volume_osd(self, pct: int) -> bool:
        icon_name = (
            "audio-volume-muted-symbolic"
            if pct == 0
            else "audio-volume-low-symbolic"
            if pct < 35
            else "audio-volume-medium-symbolic"
            if pct < 70
            else "audio-volume-high-symbolic"
        )
        self.volume_osd_icon.set_from_icon_name(icon_name, Gtk.IconSize.MENU)
        self.volume_osd_label.set_text(f"{pct}%")
        self.volume_osd_revealer.set_reveal_child(True)

        if self._volume_osd_timer_id is not None:
            GLib.source_remove(self._volume_osd_timer_id)
        self._volume_osd_timer_id = GLib.timeout_add(1200, self._hide_volume_osd)
        return False

    def _hide_volume_osd(self) -> bool:
        self._volume_osd_timer_id = None
        self.volume_osd_revealer.set_reveal_child(False)
        return False

    def _on_play_pause_clicked(self, _btn: Gtk.Button) -> None:
        self._is_playing = not self._is_playing
        self._set_button_icon(
            self.play_btn,
            "media-playback-pause-symbolic" if self._is_playing else "media-playback-start-symbolic",
            Gtk.IconSize.LARGE_TOOLBAR,
        )
        self.mini_status.set_from_icon_name(
            "media-playback-start-symbolic" if self._is_playing else "media-playback-pause-symbolic",
            Gtk.IconSize.MENU,
        )
        self._ensure_eq_timer()
        self._ensure_progress_timer()
        backend.send_command("play-pause")

    def _on_toggle_shuffle(self, _btn: Gtk.Button) -> None:
        backend.toggle_shuffle()
        GLib.timeout_add(120, self._refresh_state_once)

    def _on_cycle_loop(self, _btn: Gtk.Button) -> None:
        backend.cycle_loop(self._loop_mode)
        GLib.timeout_add(120, self._refresh_state_once)

    def _refresh_state_once(self) -> bool:
        self._refresh_state()
        return False

    def _on_draw_mini_art(self, widget: Gtk.DrawingArea, ctx) -> bool:
        size = min(widget.get_allocated_width(), widget.get_allocated_height())
        radius = size / 2.0

        ctx.save()
        ctx.arc(radius, radius, radius, 0, 2 * math.pi)
        ctx.clip()

        if self._mini_pixbuf is not None:
            Gdk.cairo_set_source_pixbuf(ctx, self._mini_pixbuf, 0, 0)
            ctx.paint()
        else:
            r, g, b = self._accent_rgb
            ctx.set_source_rgb(r / 255.0, g / 255.0, b / 255.0)
            ctx.paint()

        ctx.restore()
        return False

    def _on_draw_art(self, widget: Gtk.DrawingArea, ctx) -> bool:
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()

        ctx.save()
        draw_rounded_top_rect(ctx, width, height, CORNER_RADIUS)
        ctx.clip()

        if self._pixbuf is not None:
            Gdk.cairo_set_source_pixbuf(ctx, self._pixbuf, 0, 0)
            ctx.paint()
        else:
            import cairo

            pat = cairo.LinearGradient(0, 0, width, height)
            pat.add_color_stop_rgb(0.0, 0.13, 0.17, 0.20)
            pat.add_color_stop_rgb(1.0, 0.08, 0.10, 0.12)
            ctx.set_source(pat)
            ctx.paint()

        ctx.restore()
        return False

    def _on_toggle_search(self, _btn: Gtk.Button) -> None:
        if self._playlists_open:
            self._close_playlists()
        self._search_open = not self._search_open
        self._update_controls_bar_style()
        if self._search_open:
            self._cancel_collapse_timer()
            self._set_expanded(True)
            self._set_keyboard_exclusive(True)
            self.search_revealer.set_reveal_child(True)
            self.search_entry.grab_focus()
        else:
            self._close_search()

    def _close_search(self) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
            self._search_timer_id = None
        self._search_seq += 1
        self._search_open = False
        self._update_controls_bar_style()
        self.search_revealer.set_reveal_child(False)
        self.search_entry.set_text("")
        self._clear_search_results()
        if not self._playlists_open:
            self._set_keyboard_exclusive(False)

    def _clear_search_results(self) -> None:
        for child in self.search_results_box.get_children():
            self.search_results_box.remove(child)
            child.destroy()

    def _on_drawer_key(self, _entry: Gtk.Entry, event: Gdk.EventKey) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self._close_search()
            self._close_playlists()
            return True
        return False

    def _on_search_changed(self, _entry: Gtk.Entry) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
            self._search_timer_id = None
        query = self.search_entry.get_text().strip()
        if not query:
            self._search_seq += 1
            self._clear_search_results()
            return
        self._search_timer_id = GLib.timeout_add(350, self._run_search, query)

    def _on_search_submit(self, _entry: Gtk.Entry) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
            self._search_timer_id = None
        query = self.search_entry.get_text().strip()
        if query:
            self._run_search(query)

    def _run_search(self, query: str) -> bool:
        self._search_timer_id = None
        self._search_seq += 1
        seq = self._search_seq

        self._clear_search_results()
        searching = Gtk.Label(label="Searching…")
        searching.get_style_context().add_class("playlist-hint")
        searching.set_xalign(0.0)
        self.search_results_box.pack_start(searching, False, False, 0)
        self.search_results_box.show_all()

        def _worker() -> None:
            results = backend.search_tracks(query, limit=5)
            GLib.idle_add(self._render_search_results, seq, results)

        threading.Thread(target=_worker, daemon=True).start()
        return False

    def _render_search_results(self, seq: int, results: list[tuple[str, str]]) -> bool:
        if seq != self._search_seq or not self._search_open:
            return False
        self._clear_search_results()
        for label, uri in results:
            btn = Gtk.Button(label=label)
            btn.get_style_context().add_class("search-result-btn")
            btn.get_child().set_xalign(0.0)
            btn.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            btn.set_can_focus(False)
            btn.connect("clicked", self._on_search_result_clicked, uri)
            self.search_results_box.pack_start(btn, False, False, 0)
        self.search_results_box.show_all()
        return False

    def _on_search_result_clicked(self, _btn: Gtk.Button, uri: str) -> None:
        backend.open_uri(uri)
        self._close_search()

    def _on_toggle_playlists(self, _btn: Gtk.Button) -> None:
        if self._search_open:
            self._close_search()
        self._playlists_open = not self._playlists_open
        self._update_controls_bar_style()
        if self._playlists_open:
            self._cancel_collapse_timer()
            self._set_expanded(True)
            self._populate_playlists()
            self.playlist_revealer.set_reveal_child(True)
        else:
            self._close_playlists()

    def _close_playlists(self) -> None:
        self._playlists_open = False
        self._update_controls_bar_style()
        self.playlist_revealer.set_reveal_child(False)
        if not self._search_open:
            self._set_keyboard_exclusive(False)

    def _clear_playlist_box(self) -> None:
        for child in self.playlist_box.get_children():
            self.playlist_box.remove(child)
            child.destroy()

    def _populate_playlists(self) -> None:
        self._clear_playlist_box()
        loading = Gtk.Label(label="Loading playlists…")
        loading.get_style_context().add_class("playlist-hint")
        loading.set_xalign(0.0)
        self.playlist_box.pack_start(loading, False, False, 0)
        self.playlist_box.show_all()

        def _load() -> None:
            items = backend.get_playlists()
            GLib.idle_add(self._render_playlists, items)

        threading.Thread(target=_load, daemon=True).start()

    def _render_playlists(self, items: list[tuple[str, str]]) -> bool:
        self._clear_playlist_box()
        self._set_keyboard_exclusive(False)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_max_content_height(180)
        scroll.set_propagate_natural_height(True)

        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        combined = items if items else backend.get_quick_actions()
        if items:
            combined = [("Liked Songs", "spotify:collection:tracks")] + items

        for name, uri in combined:
            btn = Gtk.Button(label=name)
            btn.get_style_context().add_class("playlist-btn")
            btn.get_child().set_xalign(0.0)
            btn.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            btn.set_can_focus(False)
            btn.connect("clicked", self._on_playlist_clicked, uri)
            list_box.pack_start(btn, False, False, 0)

        scroll.add(list_box)
        self.playlist_box.pack_start(scroll, True, True, 0)

        if not backend.has_api_auth():
            setup_btn = Gtk.Button(label="＋ Sync All My Playlists (API)")
            setup_btn.get_style_context().add_class("connect-btn")
            setup_btn.connect("clicked", self._on_show_api_setup)
            self.playlist_box.pack_start(setup_btn, False, False, 0)

        self.playlist_box.show_all()
        return False

    def _on_show_api_setup(self, _btn: Gtk.Button) -> None:
        self._clear_playlist_box()
        self._set_keyboard_exclusive(True)

        hint = Gtk.Label(
            label="Paste Spotify Client ID (redirect URI:\nhttp://127.0.0.1:8888/callback):"
        )
        hint.get_style_context().add_class("playlist-hint")
        hint.set_xalign(0.0)
        hint.set_line_wrap(True)
        self.playlist_box.pack_start(hint, False, False, 0)

        cid_entry = Gtk.Entry()
        cid_entry.get_style_context().add_class("search-entry")
        cid_entry.set_placeholder_text("Paste Spotify Client ID…")
        cid_entry.connect("key-press-event", self._on_drawer_key)
        self.playlist_box.pack_start(cid_entry, False, False, 0)

        connect_btn = Gtk.Button(label="Connect Spotify Playlists")
        connect_btn.get_style_context().add_class("connect-btn")
        connect_btn.connect("clicked", self._on_connect_clicked, cid_entry)
        self.playlist_box.pack_start(connect_btn, False, False, 0)

        self.playlist_box.show_all()
        cid_entry.grab_focus()

    def _on_playlist_clicked(self, _btn: Gtk.Button, uri: str) -> None:
        backend.open_uri(uri)
        self._close_playlists()

    def _on_connect_clicked(self, btn: Gtk.Button, entry: Gtk.Entry) -> None:
        cid = entry.get_text().strip()
        if not cid:
            return
        btn.set_label("Waiting for browser login…")
        btn.set_sensitive(False)

        def _done(ok: bool, err: str) -> None:
            def _ui() -> bool:
                if ok:
                    self._populate_playlists()
                else:
                    btn.set_label(f"{err} — retry" if err else "Failed — try again")
                    btn.set_sensitive(True)
                return False

            GLib.idle_add(_ui)

        backend.start_pkce_auth(cid, _done)

    def _refresh_state(self) -> bool:
        if self._fetching or self._dragging:
            return False
        self._fetching = True
        art_url = self._last_art_url

        def _worker() -> None:
            try:
                state, new_url = backend.fetch_state(art_url)
                GLib.idle_add(self._apply_state, state, new_url)
            except Exception:
                GLib.idle_add(self._clear_fetching)

        threading.Thread(target=_worker, daemon=True).start()
        return False

    def _clear_fetching(self) -> bool:
        self._fetching = False
        return False

    def _apply_state(self, state: backend.TrackState, new_url: str) -> bool:
        self._fetching = False
        self._last_art_url = new_url

        if state.status == "stopped":
            self._is_playing = False
            self._track_pos_sec = 0.0
            self._track_length_sec = 0.0
            self._loop_mode = "None"
            self.mini_status.set_from_icon_name(
                "audio-x-generic-symbolic", Gtk.IconSize.MENU
            )
            self.mini_title.set_text("Spotify Offline")
            self.meta_top.set_text("Spotify")
            self.artist_label.set_text("Open Spotify to play music")
            self.title_label.set_text("Spotify Offline")
            self.time_label.set_text("")
            self._set_button_icon(
                self.play_btn, "media-playback-start-symbolic", Gtk.IconSize.LARGE_TOOLBAR
            )
            self.shuffle_btn.get_style_context().remove_class("ctrl-btn-active")
            self.shuffle_btn.get_style_context().add_class("ctrl-btn-dim")
            self.loop_btn.get_style_context().remove_class("ctrl-btn-active")
            self.loop_btn.get_style_context().add_class("ctrl-btn-dim")
            self._set_button_icon(self.loop_btn, "media-playlist-repeat-symbolic")
            if not self._seeking:
                self.seek_scale.set_value(0.0)
            if self._pixbuf is not None or self._loaded_art_url:
                self._pixbuf = None
                self._mini_pixbuf = None
                self._loaded_art_url = ""
                self._apply_accent_color(29, 185, 84)
                self.art_area.queue_draw()
                self.mini_art.queue_draw()
                self.eq_area.queue_draw()
        else:
            self._is_playing = state.status == "playing"
            self._track_pos_sec = state.position_sec
            self._track_length_sec = state.length_sec
            self._last_tick_mono = time.monotonic()
            self._loop_mode = state.loop
            self.mini_status.set_from_icon_name(
                "media-playback-start-symbolic"
                if self._is_playing
                else "media-playback-pause-symbolic",
                Gtk.IconSize.MENU,
            )
            self.mini_title.set_text(state.title)
            self.meta_top.set_text(state.album or "Spotify")
            self.artist_label.set_text(state.artist)
            self.title_label.set_text(state.title)
            self.time_label.set_text(state.remaining_text)
            self._set_button_icon(
                self.play_btn,
                "media-playback-pause-symbolic"
                if self._is_playing
                else "media-playback-start-symbolic",
                Gtk.IconSize.LARGE_TOOLBAR,
            )
            if not self._seeking:
                self.seek_scale.set_value(state.progress)

            shuf_ctx = self.shuffle_btn.get_style_context()
            shuf_ctx.remove_class("ctrl-btn-active" if not state.shuffle else "ctrl-btn-dim")
            shuf_ctx.add_class("ctrl-btn-active" if state.shuffle else "ctrl-btn-dim")

            loop_ctx = self.loop_btn.get_style_context()
            loop_active = state.loop in ("Playlist", "Track")
            loop_ctx.remove_class("ctrl-btn-active" if not loop_active else "ctrl-btn-dim")
            loop_ctx.add_class("ctrl-btn-active" if loop_active else "ctrl-btn-dim")
            self._set_button_icon(
                self.loop_btn,
                "media-playlist-repeat-song-symbolic"
                if state.loop == "Track"
                else "media-playlist-repeat-symbolic",
            )

            if state.art_path and state.art_url != self._loaded_art_url:
                try:
                    raw = GdkPixbuf.Pixbuf.new_from_file(state.art_path)
                    pw, ph = raw.get_width(), raw.get_height()
                    scale = max(CARD_WIDTH / pw, ART_HEIGHT / ph)
                    sw = max(CARD_WIDTH, int(round(pw * scale)))
                    sh = max(ART_HEIGHT, int(round(ph * scale)))
                    scaled = raw.scale_simple(sw, sh, GdkPixbuf.InterpType.BILINEAR)
                    if scaled is not None:
                        ox = max(0, (sw - CARD_WIDTH) // 2)
                        oy = max(0, (sh - ART_HEIGHT) // 2)
                        self._pixbuf = scaled.new_subpixbuf(ox, oy, CARD_WIDTH, ART_HEIGHT)
                    else:
                        self._pixbuf = raw

                    self._mini_pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        state.art_path, MINI_ART_SIZE, MINI_ART_SIZE, True
                    )
                    self._loaded_art_url = state.art_url
                    r, g, b = self._extract_accent_color(raw)
                    self._apply_accent_color(r, g, b)
                    self.art_area.queue_draw()
                    self.mini_art.queue_draw()
                except Exception:
                    pass

        self._ensure_eq_timer()
        self._ensure_progress_timer()
        return False


def main() -> int:
    _write_pid_file()
    atexit.register(_remove_pid_file)
    SpotifyCardWindow()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())