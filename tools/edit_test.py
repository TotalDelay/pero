#!/usr/bin/env python3
"""Scripted editing session: exercises the PageView editing paths on a real
document, saves, and verifies the saved file re-opens and re-lays out."""
import os, sys, shutil, subprocess, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk
from pero.app import PeroApp
from pero.ui.pageview import Position
from pero.docx.document import Document
from pero.layout.engine import Engine

src, out = sys.argv[1], sys.argv[2]
app = PeroApp("admin.Pero.test2")
log = []

def check(cond, msg):
    log.append(("ok " if cond else "FAIL") + " " + msg)

def run(win):
    v = win.view
    paras = list(v.order)
    p = paras[40]
    n0 = len(v.pages)
    v.caret = Position(p, 0); v.anchor = None
    v._on_commit(None, "Prvi red. ")
    check(v.editor.para_text(p).text.startswith("Prvi red. "), "insert at start")
    v._enter()
    q = v.caret.elem
    check(q is not p and v.caret.index == 0 and v.editor.para_text(p).text == "Prvi red. ", "enter splits paragraph")
    v._backspace()
    check(v.caret.elem is p and v.caret.index == 10, "backspace merges back")
    v._on_commit(None, "čšž")
    t = v.editor.para_text(p).text
    check(t[10:13] == "čšž", "unicode typing")
    v.anchor = Position(p, 0); v.caret = Position(p, 4)
    v.toggle_format("bold")
    rp = v.editor.para_text(p).rpr_at(1)
    check(rp.bold, "bold on selection")
    check(v.editor.para_text(p).rpr_at(6).bold is False, "bold not leaked")
    v.anchor = Position(p, 0); v.caret = Position(p, 13)
    v._delete(False)
    check(v.editor.para_text(p).text.startswith("Izjavljujem"), "delete selection")
    v.undo(); v.undo(); v.undo()
    check(v.editor.para_text(list(v.order)[40]).text.startswith("Prvi red. "), "undo x3")
    # cross-paragraph selection delete
    paras = list(v.order)
    a, b = paras[41], paras[42]
    v.anchor = Position(a, 5); v.caret = Position(b, 3)
    ta, tb = v.editor.para_text(a).text, v.editor.para_text(b).text
    v._delete(False)
    check(v.editor.para_text(a).text == ta[:5] + tb[3:], "cross-paragraph delete merges")
    # paste with newlines
    v.caret = Position(a, 2); v.anchor = None
    v.insert_text("X\nY\nZ")
    paras = list(v.order)
    check(v.editor.para_text(paras[41]).text.endswith("X") and v.editor.para_text(paras[42]).text == "Y", "paste newlines")
    # tab + page break
    v._on_key(None, 0xff09, 0, 0)  # Tab
    check("\t" in v.editor.para_text(v.caret.elem).text, "tab inserted")
    # move around
    for name in ("Left","Right","Up","Down","Home","End"):
        v._move(name, False)
    check(v.caret is not None, "moves")
    # style
    win.style_drop.set_selected(win.style_ids.index("Heading1") if "Heading1" in win.style_ids else 1)
    check(v.doc.styles.resolve_paragraph(v.caret.elem)[0].style_id in win.style_ids, "style applied")
    check(len(v.pages) >= n0, "pages after edits: %d" % len(v.pages))
    win._save_to(out)
    check(os.path.exists(out), "saved")

def on_activate(a):
    win = a.new_window(src)
    def go():
        try:
            run(win)
        except Exception as e:
            import traceback; traceback.print_exc()
            log.append("FAIL exception " + repr(e))
        a.quit(); return False
    GLib.timeout_add(800, go)
app.connect("activate", on_activate)
app.run([])
print("\n".join(log))
d = Document(out); pages = Engine(d).layout(); print("reopened:", len(pages), "pages")
if shutil.which("soffice"):
    td = tempfile.mkdtemp()
    r = subprocess.run(["soffice","--headless","--convert-to","pdf","--outdir",td,out],capture_output=True,text=True,timeout=120)
    print("libreoffice:", "opened OK" if os.path.exists(os.path.join(td, os.path.basename(out)[:-5]+".pdf")) else "FAILED " + r.stderr[-300:])
