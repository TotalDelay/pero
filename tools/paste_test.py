#!/usr/bin/env python3
"""Put HTML on the clipboard, paste it into a document at the caret, save, screenshot."""
import os, sys, subprocess, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gdk, Gtk
from pero.app import PeroApp
from pero.ui.pageview import Position
from pero.docx.package import w
sys.path.insert(0, os.path.dirname(__file__))
from smoke import shot

html_path, docx, out, png = sys.argv[1:5]
html = open(html_path, "rb").read()
app = PeroApp("admin.Pero.test3")

def on_activate(a):
    win = a.new_window(docx)
    v = win.view
    def go():
        cb = v.get_clipboard()
        prov = Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_bytes("text/html", GLib.Bytes.new(html)),
            Gdk.ContentProvider.new_for_value("plain fallback")])
        cb.set_content(prov)
        paras = list(v.order)
        v.caret = Position(paras[45], 0); v.anchor = None
        print('formats', cb.get_formats().to_string(), flush=True)
        v.paste()
        print('paste called', flush=True)
        GLib.timeout_add(1500, after)
        return False
    def after():
        print('after', flush=True)
        n = len([t for t in v.doc.body.iter(w("tbl"))])
        print("tables in document:", n, "pages:", len(v.pages))
        v._ensure_caret_visible()
        GLib.timeout_add(600, lambda: (shot(win, png), win._save_to(out), a.quit()) and False)
        return False
    GLib.timeout_add(800, go)
app.connect("activate", on_activate)
app.run([])
td = tempfile.mkdtemp()
r = subprocess.run(["soffice","--headless","--convert-to","pdf","--outdir",td,out],capture_output=True,text=True,timeout=120)
print("libreoffice:", "opened OK" if os.path.exists(os.path.join(td, os.path.basename(out)[:-5]+".pdf")) else "FAILED")
