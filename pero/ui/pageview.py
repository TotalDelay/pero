"""The page canvas: draws pages, owns the caret and selection, turns keys
and clicks into editing operations."""
from __future__ import annotations

import time

import cairo
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from ..docx.package import W, w  # noqa: E402
from ..edit import Editor  # noqa: E402
from ..layout.engine import Engine, PlacedLine  # noqa: E402
from ..layout.render import Renderer  # noqa: E402
from .theme import hex_to_rgb  # noqa: E402

PX_PER_PT = 96.0 / 72.0
PAGE_GAP = 18.0  # px at zoom 1
MARGIN = 24.0


class Position:
    __slots__ = ("elem", "index")

    def __init__(self, elem, index):
        self.elem = elem
        self.index = index

    def __eq__(self, other):
        return isinstance(other, Position) and other.elem is self.elem and other.index == self.index

    def copy(self):
        return Position(self.elem, self.index)


class PageView(Gtk.DrawingArea):
    __gsignals__ = {
        "caret-moved": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "document-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "pages-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, theme):
        super().__init__()
        self.theme = theme
        self.doc = None
        self.editor = None
        self.pages = []
        self.renderer = None
        self.zoom = 1.0
        self.caret: Position | None = None
        self.anchor: Position | None = None  # selection anchor
        self.caret_visible = True
        self.pref_x = None  # remembered x for up/down
        self.undo_stack: list[bytes] = []
        self.redo_stack: list[bytes] = []
        self._last_edit_kind = None
        self._last_edit_time = 0.0
        self.order: dict = {}
        self.read_only = False
        self.scrolled: Gtk.ScrolledWindow | None = None

        self.set_focusable(True)
        self.set_can_focus(True)
        self.set_draw_func(self._draw)

        self.im = Gtk.IMMulticontext()
        self.im.set_client_widget(self)
        self.im.connect("commit", self._on_commit)
        keys = Gtk.EventControllerKey()
        keys.set_im_context(self.im)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("pressed", self._on_press)
        self.add_controller(click)
        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-update", self._on_drag)
        self.add_controller(drag)
        scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_: self.im.focus_in())
        focus.connect("leave", lambda *_: self.im.focus_out())
        self.add_controller(focus)
        GLib.timeout_add(530, self._blink)

    # -- document ---------------------------------------------------------------------

    def set_document(self, doc):
        self.doc = doc
        self.editor = Editor(doc)
        self.renderer = Renderer(doc)
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.caret = None
        self.anchor = None
        self.relayout()
        first = self._first_editable_line()
        if first is not None:
            self.caret = Position(first.elem, 0)
        self.queue_draw()
        self.emit("caret-moved")

    def relayout(self):
        t0 = time.time()
        self.pages = Engine(self.doc).layout()
        self.layout_time = time.time() - t0
        self.order = {p: i for i, p in enumerate(self.doc.body.iter(w("p")))}
        self._update_size()
        self.emit("pages-changed")
        self.queue_draw()

    def _update_size(self):
        z = self.zoom * PX_PER_PT
        width = max((p.w for p in self.pages), default=595) * z + 2 * MARGIN
        y = MARGIN
        self.page_pos = []
        for p in self.pages:
            self.page_pos.append(y)
            y += p.h * z + PAGE_GAP
        self.set_content_width(int(width))
        self.set_content_height(int(y + MARGIN))

    def set_zoom(self, zoom: float, keep_center=True):
        zoom = max(0.25, min(4.0, zoom))
        if abs(zoom - self.zoom) < 1e-6:
            return
        old = self.zoom
        frac = None
        if self.scrolled is not None:
            v = self.scrolled.get_vadjustment()
            frac = (v.get_value() + v.get_page_size() / 2) / max(1.0, v.get_upper())
        self.zoom = zoom
        self._update_size()
        if frac is not None:
            def restore():
                v = self.scrolled.get_vadjustment()
                v.set_value(max(0.0, frac * v.get_upper() - v.get_page_size() / 2))
                return False
            GLib.idle_add(restore)
        self.queue_draw()
        self.emit("pages-changed")

    def fit_width(self):
        if self.scrolled is None or not self.pages:
            return
        avail = self.scrolled.get_width() - 2 * MARGIN - 12
        if avail < 100:
            return
        pw = max(p.w for p in self.pages) * PX_PER_PT
        self.set_zoom(avail / pw)

    # -- geometry -------------------------------------------------------------------------

    def page_origin(self, page_index):
        z = self.zoom * PX_PER_PT
        p = self.pages[page_index]
        width = self.get_width()
        x = max(MARGIN, (width - p.w * z) / 2)
        return x, self.page_pos[page_index], z

    def page_at(self, px, py):
        z = self.zoom * PX_PER_PT
        for i, p in enumerate(self.pages):
            x0, y0, _ = self.page_origin(i)
            if y0 - PAGE_GAP / 2 <= py < y0 + p.h * z + PAGE_GAP / 2:
                return i, (px - x0) / z, (py - y0) / z
        if self.pages:
            if py < self.page_pos[0]:
                x0, y0, _ = self.page_origin(0)
                return 0, (px - x0) / z, 0.0
            i = len(self.pages) - 1
            x0, y0, _ = self.page_origin(i)
            return i, (px - x0) / z, self.pages[i].h
        return None

    def visible_page_range(self):
        if self.scrolled is None:
            return 0, len(self.pages)
        v = self.scrolled.get_vadjustment()
        top, bottom = v.get_value(), v.get_value() + v.get_page_size()
        z = self.zoom * PX_PER_PT
        first = last = None
        for i, p in enumerate(self.pages):
            y0 = self.page_pos[i]
            if y0 + p.h * z >= top and y0 <= bottom:
                if first is None:
                    first = i
                last = i
        return (first or 0), (last + 1 if last is not None else 0)

    def current_page(self) -> int:
        if self.scrolled is None or not self.pages:
            return 0
        v = self.scrolled.get_vadjustment()
        mid = v.get_value() + v.get_page_size() / 3
        z = self.zoom * PX_PER_PT
        for i, p in enumerate(self.pages):
            if self.page_pos[i] + p.h * z + PAGE_GAP / 2 >= mid:
                return i
        return len(self.pages) - 1

    def scroll_to_page(self, index):
        if self.scrolled is None or not self.pages:
            return
        index = max(0, min(index, len(self.pages) - 1))
        v = self.scrolled.get_vadjustment()
        v.set_value(self.page_pos[index] - MARGIN)

    # -- lines / hit testing ----------------------------------------------------------------

    def _editable_lines(self):
        for p in self.pages:
            for ln in p.lines:
                if ln.editable:
                    yield p, ln

    def _first_editable_line(self):
        for _p, ln in self._editable_lines():
            return ln
        return None

    def line_for(self, pos: Position):
        """(page, PlacedLine) holding the caret position."""
        best = None
        for p in self.pages:
            for ln in p.lines:
                if ln.elem is not pos.elem or not ln.editable:
                    continue
                idx = pos.index + ln.pl.prefix_len
                l = ln.line
                if l.start <= idx < l.end:
                    return p, ln
                if idx == l.end:
                    best = (p, ln)
                    # a line ending at idx: caret goes on the next line if
                    # one starts here (soft wrap), else stays
                    if ln.line.index == len(ln.pl.lines) - 1:
                        return p, ln
                    txt = ln.pl.text
                    if l.end > l.start and txt[l.end - 1] in "\n":
                        continue
        return best

    def caret_geometry(self):
        if self.caret is None:
            return None
        hit = self.line_for(self.caret)
        if hit is None:
            return None
        page, ln = hit
        pl = ln.pl
        idx = self.caret.index + pl.prefix_len
        b = pl.char_to_byte(min(idx, len(pl.text)))
        pos = pl.layout.index_to_pos(b)
        x = ln.col_x + pl.layout_x + pos.x / Pango.SCALE
        # index_to_pos gives the glyph position; for the end of a line use the line end
        if idx >= ln.line.end and idx > ln.line.start and ln.line.index == len(pl.lines) - 1:
            pass
        return page.index, x, ln.y, ln.line.height

    def hit_test(self, page_index, x, y) -> Position | None:
        page = self.pages[page_index]
        lines = [ln for ln in page.lines if ln.editable]
        if not lines:
            return None
        # nearest line vertically
        best = None
        best_d = None
        for ln in lines:
            if ln.y <= y < ln.y + ln.line.height:
                d = 0.0
            else:
                d = min(abs(y - ln.y), abs(y - (ln.y + ln.line.height)))
            if best_d is None or d < best_d - 1e-6 or (abs(d - best_d) < 1e-6 and abs(x - ln.x) < abs(x - best.x)):
                best, best_d = ln, d
        # among lines at the same height (table cells), pick by x
        same = [ln for ln in lines if abs(ln.y - best.y) < 0.5 and ln.line.height == best.line.height]
        if len(same) > 1:
            def dx(ln):
                if ln.x <= x <= ln.x + max(ln.line.width, 1.0):
                    return 0.0
                return min(abs(x - ln.x), abs(x - (ln.x + ln.line.width)))
            best = min(same, key=dx)
        idx = best.pl.index_for_x(best.line, x - best.col_x)
        # do not land after a trailing newline / at the end of a wrapped line
        # beyond its last char (Pango reports end index = next line start)
        idx = max(0, idx - best.pl.prefix_len)
        return Position(best.elem, min(idx, self._len(best.elem)))

    def _len(self, elem):
        return self.editor.length(elem)

    # -- drawing ----------------------------------------------------------------------------

    def _draw(self, area, cr: cairo.Context, width, height):
        c = self.theme.colors
        cr.set_source_rgb(*hex_to_rgb(c["background"]))
        cr.paint()
        if not self.pages:
            return
        first, last = self.visible_page_range()
        sel = self._selection_rects()
        caret = self.caret_geometry() if self.caret_visible and self.has_focus() else None
        for i in range(first, last):
            page = self.pages[i]
            x0, y0, z = self.page_origin(i)
            cr.save()
            # shadow
            cr.set_source_rgba(0, 0, 0, 0.35)
            cr.rectangle(x0 + 3, y0 + 3, page.w * z, page.h * z)
            cr.fill()
            cr.translate(x0, y0)
            cr.scale(z, z)
            cr.rectangle(0, 0, page.w, page.h)
            cr.clip()
            crt = None
            if caret is not None and caret[0] == i:
                crt = (caret[1], caret[2], caret[3])
            self.renderer.draw_page(cr, page, selection=sel.get(i), caret=crt)
            cr.restore()

    def _selection_rects(self) -> dict:
        out: dict = {}
        rng = self.selection_range()
        if rng is None:
            return out
        (e1, i1), (e2, i2) = rng
        o1, o2 = self.order.get(e1, -1), self.order.get(e2, -1)
        for page in self.pages:
            for ln in page.lines:
                if not ln.editable:
                    continue
                o = self.order.get(ln.elem)
                if o is None or o < o1 or o > o2:
                    continue
                pl = ln.pl
                a = ln.line.start
                b = ln.line.end
                if ln.elem is e1:
                    a = max(a, i1 + pl.prefix_len)
                if ln.elem is e2:
                    b = min(b, i2 + pl.prefix_len)
                if b < a:
                    continue
                if a == b and not (o1 < o < o2 or (ln.elem is e1 and ln.elem is not e2) or (ln.elem is e2 and ln.elem is not e1)):
                    continue
                xa = pl.layout.index_to_pos(pl.char_to_byte(a)).x / Pango.SCALE
                if b >= ln.line.end and (o < o2 or ln.elem is not e2):
                    xb = ln.line.x - pl.layout_x + ln.line.width + 4.0
                else:
                    xb = pl.layout.index_to_pos(pl.char_to_byte(b)).x / Pango.SCALE
                x1 = ln.col_x + pl.layout_x + min(xa, xb)
                x2 = ln.col_x + pl.layout_x + max(xa, xb)
                if x2 - x1 < 1.0:
                    x2 = x1 + 2.0
                out.setdefault(page.index, []).append((x1, ln.y, x2 - x1, ln.line.height))
        return out

    def _blink(self):
        if self.caret is not None and self.has_focus():
            self.caret_visible = not self.caret_visible
            self._redraw_caret()
        return True

    def _redraw_caret(self):
        self.queue_draw()

    def _show_caret(self):
        self.caret_visible = True
        self.queue_draw()

    # -- selection ----------------------------------------------------------------------

    def selection_range(self):
        if self.caret is None or self.anchor is None or self.anchor == self.caret:
            return None
        a, b = self.anchor, self.caret
        if self._before(b, a):
            a, b = b, a
        return (a.elem, a.index), (b.elem, b.index)

    def _before(self, a: Position, b: Position) -> bool:
        oa, ob = self.order.get(a.elem, 0), self.order.get(b.elem, 0)
        return (oa, a.index) < (ob, b.index)

    def select_all(self):
        paras = [p for p in self.doc.body.iter(w("p")) if p in self.order]
        if not paras:
            return
        self.anchor = Position(paras[0], 0)
        self.caret = Position(paras[-1], self._len(paras[-1]))
        self.queue_draw()
        self.emit("caret-moved")

    def selected_text(self) -> str:
        rng = self.selection_range()
        if rng is None:
            return ""
        (e1, i1), (e2, i2) = rng
        o1, o2 = self.order[e1], self.order[e2]
        parts = []
        for p, o in self.order.items():
            if o < o1 or o > o2:
                continue
            t = self.editor.para_text(p).text
            a = i1 if p is e1 else 0
            b = i2 if p is e2 else len(t)
            parts.append(t[a:b])
        return "\n".join(parts)

    # -- editing -----------------------------------------------------------------------

    def _push_undo(self, kind: str | None = None):
        now = time.time()
        if kind is not None and kind == self._last_edit_kind and now - self._last_edit_time < 1.0:
            self._last_edit_time = now
            return
        self.undo_stack.append(self.editor.snapshot())
        if len(self.undo_stack) > 200:
            del self.undo_stack[0]
        self.redo_stack.clear()
        self._last_edit_kind = kind
        self._last_edit_time = now

    def _after_edit(self, elems=()):
        for e in elems:
            self._invalidate(e)
        self.relayout()
        self._show_caret()
        self.emit("document-changed")
        self.emit("caret-moved")
        self._ensure_caret_visible()

    def _invalidate(self, elem):
        cache = self.doc.layout_cache
        for k in [k for k in cache if k[0] is elem]:
            del cache[k]

    def _delete_selection(self) -> bool:
        rng = self.selection_range()
        if rng is None:
            return False
        (e1, i1), (e2, i2) = rng
        if e1 is e2:
            self.editor.delete_range(e1, i1, i2)
            self._invalidate(e1)
        else:
            o1, o2 = self.order[e1], self.order[e2]
            between = [p for p, o in self.order.items() if o1 < o < o2]
            self.editor.delete_range(e1, i1, self._len(e1))
            self.editor.delete_range(e2, 0, i2)
            for p in between:
                parent = p.getparent()
                # keep table structure: do not remove the only paragraph of a cell
                if parent is not None and parent.tag == w("tc") and len(parent.findall(w("p"))) == 1:
                    self.editor.delete_range(p, 0, self._len(p))
                    continue
                if parent is not None:
                    parent.remove(p)
            # merge if both are in the same container
            if e1.getparent() is e2.getparent():
                self.editor.merge_with_next(e1, e2)
            self._invalidate(e1)
            self._invalidate(e2)
        self.caret = Position(e1, i1)
        self.anchor = None
        return True

    def _on_commit(self, im, text):
        if self.read_only or self.caret is None or not text:
            return
        self._push_undo("type")
        self._delete_selection()
        c = self.caret
        self.editor.insert_text(c.elem, c.index, text)
        self.caret = Position(c.elem, c.index + len(text))
        self._after_edit([c.elem])

    def insert_text(self, text: str):
        """Insert plain text; newlines split paragraphs."""
        if self.read_only or self.caret is None:
            return
        self._push_undo()
        self._delete_selection()
        parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        c = self.caret
        elem, idx = c.elem, c.index
        touched = [elem]
        for i, part in enumerate(parts):
            if i > 0:
                elem = self.editor.split_paragraph(elem, idx)
                idx = 0
                touched.append(elem)
            if part:
                self.editor.insert_text(elem, idx, part)
                idx += len(part)
        self.caret = Position(elem, idx)
        self._after_edit(touched)

    def _paragraphs(self) -> list:
        return list(self.order.keys())

    def _neighbour(self, elem, delta: int):
        paras = self._paragraphs()
        o = self.order.get(elem)
        if o is None:
            return None
        j = o + delta
        if 0 <= j < len(paras):
            return paras[j]
        return None

    def _on_key(self, ctrl, keyval, keycode, state):
        if self.caret is None:
            return False
        ctrl_down = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        name = Gdk.keyval_name(keyval) or ""
        move = None
        if name in ("Left", "Right", "Up", "Down", "Home", "End", "Page_Up", "Page_Down"):
            move = name
        if move:
            if shift:
                if self.anchor is None:
                    self.anchor = self.caret.copy()
            else:
                self.anchor = None
            self._move(move, ctrl_down)
            self._show_caret()
            self.emit("caret-moved")
            self._ensure_caret_visible()
            return True
        if self.read_only:
            return False
        if name == "BackSpace":
            self._backspace(ctrl_down)
            return True
        if name == "Delete":
            self._delete(ctrl_down)
            return True
        if name in ("Return", "KP_Enter"):
            if ctrl_down:
                self._push_undo()
                self._delete_selection()
                c = self.caret
                self.editor.insert_break(c.elem, c.index, "page")
                self.caret = Position(c.elem, c.index + 1)
                self._after_edit([c.elem])
            elif shift:
                self._push_undo()
                self._delete_selection()
                c = self.caret
                self.editor.insert_break(c.elem, c.index, "br")
                self.caret = Position(c.elem, c.index + 1)
                self._after_edit([c.elem])
            else:
                self._enter()
            return True
        if name in ("Tab", "ISO_Left_Tab"):
            self._push_undo()
            self._delete_selection()
            c = self.caret
            self.editor.insert_break(c.elem, c.index, "tab")
            self.caret = Position(c.elem, c.index + 1)
            self._after_edit([c.elem])
            return True
        if ctrl_down:
            lower = name.lower()
            if lower == "z" and not shift:
                self.undo()
                return True
            if lower == "y" or (lower == "z" and shift):
                self.redo()
                return True
            if lower == "a":
                self.select_all()
                return True
            if lower == "b":
                self.toggle_format("bold")
                return True
            if lower == "i":
                self.toggle_format("italic")
                return True
            if lower == "u":
                self.toggle_format("underline")
                return True
            if lower == "c":
                self.copy()
                return True
            if lower == "x":
                self.cut()
                return True
            if lower == "v":
                self.paste()
                return True
            if name in ("plus", "equal", "KP_Add"):
                self.set_zoom(self.zoom * 1.1)
                return True
            if name in ("minus", "KP_Subtract"):
                self.set_zoom(self.zoom / 1.1)
                return True
            if name in ("0", "KP_0"):
                self.set_zoom(1.0)
                return True
        return False

    def _enter(self):
        self._push_undo()
        self._delete_selection()
        c = self.caret
        new = self.editor.split_paragraph(c.elem, c.index)
        # a heading's "next style" after Enter at paragraph end
        pp, _ = self.doc.styles.resolve_paragraph(c.elem)
        if pp.style_id and c.index >= self._len(c.elem):
            st = self.doc.styles.by_id.get(pp.style_id)
            nxt = st.find(w("next")) if st is not None else None
            if nxt is not None:
                nid = nxt.get(W + "val")
                if nid and nid != pp.style_id:
                    self.editor.set_style(new, None if nid == self.doc.styles.default_para else nid)
        self.caret = Position(new, 0)
        self._after_edit([c.elem, new])

    def _backspace(self, word=False):
        self._push_undo("del")
        if self._delete_selection():
            self._after_edit([self.caret.elem])
            return
        c = self.caret
        if c.index > 0:
            a = c.index - 1
            if word:
                t = self.editor.para_text(c.elem).text
                a = _word_start(t, c.index)
            self.editor.delete_range(c.elem, a, c.index)
            self.caret = Position(c.elem, a)
            self._after_edit([c.elem])
            return
        prev = self._neighbour(c.elem, -1)
        if prev is None:
            return
        if prev.getparent() is not c.elem.getparent():
            # different container (table cell...): just move the caret
            self.caret = Position(prev, self._len(prev))
            self._after_edit([])
            return
        n = self._len(prev)
        self.editor.merge_with_next(prev, c.elem)
        self.caret = Position(prev, n)
        self._after_edit([prev, c.elem])

    def _delete(self, word=False):
        self._push_undo("del")
        if self._delete_selection():
            self._after_edit([self.caret.elem])
            return
        c = self.caret
        n = self._len(c.elem)
        if c.index < n:
            b = c.index + 1
            if word:
                t = self.editor.para_text(c.elem).text
                b = _word_end(t, c.index)
            self.editor.delete_range(c.elem, c.index, b)
            self._after_edit([c.elem])
            return
        nxt = self._neighbour(c.elem, 1)
        if nxt is None or nxt.getparent() is not c.elem.getparent():
            return
        self.editor.merge_with_next(c.elem, nxt)
        self._after_edit([c.elem, nxt])

    def _move(self, how: str, word: bool):
        c = self.caret
        n = self._len(c.elem)
        if how == "Left":
            if c.index > 0:
                t = self.editor.para_text(c.elem).text
                self.caret = Position(c.elem, _word_start(t, c.index) if word else c.index - 1)
            else:
                prev = self._neighbour(c.elem, -1)
                if prev is not None:
                    self.caret = Position(prev, self._len(prev))
            self.pref_x = None
        elif how == "Right":
            if c.index < n:
                t = self.editor.para_text(c.elem).text
                self.caret = Position(c.elem, _word_end(t, c.index) if word else c.index + 1)
            else:
                nxt = self._neighbour(c.elem, 1)
                if nxt is not None:
                    self.caret = Position(nxt, 0)
            self.pref_x = None
        elif how == "Home":
            if word:
                first = self._paragraphs()[0]
                self.caret = Position(first, 0)
            else:
                hit = self.line_for(c)
                if hit:
                    self.caret = Position(c.elem, max(0, hit[1].line.start - hit[1].pl.prefix_len))
            self.pref_x = None
        elif how == "End":
            if word:
                last = self._paragraphs()[-1]
                self.caret = Position(last, self._len(last))
            else:
                hit = self.line_for(c)
                if hit:
                    ln = hit[1]
                    end = ln.line.end - ln.pl.prefix_len
                    txt = ln.pl.text
                    # stay before a trailing newline / soft-wrap space
                    if ln.line.index < len(ln.pl.lines) - 1 and end > 0 and txt[ln.line.end - 1] in " \n":
                        end -= 1
                    self.caret = Position(c.elem, max(0, min(end, n)))
            self.pref_x = None
        elif how in ("Up", "Down"):
            self._move_vertical(-1 if how == "Up" else 1)
        elif how in ("Page_Up", "Page_Down"):
            geo = self.caret_geometry()
            if geo:
                pi = geo[0] + (-1 if how == "Page_Up" else 1)
                if 0 <= pi < len(self.pages):
                    pos = self.hit_test(pi, geo[1], geo[2])
                    if pos:
                        self.caret = pos
                    self.scroll_to_page(pi)

    def _move_vertical(self, delta):
        geo = self.caret_geometry()
        if geo is None:
            return
        page_i, x, y, h = geo
        if self.pref_x is None:
            self.pref_x = x
        lines = [(p.index, ln) for p in self.pages for ln in p.lines if ln.editable]
        # find current
        cur = None
        for i, (pi, ln) in enumerate(lines):
            if pi == page_i and ln.elem is self.caret.elem and abs(ln.y - y) < 0.01:
                cur = i
                break
        if cur is None:
            return
        # next line with a different y (skip lines side by side in table cells)
        j = cur + delta
        while 0 <= j < len(lines):
            pi, ln = lines[j]
            if pi != page_i or abs(ln.y - y) > 0.01:
                # prefer a line at this y that spans pref_x
                cands = [(p2, l2) for p2, l2 in lines if p2 == pi and abs(l2.y - ln.y) < 0.01]
                best = min(cands, key=lambda c: 0 if c[1].x <= self.pref_x <= c[1].x + c[1].line.width + 2 else min(abs(self.pref_x - c[1].x), abs(self.pref_x - c[1].x - c[1].line.width)))
                target = best[1]
                idx = target.pl.index_for_x(target.line, self.pref_x - target.col_x)
                idx = max(0, idx - target.pl.prefix_len)
                # do not land after the soft-wrap space at the line end
                if idx + target.pl.prefix_len >= target.line.end and target.line.index < len(target.pl.lines) - 1:
                    idx = max(0, target.line.end - target.pl.prefix_len - 1)
                self.caret = Position(target.elem, min(idx, self._len(target.elem)))
                return
            j += delta

    # -- formatting ------------------------------------------------------------------------

    def _selection_or_word(self):
        rng = self.selection_range()
        if rng is not None:
            return rng
        c = self.caret
        t = self.editor.para_text(c.elem).text
        a, b = _word_start(t, c.index), _word_end(t, c.index)
        if a == b:
            return None
        return (c.elem, a), (c.elem, b)

    def toggle_format(self, prop: str):
        if self.read_only or self.caret is None:
            return
        rng = self._selection_or_word()
        if rng is None:
            return
        self._push_undo()
        (e1, i1), (e2, i2) = rng
        touched = []
        o1, o2 = self.order[e1], self.order[e2]
        state = None
        for p, o in list(self.order.items()):
            if o < o1 or o > o2:
                continue
            a = i1 if p is e1 else 0
            b = i2 if p is e2 else self._len(p)
            if b > a:
                st = self.editor.toggle(p, a, b, prop)
                state = st if state is None else state
                touched.append(p)
        self._after_edit(touched)

    def apply_run_prop(self, tag, attrs):
        if self.read_only or self.caret is None:
            return
        rng = self._selection_or_word()
        if rng is None:
            return
        self._push_undo()
        (e1, i1), (e2, i2) = rng
        o1, o2 = self.order[e1], self.order[e2]
        touched = []
        for p, o in list(self.order.items()):
            if o < o1 or o > o2:
                continue
            a = i1 if p is e1 else 0
            b = i2 if p is e2 else self._len(p)
            if b > a:
                self.editor.set_run_prop(p, a, b, tag, attrs)
                touched.append(p)
        self._after_edit(touched)

    def selected_paragraphs(self) -> list:
        if self.caret is None:
            return []
        rng = self.selection_range()
        if rng is None:
            return [self.caret.elem]
        (e1, _), (e2, _) = rng
        o1, o2 = self.order[e1], self.order[e2]
        return [p for p, o in self.order.items() if o1 <= o <= o2]

    def apply_para(self, fn):
        if self.read_only or self.caret is None:
            return
        self._push_undo()
        paras = self.selected_paragraphs()
        for p in paras:
            fn(p)
        self._after_edit(paras)

    # -- undo -------------------------------------------------------------------------------

    def undo(self):
        if not self.undo_stack:
            return
        self.redo_stack.append(self.editor.snapshot())
        self._restore(self.undo_stack.pop())

    def redo(self):
        if not self.redo_stack:
            return
        self.undo_stack.append(self.editor.snapshot())
        self._restore(self.redo_stack.pop())

    def _restore(self, data):
        # remember where the caret was by paragraph position and index
        o = self.order.get(self.caret.elem, 0) if self.caret else 0
        idx = self.caret.index if self.caret else 0
        self.editor.restore(data)
        self._last_edit_kind = None
        self.relayout()
        paras = self._paragraphs()
        if paras:
            p = paras[min(o, len(paras) - 1)]
            self.caret = Position(p, min(idx, self._len(p)))
        self.anchor = None
        self._show_caret()
        self.emit("document-changed")
        self.emit("caret-moved")

    # -- clipboard --------------------------------------------------------------------------

    def copy(self):
        text = self.selected_text()
        if text:
            self.get_clipboard().set(text)

    def cut(self):
        if self.read_only:
            return
        text = self.selected_text()
        if not text:
            return
        self.get_clipboard().set(text)
        self._push_undo()
        self._delete_selection()
        self._after_edit([self.caret.elem])

    def paste(self):
        if self.read_only:
            return
        cb = self.get_clipboard()
        formats = cb.get_formats()
        if formats.contain_mime_type("text/html"):
            def done_html(clip, res):
                try:
                    stream, mime = clip.read_finish(res)
                except GLib.Error:
                    self._paste_text()
                    return
                mem = Gio.MemoryOutputStream.new_resizable()

                def spliced(out, res2):
                    try:
                        out.splice_finish(res2)
                    except GLib.Error:
                        self._paste_text()
                        return
                    data = out.steal_as_bytes().get_data()
                    html = _decode_html(data)
                    low = html.lower() if html else ""
                    if html and ("<table" in low or "<p" in low or "<div" in low or "<span" in low):
                        self.insert_html(html)
                    else:
                        self._paste_text()
                mem.splice_async(stream, Gio.OutputStreamSpliceFlags.CLOSE_SOURCE | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
                                 GLib.PRIORITY_DEFAULT, None, spliced)
            cb.read_async(["text/html"], GLib.PRIORITY_DEFAULT, None, done_html)
        else:
            self._paste_text()

    def _paste_text(self):
        cb = self.get_clipboard()

        def done(clip, res):
            try:
                text = clip.read_text_finish(res)
            except GLib.Error:
                return
            if text:
                self.insert_text(text)
        cb.read_text_async(None, done)

    def insert_html(self, html: str):
        """Convert HTML to Word paragraphs/tables and insert them at the caret."""
        from ..html_import import html_to_blocks
        if self.caret is None:
            return
        c = self.caret
        # available width: the column/cell the caret is in
        hit = self.line_for(c)
        width = hit[1].pl.width if hit else 450.0
        _pp, rp = self.doc.styles.resolve_paragraph(c.elem)
        page = hit[0] if hit else (self.pages[0] if self.pages else None)
        max_w = None
        if page is not None and hit is not None and hit[1].col_x is not None:
            # a table may spill into the right margin up to 1 cm from the paper edge
            max_w = page.w - hit[1].col_x - 28.0
        blocks = html_to_blocks(html, width, default_font=None, default_size=None, max_width=max_w)
        if not blocks:
            return
        self._push_undo()
        self._delete_selection()
        c = self.caret
        elem = c.elem
        n = self._len(elem)
        parent = elem.getparent()
        if parent is not None and parent.tag == w("tc") and any(b.tag == w("tbl") for b in blocks):
            # a table inside a table cell: allowed, but keep it simple: append after the paragraph
            pass
        if n == 0:
            # empty paragraph: put the blocks before it and keep it as the landing spot
            anchor = elem
            for b in blocks:
                anchor.addprevious(b)
            last = blocks[-1]
            if last.tag == w("p") and self._len(last) == 0 and last is not elem:
                # remove our trailing empty paragraph, the existing one serves
                last.getparent().remove(last)
            self.caret = Position(elem, 0)
        else:
            if c.index < n:
                after = self.editor.split_paragraph(elem, c.index)
            else:
                after = self.editor.split_paragraph(elem, n)
            anchor = elem
            for b in blocks:
                anchor.addnext(b)
                anchor = b
            self.caret = Position(after, 0)
        self.anchor = None
        self.doc.mark_dirty()
        self._after_edit([elem])

    # -- mouse ------------------------------------------------------------------------------

    def _on_press(self, gesture, n_press, x, y):
        self.grab_focus()
        hit = self.page_at(x, y)
        if hit is None:
            return
        pi, px, py = hit
        pos = self.hit_test(pi, px, py)
        if pos is None:
            return
        state = gesture.get_current_event_state()
        if state & Gdk.ModifierType.SHIFT_MASK and self.caret is not None:
            if self.anchor is None:
                self.anchor = self.caret.copy()
        else:
            self.anchor = None
        self.caret = pos
        if n_press == 2:
            t = self.editor.para_text(pos.elem).text
            self.anchor = Position(pos.elem, _word_start(t, pos.index))
            self.caret = Position(pos.elem, _word_end(t, pos.index))
        elif n_press == 3:
            self.anchor = Position(pos.elem, 0)
            self.caret = Position(pos.elem, self._len(pos.elem))
        self.pref_x = None
        self._drag_origin = (x, y)
        self._show_caret()
        self.emit("caret-moved")

    def _on_drag(self, gesture, dx, dy):
        ok, sx, sy = gesture.get_start_point()
        if not ok:
            return
        hit = self.page_at(sx + dx, sy + dy)
        if hit is None:
            return
        pi, px, py = hit
        pos = self.hit_test(pi, px, py)
        if pos is None:
            return
        if self.anchor is None:
            start = self.hit_test(*self.page_at(sx, sy))
            self.anchor = start
        if pos != self.caret:
            self.caret = pos
            self._show_caret()
            self.emit("caret-moved")

    def _on_scroll(self, ctrl, dx, dy):
        state = ctrl.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            self.set_zoom(self.zoom * (1.1 if dy < 0 else 1 / 1.1))
            return True
        return False

    def _ensure_caret_visible(self):
        geo = self.caret_geometry()
        if geo is None or self.scrolled is None:
            return
        pi, x, y, h = geo
        x0, y0, z = self.page_origin(pi)
        top = y0 + y * z
        bottom = top + h * z
        v = self.scrolled.get_vadjustment()
        if top < v.get_value() + 10:
            v.set_value(max(0, top - 40))
        elif bottom > v.get_value() + v.get_page_size() - 10:
            v.set_value(bottom - v.get_page_size() + 40)


def _decode_html(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def _word_start(t: str, i: int) -> int:
    i = min(i, len(t))
    j = i
    while j > 0 and t[j - 1].isspace():
        j -= 1
    while j > 0 and not t[j - 1].isspace():
        j -= 1
    return j


def _word_end(t: str, i: int) -> int:
    j = i
    n = len(t)
    while j < n and not t[j].isspace():
        j += 1
    while j < n and t[j].isspace():
        j += 1
    return j
