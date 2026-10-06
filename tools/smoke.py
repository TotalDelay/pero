#!/usr/bin/env python3
"""Open a window with a document, drive some edits, take screenshots.

  smoke.py file.docx out.png
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Gdk  # noqa: E402

from pero.app import PeroApp  # noqa: E402
from pero.ui.pageview import Position  # noqa: E402


def shot(widget, path):
    import cairo
    paintable = Gtk.WidgetPaintable.new(widget)
    snap = Gtk.Snapshot()
    w, h = widget.get_width(), widget.get_height()
    paintable.snapshot(snap, w, h)
    node = snap.to_node()
    if node is None:
        print("no render node")
        return
    renderer = widget.get_native().get_renderer()
    from gi.repository import Graphene
    rect = Graphene.Rect().init(0, 0, w, h)
    tex = renderer.render_texture(node, rect)
    tex.save_to_png(path)
    print("saved", path)


def main():
    path, out = sys.argv[1], sys.argv[2]
    app = PeroApp("admin.Pero.test")
    steps = []

    def on_activate(a):
        win = a.new_window(path)
        v = win.view

        def step1():
            v.scroll_to_page(5)
            first = [p for p in v.order][40]
            v.caret = Position(first, 0)
            v.anchor = None
            v._on_commit(None, "Umetnuto: ")
            v.toggle_format("bold") if False else None
            v._ensure_caret_visible()
            return False

        def step2():
            shot(win, out)
            print("pages", len(v.pages), "layout ms", round(v.layout_time * 1000))
            a.quit()
            return False
        GLib.timeout_add(1200, step1)
        GLib.timeout_add(2400, step2)
    app.connect("activate", on_activate)
    app.run([])


if __name__ == "__main__":
    main()
