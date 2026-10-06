"""Chrome colours from the current Omarchy theme (pages stay white)."""
import os
import tomllib

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

CURRENT_DIR = os.path.expanduser("~/.local/state/omarchy/current")
COLORS_FILE = os.path.join(CURRENT_DIR, "theme", "colors.toml")

FALLBACK = {
    "accent": "#7aa2f7", "selection": "#33467c", "muted": "#565f89",
    "background": "#1a1b26", "dark_background": "#16161e", "lighter_background": "#24283b",
    "foreground": "#c0caf5", "light_foreground": "#a9b1d6", "red": "#f7768e",
}


def load_colors() -> dict:
    c = dict(FALLBACK)
    try:
        with open(COLORS_FILE, "rb") as f:
            c.update(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return c


def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def build_css(c: dict) -> str:
    return f"""
    window.pero {{ background: {c['background']}; color: {c['foreground']}; }}
    .pero headerbar {{ background: {c['dark_background']}; color: {c['foreground']};
        border-bottom: 1px solid {c['lighter_background']}; box-shadow: none; }}
    .pero .toolbar {{ background: {c['dark_background']}; padding: 4px 8px;
        border-bottom: 1px solid {c['lighter_background']}; }}
    .pero button {{ background-image: none; background: transparent; color: {c['foreground']};
        border: 1px solid transparent; border-radius: 6px; padding: 4px 8px; min-height: 24px; }}
    .pero button:hover {{ background: {c['lighter_background']}; }}
    .pero button:checked {{ background: {c['selection']}; border-color: {c['accent']}; }}
    .pero button.suggested {{ background: {c['accent']}; color: {c['background']}; }}
    .pero dropdown > button {{ background: {c['lighter_background']}; }}
    .pero popover > contents {{ background: {c['dark_background']}; color: {c['foreground']};
        border: 1px solid {c['lighter_background']}; }}
    .pero label.dim {{ color: {c['muted']}; }}
    .pero entry {{ background: {c['lighter_background']}; color: {c['foreground']};
        border: 1px solid {c['muted']}; border-radius: 6px; min-height: 24px; }}
    .pero scrollbar slider {{ background: {c['muted']}; }}
    .pero .statusbar {{ background: {c['dark_background']}; padding: 2px 10px;
        border-top: 1px solid {c['lighter_background']}; }}
    """


class Theme:
    def __init__(self):
        self.colors = load_colors()
        self.provider = Gtk.CssProvider()
        self.provider.load_from_string(build_css(self.colors))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.listeners = []
        try:
            self.monitor = Gio.File.new_for_path(CURRENT_DIR).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self.monitor.connect("changed", self._changed)
        except Exception:  # noqa: BLE001
            self.monitor = None

    def _changed(self, *_):
        self.colors = load_colors()
        self.provider.load_from_string(build_css(self.colors))
        for cb in self.listeners:
            cb()
