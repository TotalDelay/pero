import os
import sys

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

from .ui.theme import Theme  # noqa: E402
from .ui.window import Window  # noqa: E402


class PeroApp(Gtk.Application):
    def __init__(self, app_id="admin.Pero"):
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.theme = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.theme = Theme()

    def do_activate(self):
        if not self.get_windows():
            self.new_window(None)
        else:
            self.get_windows()[0].present()

    def do_open(self, files, n, hint):
        for f in files:
            self.new_window(f.get_path())

    def new_window(self, path):
        win = Window(self, self.theme, path)
        win.present()
        return win


def main():
    app = PeroApp()
    return app.run(sys.argv)
