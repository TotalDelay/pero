"""Draw laid-out pages with cairo. Coordinates are points; the caller sets
the transformation (zoom) on the cairo context before calling draw_page."""
from __future__ import annotations

import math

import cairo
import gi

gi.require_version("PangoCairo", "1.0")
from gi.repository import PangoCairo  # noqa: E402

from .engine import Page, PlacedLine  # noqa: E402


def _rgb(hexcolor: str | None):
    if not hexcolor or len(hexcolor) < 6:
        return (0.0, 0.0, 0.0)
    try:
        return tuple(int(hexcolor[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return (0.0, 0.0, 0.0)


class Renderer:
    def __init__(self, doc):
        self.doc = doc

    def draw_page(self, cr: cairo.Context, page: Page, selection=None, caret=None, paper=True):
        if paper:
            cr.set_source_rgb(1, 1, 1)
            cr.rectangle(0, 0, page.w, page.h)
            cr.fill()
        for it in page.behind:
            self._item(cr, it)
        for it in page.header_items:
            self._item(cr, it)
        if selection is not None:
            self._selection(cr, page, selection)
        for it in page.items:
            self._item(cr, it)
        for it in page.footer_items:
            self._item(cr, it)
        for it in page.front:
            self._item(cr, it)
        if caret is not None:
            x, y, h = caret
            cr.set_source_rgb(0, 0, 0)
            cr.set_line_width(1.0)
            cr.move_to(x, y)
            cr.line_to(x, y + h)
            cr.stroke()

    def _item(self, cr, it):
        kind = it[0]
        if kind == "text":
            self._text(cr, it[1])
        elif kind == "rect":
            _, x, y, w, h, color = it
            cr.set_source_rgb(*_rgb(color))
            cr.rectangle(x, y, w, h)
            cr.fill()
        elif kind == "hline":
            x1, y1, x2, y2, width, color = it[1:7]
            style = it[7] if len(it) > 7 else "single"
            cr.set_source_rgb(*_rgb(color))
            cr.set_line_width(max(0.5, width))
            if style in ("dashed", "dashSmallGap"):
                cr.set_dash([3, 2])
            elif style in ("dotted",):
                cr.set_dash([1, 1.5])
            else:
                cr.set_dash([])
            if style == "double":
                off = max(0.5, width)
                for d in (-off, off):
                    if y1 == y2:
                        cr.move_to(x1, y1 + d)
                        cr.line_to(x2, y2 + d)
                    else:
                        cr.move_to(x1 + d, y1)
                        cr.line_to(x2 + d, y2)
                    cr.stroke()
            else:
                cr.move_to(x1, y1)
                cr.line_to(x2, y2)
                cr.stroke()
            cr.set_dash([])
        elif kind == "image":
            _, img, x, y, w, h = it
            self._image(cr, img, x, y, w, h)
        elif kind == "leader":
            _, x, y, w, (leader, rpr) = it
            self._leader(cr, x, y, w, leader, rpr)
        elif kind in ("group", "note"):
            for sub in it[1]:
                self._item(cr, sub)

    def _text(self, cr, pl: PlacedLine):
        cr.set_source_rgb(0, 0, 0)
        cr.move_to(pl.x, pl.y + pl.line.baseline)
        PangoCairo.show_layout_line(cr, pl.line.pline)

    def _image(self, cr, img, x, y, w, h):
        surf = None
        if img is not None and img.data is not None:
            surf = self.doc.image_surface(img.data, img.ext)
        if w <= 0 or h <= 0:
            return
        if surf is None:
            if img is not None and img.textbox is not None:
                return
            cr.set_source_rgb(0.93, 0.93, 0.93)
            cr.rectangle(x, y, w, h)
            cr.fill()
            cr.set_source_rgb(0.6, 0.6, 0.6)
            cr.set_line_width(0.5)
            cr.rectangle(x, y, w, h)
            cr.stroke()
            return
        sw, sh = surf.get_width(), surf.get_height()
        if sw == 0 or sh == 0:
            return
        cr.save()
        cr.rectangle(x, y, w, h)
        cr.clip()
        crop = img.crop if img is not None else None
        if crop and any(crop):
            l, t, r, b = crop
            vis_w = sw * (1 - l - r)
            vis_h = sh * (1 - t - b)
            if vis_w > 0 and vis_h > 0:
                cr.translate(x, y)
                cr.scale(w / vis_w, h / vis_h)
                cr.translate(-sw * l, -sh * t)
                cr.set_source_surface(surf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_GOOD)
                cr.paint()
            cr.restore()
            return
        cr.translate(x, y)
        cr.scale(w / sw, h / sh)
        cr.set_source_surface(surf, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.paint()
        cr.restore()

    def _leader(self, cr, x, y, w, leader, rpr):
        if w <= 1:
            return
        cr.set_source_rgb(*_rgb(rpr.color))
        if leader in ("dot", "middleDot"):
            step = max(2.0, rpr.size * 0.45)
            r = max(0.35, rpr.size * 0.045)
            yy = y - (rpr.size * 0.3 if leader == "middleDot" else 0.0)
            n = int(w / step)
            start = x + w - n * step + step / 2
            for i in range(n):
                cr.arc(start + i * step, yy, r, 0, 2 * math.pi)
                cr.fill()
        elif leader == "hyphen":
            cr.set_line_width(0.6)
            cr.set_dash([rpr.size * 0.3, rpr.size * 0.25])
            cr.move_to(x, y - rpr.size * 0.28)
            cr.line_to(x + w, y - rpr.size * 0.28)
            cr.stroke()
            cr.set_dash([])
        elif leader in ("underscore", "heavy"):
            cr.set_line_width(0.6 if leader == "underscore" else 1.2)
            cr.move_to(x, y + 1.0)
            cr.line_to(x + w, y + 1.0)
            cr.stroke()

    def _selection(self, cr, page: Page, selection):
        """selection: list of (x, y, w, h) rectangles in page coordinates."""
        cr.set_source_rgba(0.2, 0.5, 1.0, 0.3)
        for x, y, w, h in selection:
            cr.rectangle(x, y, w, h)
        cr.fill()


def render_png(doc, pages, path_pattern: str, dpi: float = 96.0, page_indexes=None):
    """Render pages to PNG files (for checking the layout without a window)."""
    r = Renderer(doc)
    s = dpi / 72.0
    out = []
    for p in pages:
        if page_indexes is not None and p.index not in page_indexes:
            continue
        surf = cairo.ImageSurface(cairo.FORMAT_RGB24, int(p.w * s), int(p.h * s))
        cr = cairo.Context(surf)
        cr.scale(s, s)
        r.draw_page(cr, p)
        path = path_pattern % (p.index + 1)
        surf.write_to_png(path)
        out.append(path)
    return out


def render_pdf(doc, pages, path: str):
    r = Renderer(doc)
    first = pages[0] if pages else None
    surf = cairo.PDFSurface(path, first.w if first else 595, first.h if first else 842)
    cr = cairo.Context(surf)
    for p in pages:
        surf.set_size(p.w, p.h)
        r.draw_page(cr, p)
        cr.show_page()
    surf.finish()
