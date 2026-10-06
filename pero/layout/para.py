"""Paragraph -> lines, using Pango for shaping and line breaking.

Everything is measured in points with a 72 dpi Pango context, so the layout
is independent of zoom and of the screen. Lines are stacked by us, not by
Pango, so Word's line spacing rules (auto / exact / at least) and page
splitting between lines are under our control.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field

import cairo
import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from ..docx.numbering import Label  # noqa: E402
from ..docx.props import ParaProps, RunProps  # noqa: E402
from .text import OBJ, ParaText, Seg  # noqa: E402

SCALE = Pango.SCALE

_fontmap = PangoCairo.FontMap.get_default()
_context = _fontmap.create_context()
PangoCairo.context_set_resolution(_context, 72.0)
_fo = cairo.FontOptions()
_fo.set_hint_metrics(cairo.HINT_METRICS_OFF)
_fo.set_hint_style(cairo.HINT_STYLE_NONE)
_fo.set_antialias(cairo.ANTIALIAS_GRAY)
PangoCairo.context_set_font_options(_context, _fo)


def pango_context():
    return _context


_fd_cache: dict[tuple, Pango.FontDescription] = {}
_mh_cache: dict[str, float] = {}


# line height / em for fonts that are usually not installed on Linux
# (winAscent + winDescent + lineGap of the Windows originals)
KNOWN_HEIGHTS = {
    "comic sans ms": 1.394, "arial": 1.149, "arial narrow": 1.149, "arial black": 1.41,
    "arial rounded mt bold": 1.149, "times new roman": 1.149, "calibri": 1.221,
    "calibri light": 1.221, "cambria": 1.172, "cambria math": 1.172, "verdana": 1.215,
    "tahoma": 1.207, "georgia": 1.136, "garamond": 1.125, "segoe ui": 1.33,
    "courier new": 1.133, "trebuchet ms": 1.16, "book antiqua": 1.15, "century gothic": 1.2,
    "impact": 1.22, "franklin gothic book": 1.13, "palatino linotype": 1.293, "consolas": 1.172,
    "candara": 1.22, "constantia": 1.22, "corbel": 1.22, "lucida sans unicode": 1.505,
    "lucida console": 1.0, "bookman old style": 1.15, "century": 1.19, "symbol": 1.2,
    "wingdings": 1.0, "helvetica": 1.149, "microsoft sans serif": 1.132, "ms sans serif": 1.132,
    "bahnschrift": 1.2, "sitka text": 1.31, "segoe ui semibold": 1.33,
}
# metric-compatible substitutes: same line height as the original
ALIASES = {"carlito": "calibri", "caladea": "cambria", "liberation sans": "arial",
           "liberation serif": "times new roman", "liberation mono": "courier new",
           "arimo": "arial", "tinos": "times new roman", "cousine": "courier new",
           "gelasio": "georgia", "dejavu sans": None}
_lh_cache: dict[tuple, float] = {}


def line_height_for(family: str, size: float, bold=False, italic=False) -> float:
    key = (family, size, bold, italic)
    h = _lh_cache.get(key)
    if h is not None:
        return h
    fd = Pango.FontDescription()
    fd.set_family(family)
    fd.set_size(max(1, int(round(size * SCALE))))
    fd.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
    fd.set_style(Pango.Style.ITALIC if italic else Pango.Style.NORMAL)
    font = _context.load_font(fd)
    actual = (font.describe().get_family() or "").lower()
    want = family.lower()
    have_it = actual == want or ALIASES.get(actual) == want
    if not have_it and want in KNOWN_HEIGHTS:
        h = KNOWN_HEIGHTS[want] * size
    else:
        h = font.get_metrics(None).get_height() / SCALE
    _lh_cache[key] = h
    return h


def _font_height(font) -> float:
    key = font.describe().to_string()
    h = _mh_cache.get(key)
    if h is None:
        h = font.get_metrics(None).get_height() / SCALE
        _mh_cache[key] = h
    return h


def _metrics_height(fd) -> float:
    key = fd.to_string()
    h = _mh_cache.get(key)
    if h is None:
        h = _context.load_font(fd).get_metrics(None).get_height() / SCALE
        _mh_cache[key] = h
    return h


def font_desc(rp: RunProps, size: float | None = None) -> Pango.FontDescription:
    size = rp.size if size is None else size
    key = (rp.font, size, rp.bold, rp.italic, rp.small_caps)
    fd = _fd_cache.get(key)
    if fd is None:
        fd = Pango.FontDescription()
        fd.set_family(rp.font)
        fd.set_size(max(1, int(round(size * SCALE))))
        fd.set_weight(Pango.Weight.BOLD if rp.bold else Pango.Weight.NORMAL)
        fd.set_style(Pango.Style.ITALIC if rp.italic else Pango.Style.NORMAL)
        if rp.small_caps:
            fd.set_variant(Pango.Variant.SMALL_CAPS)
        _fd_cache[key] = fd
    return fd


def _rgb16(hexcolor: str):
    return tuple(int(hexcolor[i:i + 2], 16) * 257 for i in (0, 2, 4))


@dataclass
class DrawItem:
    kind: str  # image|leader|rect
    x: float
    y: float  # relative to line top
    w: float
    h: float
    data: object = None


@dataclass
class Line:
    index: int
    top: float  # relative to paragraph top (space_before excluded)
    height: float
    baseline: float  # from line top
    x: float  # from column left
    width: float
    pline: object
    start: int  # char index in flat text (including label prefix)
    end: int
    items: list[DrawItem] = field(default_factory=list)
    notes: list = field(default_factory=list)  # footnote elements referenced on this line


class ParaLayout:
    def __init__(self, pt: ParaText, pp: ParaProps, para_rp: RunProps, width: float,
                 label: Label | None, default_tab: float, first_line_indent_ok=True):
        self.pt = pt
        self.pp = pp
        self.para_rp = para_rp
        self.width = width
        self.label = label
        self.lines: list[Line] = []
        self.prefix_len = 0
        self.images: list[tuple[int, object]] = []
        self._build(default_tab)

    # -- construction ----------------------------------------------------------

    def _build(self, default_tab: float):
        pp = self.pp
        pt = self.pt
        segs = list(pt.segs)
        text = pt.text
        # numbering label goes in front, as its own segments
        if self.label is not None and (self.label.text or self.label.suffix == "tab"):
            suffix = {"tab": "\t", "space": " ", "nothing": ""}.get(self.label.suffix, "\t")
            prefix = self.label.text + suffix
            self.prefix_len = len(prefix)
            shift = len(prefix)
            segs = [Seg(s.start + shift, s.end + shift, s.kind, s.elem, s.run, s.rpr, s.image,
                        s.note, s.note_num, s.hyperlink) for s in segs]
            lsegs = []
            if self.label.text:
                lsegs.append(Seg(0, len(self.label.text), "label", None, None, self.label.rpr))
            if suffix:
                lsegs.append(Seg(len(self.label.text), shift, "tab" if suffix == "\t" else "label",
                                 None, None, self.label.rpr))
            segs = lsegs + segs
            text = prefix + text
        self.text = text
        self.segs = segs

        # char -> byte offsets (Pango attributes use UTF-8 byte indices)
        offsets = [0]
        for ch in text:
            offsets.append(offsets[-1] + len(ch.encode("utf-8")))
        self.byte_offsets = offsets

        layout = Pango.Layout.new(_context)
        layout.set_text(text, -1)
        layout.set_font_description(font_desc(self.para_rp))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        layout.set_single_paragraph_mode(False)
        align = {"left": Pango.Alignment.LEFT, "center": Pango.Alignment.CENTER,
                 "right": Pango.Alignment.RIGHT, "both": Pango.Alignment.LEFT}[pp.align]
        layout.set_alignment(align)
        layout.set_justify(pp.align == "both")
        if pp.rtl:
            layout.set_auto_dir(True)

        # geometry: indents
        layout_x = pp.ind_left + min(0.0, pp.ind_first)
        avail = self.width - pp.ind_right - layout_x
        if avail < 10:
            avail = max(10.0, self.width - layout_x)
        self.layout_x = layout_x
        self.avail = avail
        layout.set_width(int(avail * SCALE))
        layout.set_indent(int(pp.ind_first * SCALE))

        # tabs
        tabs = []
        for t in pp.tabs:
            rel = t.pos - layout_x
            if t.align == "bar":
                continue
            if rel > avail + 0.01:
                # Word pulls a tab stop beyond the right margin back to it
                if t.align in ("right", "decimal"):
                    rel = avail
                else:
                    continue
            if rel > 0.01:
                if any(abs(x[0] - rel) < 0.01 for x in tabs):
                    continue
                tabs.append((rel, t.align, t.leader))
        if pp.ind_first < 0:
            rel = pp.ind_left - layout_x
            if rel > 0.01 and not any(abs(x[0] - rel) < 0.01 for x in tabs):
                tabs.append((rel, "left", "none"))
        tabs.sort()
        last = max([t[0] for t in tabs] + [0.0])
        if default_tab > 1:
            k = 1
            while k * default_tab - layout_x <= avail + layout_x + 1:
                rel = k * default_tab - layout_x
                if rel > last + 0.01 and rel > 0.01:
                    tabs.append((rel, "left", "none"))
                k += 1
            tabs.sort()
        self.tabs = tabs
        if tabs:
            ta = Pango.TabArray.new(len(tabs), False)
            for i, (pos, al, _leader) in enumerate(tabs):
                pa = {"left": Pango.TabAlign.LEFT, "center": Pango.TabAlign.CENTER,
                      "right": Pango.TabAlign.RIGHT, "decimal": Pango.TabAlign.DECIMAL}.get(al, Pango.TabAlign.LEFT)
                ta.set_tab(i, pa, int(pos * SCALE))
            for i in range(len(tabs)):
                ta.set_decimal_point(i, ",")
            layout.set_tabs(ta)

        # attributes
        attrs = Pango.AttrList()
        a = Pango.attr_insert_hyphens_new(False)
        attrs.insert(a)
        for s in segs:
            bs, be = offsets[s.start], offsets[s.end]
            if be <= bs:
                continue
            rp = s.rpr
            size = rp.size
            if rp.vert_align in ("superscript", "subscript"):
                size = rp.size * 0.65
            fd = font_desc(rp, size)
            a = Pango.attr_font_desc_new(fd)
            a.start_index, a.end_index = bs, be
            attrs.insert(a)
            if rp.vert_align == "superscript":
                a = Pango.attr_rise_new(int(rp.size * 0.35 * SCALE))
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
            elif rp.vert_align == "subscript":
                a = Pango.attr_rise_new(int(-rp.size * 0.15 * SCALE))
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
            if rp.underline and s.kind != "tab":
                ul = Pango.Underline.DOUBLE if rp.underline == "double" else Pango.Underline.SINGLE
                a = Pango.attr_underline_new(ul)
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
            if rp.strike or rp.dstrike:
                a = Pango.attr_strikethrough_new(True)
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
            color = rp.color
            if color is None and s.hyperlink is not None and rp.style_id is None:
                color = None
            if color:
                try:
                    a = Pango.attr_foreground_new(*_rgb16(color))
                    a.start_index, a.end_index = bs, be
                    attrs.insert(a)
                except ValueError:
                    pass
            bg = rp.highlight or rp.shade
            if bg:
                try:
                    a = Pango.attr_background_new(*_rgb16(bg))
                    a.start_index, a.end_index = bs, be
                    attrs.insert(a)
                except ValueError:
                    pass
            if rp.spacing:
                a = Pango.attr_letter_spacing_new(int(rp.spacing * SCALE))
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
            if s.kind == "obj" and s.image is not None:
                img = s.image
                iw, ih = max(1.0, img.width), max(1.0, img.height)
                rect = Pango.Rectangle()
                rect.x, rect.y, rect.width, rect.height = 0, int(-ih * SCALE), int(iw * SCALE), int(ih * SCALE)
                a = Pango.attr_shape_new(rect, rect)
                a.start_index, a.end_index = bs, be
                attrs.insert(a)
                self.images.append((s.start, img))
        layout.set_attributes(attrs)
        self.layout = layout
        self._stack_lines()

    def _stack_lines(self):
        pp = self.pp
        layout = self.layout
        it = layout.get_iter()
        lines = []
        y = 0.0
        i = 0
        obj_positions = {}
        for start, img in self.images:
            b = self.byte_offsets[start]
            pos = layout.index_to_pos(b)
            obj_positions[start] = (pos.x / SCALE, pos.y / SCALE, pos.width / SCALE, pos.height / SCALE, img)
        leaders = []
        for s in self.segs:
            if s.kind == "tab":
                leaders.append(s)
        while True:
            pline = it.get_line_readonly()
            ink, logical = it.get_line_extents()
            baseline = it.get_baseline() / SCALE
            ltop = logical.y / SCALE
            natural = logical.height / SCALE
            ascent = baseline - ltop
            descent = natural - ascent
            if pp.line_rule == "exact":
                h = pp.line / 20.0
            elif pp.line_rule == "atLeast":
                h = max(natural, pp.line / 20.0)
            else:
                h = natural * (pp.line / 240.0)
            # Word puts the extra (or missing) space above the text
            base = h - descent
            if pp.line_rule == "exact" and base < ascent * 0.8:
                base = h - descent
            bstart = pline.start_index
            bend = bstart + pline.length
            cstart = bisect_right(self.byte_offsets, bstart) - 1
            cend = bisect_right(self.byte_offsets, bend) - 1
            fh = self._fonts_height(cstart, cend)
            if fh > natural:
                # extra leading goes above the text, like Word
                ascent += fh - natural
                descent = natural - ascent + (fh - natural)
                natural = fh
                descent = fh - ascent
                if pp.line_rule == "exact":
                    h = pp.line / 20.0
                elif pp.line_rule == "atLeast":
                    h = max(natural, pp.line / 20.0)
                else:
                    h = natural * (pp.line / 240.0)
                base = h - descent
            ln = Line(index=i, top=y, height=h, baseline=base, x=self.layout_x + logical.x / SCALE,
                      width=logical.width / SCALE, pline=pline, start=cstart, end=cend)
            # inline objects on this line
            for start, (ox, oy, ow, oh, img) in obj_positions.items():
                if cstart <= start < cend:
                    ln.items.append(DrawItem("image", self.layout_x + ox, base - oh, ow, oh, img))
            # tab leaders
            for s in leaders:
                if cstart <= s.start < cend:
                    leader = self._leader_for(s)
                    if leader and leader != "none":
                        pos = layout.index_to_pos(self.byte_offsets[s.start])
                        ln.items.append(DrawItem("leader", self.layout_x + pos.x / SCALE, base,
                                                 pos.width / SCALE, 0, (leader, s.rpr)))
            for s in self.segs:
                if s.kind == "ref" and s.note is not None and cstart <= s.start < cend:
                    ln.notes.append((s.note, s.note_num))
            lines.append(ln)
            y += h
            i += 1
            if not it.next_line():
                break
        self.lines = lines
        self.height = y

    def _fonts_height(self, cstart, cend) -> float:
        """Largest font line height (ascent + descent + line gap) among the
        runs on the line, using Word's metrics for fonts we do not have."""
        best = 0.0
        for s in self.segs:
            if s.end <= cstart or s.start >= max(cend, cstart + 1):
                continue
            if s.end == s.start:
                continue
            size = s.rpr.size * (0.65 if s.rpr.vert_align in ("superscript", "subscript") else 1.0)
            best = max(best, line_height_for(s.rpr.font, size, s.rpr.bold, s.rpr.italic))
        if best == 0.0:
            best = line_height_for(self.para_rp.font, self.para_rp.size, self.para_rp.bold, self.para_rp.italic)
        return best

    def _leader_for(self, seg: Seg) -> str | None:
        """Which tab stop does this tab character land on? Uses the x of the
        character after the tab."""
        b = self.byte_offsets[seg.start]
        pos = self.layout.index_to_pos(b)
        end_x = (pos.x + pos.width) / SCALE
        # Pango reports width to the stop it reached
        best = None
        for rel, al, leader in self.tabs:
            if abs(rel - end_x) < 0.6:
                best = leader
                break
            if al in ("right", "center", "decimal") and rel >= end_x - 0.6:
                best = leader
                break
        # also honour explicit paragraph tab leaders when Pango snapped within
        # 2pt (justified text can shift a little)
        if best is None:
            for rel, al, leader in self.tabs:
                if abs(rel - end_x) < 2.0:
                    best = leader
                    break
        return best

    # -- mapping helpers -----------------------------------------------------

    def byte_to_char(self, b: int) -> int:
        return bisect_right(self.byte_offsets, b) - 1

    def char_to_byte(self, c: int) -> int:
        c = max(0, min(c, len(self.text)))
        return self.byte_offsets[c]

    def x_for_index(self, char_index: int) -> tuple[float, int]:
        """(x from column left, line index) of the caret before char_index."""
        b = self.char_to_byte(char_index)
        pos = self.layout.index_to_pos(b)
        x = self.layout_x + pos.x / SCALE
        li = 0
        for ln in self.lines:
            if ln.start <= char_index < ln.end or (char_index == ln.end and ln is self.lines[-1]):
                li = ln.index
                break
            if char_index == ln.end:
                # end of a line: caret sits at the end of this line unless
                # this line ends in a break and the next begins there
                li = ln.index
                break
        return x, li

    def index_for_x(self, line: Line, x: float) -> int:
        """Char index nearest to x (from column left) on this line."""
        rel = int((x - self.layout_x) * SCALE)
        ok, idx, trailing = line.pline.x_to_index(rel)
        c = self.byte_to_char(idx)
        if trailing:
            c += trailing
        return max(line.start, min(c, line.end))
