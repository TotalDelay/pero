"""Main window: header bar, formatting toolbar, page view, status bar."""
from __future__ import annotations

import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from ..docx.document import Document  # noqa: E402
from ..docx.package import W, w  # noqa: E402
from .pageview import PageView  # noqa: E402

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class Window(Gtk.ApplicationWindow):
    def __init__(self, app, theme, path: str | None = None):
        super().__init__(application=app, title="Pero")
        self.theme = theme
        self.add_css_class("pero")
        self.set_default_size(1100, 900)
        self._updating = False

        self.view = PageView(theme)
        self.view.connect("caret-moved", self._sync_toolbar)
        self.view.connect("document-changed", self._on_changed)
        self.view.connect("pages-changed", self._sync_status)

        self._build_header()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self._build_toolbar())
        self.scrolled = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        self.scrolled.set_child(self.view)
        self.view.scrolled = self.scrolled
        self.scrolled.get_vadjustment().connect("value-changed", self._sync_status)
        box.append(self.scrolled)
        box.append(self._build_status())
        self.set_child(box)

        self._add_actions()
        if path:
            self.open_path(path)
        else:
            self.set_document(Document(), None)
        GLib.idle_add(self._initial_zoom)
        self.connect("close-request", self._on_close)

    # -- chrome -----------------------------------------------------------------------

    def _btn(self, icon, tooltip, action=None, cb=None, label=None):
        b = Gtk.Button()
        if label:
            b.set_label(label)
        else:
            b.set_icon_name(icon)
        b.set_tooltip_text(tooltip)
        if action:
            b.set_action_name(action)
        if cb:
            b.connect("clicked", cb)
        return b

    def _build_header(self):
        hb = Gtk.HeaderBar()
        self.set_titlebar(hb)
        hb.pack_start(self._btn("document-new-symbolic", "New (Ctrl+N)", "win.new"))
        hb.pack_start(self._btn("document-open-symbolic", "Open (Ctrl+O)", "win.open"))
        save = self._btn("document-save-symbolic", "Save (Ctrl+S)", "win.save")
        hb.pack_start(save)
        hb.pack_start(self._btn("document-save-as-symbolic", "Save as (Ctrl+Shift+S)", "win.save-as"))
        self.title_label = Gtk.Label(label="Pero")
        self.title_label.add_css_class("title")
        hb.set_title_widget(self.title_label)
        hb.pack_end(self._btn("zoom-in-symbolic", "Zoom in (Ctrl++)", cb=lambda *_: self.view.set_zoom(self.view.zoom * 1.1)))
        self.zoom_label = Gtk.Label(label="100%")
        self.zoom_label.add_css_class("dim")
        zb = Gtk.Button(child=self.zoom_label)
        zb.set_tooltip_text("Fit page width")
        zb.connect("clicked", lambda *_: self.view.fit_width())
        hb.pack_end(zb)
        hb.pack_end(self._btn("zoom-out-symbolic", "Zoom out (Ctrl+-)", cb=lambda *_: self.view.set_zoom(self.view.zoom / 1.1)))
        hb.pack_end(self._btn("edit-undo-symbolic", "Undo (Ctrl+Z)", "win.undo"))
        hb.pack_end(self._btn("edit-redo-symbolic", "Redo (Ctrl+Y)", "win.redo"))

    def _build_toolbar(self):
        bar = Gtk.Box(spacing=6)
        bar.add_css_class("toolbar")
        # paragraph style
        self.style_model = Gtk.StringList()
        self.style_ids: list[str | None] = []
        self.style_drop = Gtk.DropDown(model=self.style_model)
        self.style_drop.set_tooltip_text("Paragraph style")
        self.style_drop.connect("notify::selected", self._on_style_selected)
        bar.append(self.style_drop)
        # font + size (display + size entry)
        self.font_label = Gtk.Label(label="")
        self.font_label.add_css_class("dim")
        self.font_label.set_width_chars(16)
        self.font_label.set_xalign(0)
        bar.append(self.font_label)
        self.size_entry = Gtk.Entry()
        self.size_entry.set_width_chars(4)
        self.size_entry.set_tooltip_text("Font size (pt), Enter to apply")
        self.size_entry.connect("activate", self._on_size)
        bar.append(self.size_entry)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.bold = Gtk.ToggleButton(icon_name="format-text-bold-symbolic")
        self.italic = Gtk.ToggleButton(icon_name="format-text-italic-symbolic")
        self.underline = Gtk.ToggleButton(icon_name="format-text-underline-symbolic")
        for b, prop, tip in ((self.bold, "bold", "Bold (Ctrl+B)"), (self.italic, "italic", "Italic (Ctrl+I)"),
                             (self.underline, "underline", "Underline (Ctrl+U)")):
            b.set_tooltip_text(tip)
            b.connect("toggled", self._on_format_toggle, prop)
            bar.append(b)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.align_buttons = {}
        for al, icon, tip in (("left", "format-justify-left-symbolic", "Align left"),
                              ("center", "format-justify-center-symbolic", "Center"),
                              ("right", "format-justify-right-symbolic", "Align right"),
                              ("both", "format-justify-fill-symbolic", "Justify")):
            b = Gtk.ToggleButton(icon_name=icon)
            b.set_tooltip_text(tip)
            b.connect("toggled", self._on_align, al)
            self.align_buttons[al] = b
            bar.append(b)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        bar.append(self._btn("insert-page-break", "Page break (Ctrl+Enter)", cb=lambda *_: self._page_break(), label="Page break"))
        spacer = Gtk.Box(hexpand=True)
        bar.append(spacer)
        return bar

    def _build_status(self):
        box = Gtk.Box(spacing=12)
        box.add_css_class("statusbar")
        self.page_label = Gtk.Label(label="")
        self.page_label.add_css_class("dim")
        box.append(self.page_label)
        self.info_label = Gtk.Label(label="")
        self.info_label.add_css_class("dim")
        self.info_label.set_hexpand(True)
        self.info_label.set_xalign(1.0)
        box.append(self.info_label)
        return box

    def _add_actions(self):
        for name, cb, accel in (
            ("new", lambda *_: self.get_application().new_window(None), "<Control>n"),
            ("open", lambda *_: self.open_dialog(), "<Control>o"),
            ("save", lambda *_: self.save(), "<Control>s"),
            ("save-as", lambda *_: self.save_as(), "<Control><Shift>s"),
            ("undo", lambda *_: self.view.undo(), None),
            ("redo", lambda *_: self.view.redo(), None),
            ("close", lambda *_: self.close(), "<Control>w"),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            if accel:
                self.get_application().set_accels_for_action(f"win.{name}", [accel])

    def _initial_zoom(self):
        self.view.fit_width()
        self.view.grab_focus()
        return False

    # -- document ----------------------------------------------------------------------

    def set_document(self, doc: Document, path: str | None):
        self.doc = doc
        self.path = path
        self.view.set_document(doc)
        self._fill_styles()
        self._update_title()
        self._sync_toolbar()
        self._sync_status()

    def open_path(self, path: str):
        try:
            doc = Document(path)
        except Exception as e:  # noqa: BLE001
            self._error(f"Could not open {os.path.basename(path)}", str(e))
            return
        self.set_document(doc, path)

    def _update_title(self):
        name = os.path.basename(self.path) if self.path else "Untitled"
        star = " •" if self.doc.dirty else ""
        self.title_label.set_text(f"{name}{star}")
        self.set_title(f"{name}{star} - Pero")

    def _on_changed(self, *_):
        self._update_title()
        self._sync_status()

    def open_dialog(self):
        dlg = Gtk.FileDialog()
        f = Gtk.FileFilter()
        f.set_name("Word documents")
        f.add_pattern("*.docx")
        f.add_mime_type(DOCX_MIME)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(f)
        dlg.set_filters(filters)
        if self.path:
            dlg.set_initial_folder(Gio.File.new_for_path(os.path.dirname(self.path)))

        def done(d, res):
            try:
                gf = d.open_finish(res)
            except GLib.Error:
                return
            path = gf.get_path()
            if self.path is None and not self.doc.dirty:
                self.open_path(path)
            else:
                self.get_application().new_window(path)
        dlg.open(self, None, done)

    def save(self):
        if self.path is None:
            self.save_as()
            return
        self._save_to(self.path)

    def save_as(self):
        dlg = Gtk.FileDialog()
        if self.path:
            dlg.set_initial_file(Gio.File.new_for_path(self.path))
        else:
            dlg.set_initial_name("Untitled.docx")

        def done(d, res):
            try:
                gf = d.save_finish(res)
            except GLib.Error:
                return
            path = gf.get_path()
            if not path.lower().endswith(".docx"):
                path += ".docx"
            self._save_to(path)
        dlg.save(self, None, done)

    def _save_to(self, path):
        try:
            self.doc.save(path)
        except Exception as e:  # noqa: BLE001
            self._error("Could not save", str(e))
            return
        self.path = path
        self._update_title()
        self.info_label.set_text(f"Saved {os.path.basename(path)}")

    def _on_close(self, *_):
        if not self.doc.dirty:
            return False
        dlg = Gtk.AlertDialog()
        dlg.set_message("Save changes?")
        dlg.set_detail(f"{os.path.basename(self.path) if self.path else 'Untitled'} has unsaved changes.")
        dlg.set_buttons(["Discard", "Cancel", "Save"])
        dlg.set_default_button(2)
        dlg.set_cancel_button(1)

        def done(d, res):
            try:
                i = d.choose_finish(res)
            except GLib.Error:
                return
            if i == 0:
                self.doc.dirty = False
                self.close()
            elif i == 2:
                if self.path:
                    self._save_to(self.path)
                    self.close()
                else:
                    self.save_as()
        dlg.choose(self, None, done)
        return True

    def _error(self, msg, detail):
        dlg = Gtk.AlertDialog()
        dlg.set_message(msg)
        dlg.set_detail(detail)
        dlg.show(self)

    # -- toolbar sync -------------------------------------------------------------------

    def _fill_styles(self):
        self._updating = True
        while self.style_model.get_n_items():
            self.style_model.remove(0)
        self.style_ids = []
        styles = self.doc.styles
        items = []
        for sid, st in styles.by_id.items():
            if st.get(W + "type") != "paragraph":
                continue
            name = st.find(w("name"))
            nm = name.get(W + "val") if name is not None else sid
            q = st.find(w("qFormat")) is not None or sid == styles.default_para
            hidden = st.find(w("semiHidden")) is not None
            if hidden and not q:
                continue
            items.append((0 if sid == styles.default_para else (1 if q else 2), nm.lower(), nm, sid))
        items.sort()
        for _, _, nm, sid in items:
            self.style_model.append(nm[:1].upper() + nm[1:])
            self.style_ids.append(sid)
        self._updating = False

    def _sync_toolbar(self, *_):
        v = self.view
        if v.caret is None or self.doc is None:
            return
        self._updating = True
        try:
            pp, prp = self.doc.styles.resolve_paragraph(v.caret.elem)
            pt = v.editor.para_text(v.caret.elem)
            rp = pt.rpr_at(v.caret.index) or prp
            self.font_label.set_text(rp.font)
            self.size_entry.set_text(("%g" % rp.size))
            self.bold.set_active(rp.bold)
            self.italic.set_active(rp.italic)
            self.underline.set_active(bool(rp.underline))
            for al, b in self.align_buttons.items():
                b.set_active(pp.align == al)
            sid = pp.style_id
            if sid in self.style_ids:
                self.style_drop.set_selected(self.style_ids.index(sid))
            elif self.style_ids:
                self.style_drop.set_selected(0)
        finally:
            self._updating = False

    def _sync_status(self, *_):
        v = self.view
        if not v.pages:
            return
        cur = v.current_page()
        self.page_label.set_text(f"Page {cur + 1} of {len(v.pages)}")
        self.zoom_label.set_text(f"{int(round(v.zoom * 100))}%")
        if hasattr(v, "layout_time"):
            self.info_label.set_text(f"layout {v.layout_time * 1000:.0f} ms")

    # -- toolbar actions -----------------------------------------------------------------

    def _on_format_toggle(self, btn, prop):
        if self._updating:
            return
        self.view.toggle_format(prop)
        self.view.grab_focus()

    def _on_align(self, btn, al):
        if self._updating or not btn.get_active():
            return
        self.view.apply_para(lambda p: self.view.editor.set_alignment(p, al))
        self.view.grab_focus()

    def _on_style_selected(self, *_):
        if self._updating:
            return
        i = self.style_drop.get_selected()
        if i < 0 or i >= len(self.style_ids):
            return
        sid = self.style_ids[i]
        default = self.doc.styles.default_para
        self.view.apply_para(lambda p: self.view.editor.set_style(p, None if sid == default else sid))
        self.view.grab_focus()

    def _on_size(self, entry):
        try:
            size = float(entry.get_text().replace(",", "."))
        except ValueError:
            return
        half = str(int(round(size * 2)))
        self.view.apply_run_prop("sz", {"val": half})
        self.view.apply_run_prop("szCs", {"val": half})
        self.view.grab_focus()

    def _page_break(self):
        v = self.view
        if v.caret is None:
            return
        v._push_undo()
        v._delete_selection()
        c = v.caret
        v.editor.insert_break(c.elem, c.index, "page")
        from .pageview import Position
        v.caret = Position(c.elem, c.index + 1)
        v._after_edit([c.elem])
        v.grab_focus()
