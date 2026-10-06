"""HTML (from the clipboard) -> WordprocessingML block elements.

Handles what browsers and simple generators put on the clipboard: tables
with inline styles (borders, background, padding, alignment, font size and
family, colour, bold), colspan/rowspan, paragraphs, headings, lists as
plain paragraphs, b/i/u/sub/sup/span/br. Column widths are estimated from
the content the way Word's autofit does, then shrunk to the available
width if needed.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from lxml import etree

from .docx.package import W, w

BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "table", "tr", "td", "th",
              "thead", "tbody", "tfoot", "br", "hr", "blockquote", "pre", "section", "article"}
SKIP_TAGS = {"script", "style", "head", "title"}
VOID_TAGS = {"meta", "link", "br", "hr", "img", "input", "col"}
HEADING_SIZE = {"h1": 16, "h2": 13, "h3": 12, "h4": 11, "h5": 11, "h6": 11}

NAMED_COLORS = {"black": "000000", "white": "ffffff", "red": "ff0000", "green": "008000", "blue": "0000ff",
                "gray": "808080", "grey": "808080", "yellow": "ffff00", "orange": "ffa500", "silver": "c0c0c0"}


# --------------------------------------------------------------------------
# style parsing
# --------------------------------------------------------------------------

def parse_style(s: str | None) -> dict:
    out = {}
    if not s:
        return out
    for item in s.split(";"):
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def css_len(v: str | None, base_pt: float = 9.0) -> float | None:
    if not v:
        return None
    v = v.strip().lower()
    m = re.match(r"^(-?[\d.]+)\s*([a-z%]*)$", v)
    if not m:
        return None
    n = float(m.group(1))
    u = m.group(2)
    return {"pt": n, "px": n * 0.75, "in": n * 72, "cm": n * 72 / 2.54, "mm": n * 72 / 25.4,
            "em": n * base_pt, "": n * 0.75, "%": None}.get(u)


def css_color(v: str | None) -> str | None:
    if not v:
        return None
    v = v.strip().lower()
    if v in ("transparent", "inherit", "none", "auto"):
        return None
    if v.startswith("#"):
        h = v[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) >= 6:
            return h[:6]
        return None
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", v)
    if m:
        return "%02x%02x%02x" % tuple(min(255, int(x)) for x in m.groups())
    return NAMED_COLORS.get(v)


def css_border(v: str | None):
    """'1px solid #000' -> (width_pt, style, color) or None for none."""
    if not v:
        return None
    parts = v.strip().lower().split()
    if "none" in parts or "hidden" in parts or not parts:
        return None
    width = 0.75
    style = "single"
    color = "000000"
    for p in parts:
        ln = css_len(p)
        if ln is not None and re.match(r"^[\d.]", p):
            width = ln
        elif p in ("solid",):
            style = "single"
        elif p in ("dashed",):
            style = "dashed"
        elif p in ("dotted",):
            style = "dotted"
        elif p == "double":
            style = "double"
        else:
            c = css_color(p)
            if c:
                color = c
    if width <= 0:
        return None
    return width, style, color


def font_family(v: str | None) -> str | None:
    if not v:
        return None
    first = v.split(",")[0].strip().strip("'\"")
    return first or None


# --------------------------------------------------------------------------
# intermediate model
# --------------------------------------------------------------------------

@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    sub: bool = False
    sup: bool = False
    size: float | None = None
    font: str | None = None
    color: str | None = None
    br: bool = False


@dataclass
class Para:
    runs: list = field(default_factory=list)
    align: str | None = None
    space_before: float | None = None
    space_after: float | None = None
    size: float | None = None
    font: str | None = None

    def text(self):
        return "".join(r.text for r in self.runs)


@dataclass
class CellSpec:
    paras: list
    colspan: int = 1
    rowspan: int = 1
    style: dict = field(default_factory=dict)
    header: bool = False
    col: int = 0


@dataclass
class TableSpec:
    rows: list  # list of list[CellSpec]
    style: dict = field(default_factory=dict)


@dataclass
class Fmt:
    bold: bool = False
    italic: bool = False
    underline: bool = False
    sub: bool = False
    sup: bool = False
    size: float | None = None
    font: str | None = None
    color: str | None = None
    align: str | None = None

    def with_style(self, tag: str, st: dict) -> "Fmt":
        f = copy.copy(self)
        if tag in ("b", "strong", "th"):
            f.bold = True
        if tag in ("i", "em"):
            f.italic = True
        if tag == "u":
            f.underline = True
        if tag == "sub":
            f.sub = True
        if tag == "sup":
            f.sup = True
        if tag in HEADING_SIZE:
            f.bold = True
            f.size = HEADING_SIZE[tag]
        fw = st.get("font-weight")
        if fw:
            if fw in ("bold", "bolder") or (fw.isdigit() and int(fw) >= 600):
                f.bold = True
            elif fw in ("normal", "400", "300"):
                f.bold = False
        fs = st.get("font-style")
        if fs:
            f.italic = fs in ("italic", "oblique")
        td = st.get("text-decoration")
        if td:
            f.underline = "underline" in td
        sz = css_len(st.get("font-size"), self.size or 9.0)
        if sz:
            f.size = sz
        ff = font_family(st.get("font-family"))
        if ff:
            f.font = ff
        c = css_color(st.get("color"))
        if c:
            f.color = c
        ta = st.get("text-align")
        if ta:
            f.align = {"left": "left", "start": "left", "center": "center", "right": "right", "end": "right",
                       "justify": "both"}.get(ta)
        va = st.get("vertical-align")
        if va == "sub":
            f.sub = True
        elif va == "super":
            f.sup = True
        return f


class Parser(HTMLParser):
    """Builds a list of blocks: Para or TableSpec."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list = []
        self.stack: list = []  # (tag, Fmt, style)
        self.skip = 0
        self.cur_para: Para | None = None
        self.tables: list = []  # stack of (TableSpec, current row, current cell, saved blocks)
        self.pre = 0

    # -- helpers --------------------------------------------------------------

    def fmt(self) -> Fmt:
        return self.stack[-1][1] if self.stack else Fmt()

    def target(self) -> list:
        if self.tables and self.tables[-1][2] is not None:
            return self.tables[-1][2].paras
        return self.blocks

    def ensure_para(self, st: dict | None = None) -> Para:
        if self.cur_para is None:
            f = self.fmt()
            p = Para(align=f.align, size=f.size, font=f.font)
            if st:
                mt = st.get("margin-top")
                mb = st.get("margin-bottom")
                m = st.get("margin")
                if m and not mt and not mb:
                    parts = m.split()
                    mt = parts[0]
                    mb = parts[2] if len(parts) >= 3 else parts[0]
                if mt is not None:
                    p.space_before = css_len(mt) or 0.0
                if mb is not None:
                    p.space_after = css_len(mb) or 0.0
            self.target().append(p)
            self.cur_para = p
        return self.cur_para

    def close_para(self):
        self.cur_para = None

    # -- parser callbacks ------------------------------------------------------

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = dict(attrs)
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip or tag in ("meta", "link", "img", "input", "col", "colgroup"):
            return
        st = parse_style(a.get("style"))
        if a.get("align"):
            st.setdefault("text-align", a["align"])
        if a.get("bgcolor"):
            st.setdefault("background-color", a["bgcolor"])
        f = self.fmt().with_style(tag, st)
        self.stack.append((tag, f, st))
        if tag == "table":
            self.close_para()
            self.tables.append([TableSpec(rows=[], style=st), None, None])
        elif tag == "tr" and self.tables:
            self.close_para()
            row = []
            self.tables[-1][0].rows.append(row)
            self.tables[-1][1] = row
        elif tag in ("td", "th") and self.tables:
            self.close_para()
            if self.tables[-1][1] is None:
                row = []
                self.tables[-1][0].rows.append(row)
                self.tables[-1][1] = row
            cell = CellSpec(paras=[], colspan=int(a.get("colspan") or 1), rowspan=int(a.get("rowspan") or 1),
                            style=st, header=(tag == "th"))
            self.tables[-1][1].append(cell)
            self.tables[-1][2] = cell
        elif tag == "br":
            p = self.ensure_para()
            p.runs.append(Run("\n", br=True))
        elif tag == "pre":
            self.pre += 1
            self.close_para()
        elif tag in BLOCK_TAGS:
            self.close_para()
            if tag in ("p", "div", "li", "blockquote") or tag in HEADING_SIZE:
                self.ensure_para(st)
                if tag == "li":
                    self.cur_para.runs.append(Run("\u2022 "))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        # pop the stack to the matching tag
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        if tag == "table" and self.tables:
            self.close_para()
            spec = self.tables.pop()[0]
            spec.rows = [r for r in spec.rows if r]
            if spec.rows:
                self.target().append(spec)
            self.close_para()
        elif tag == "tr" and self.tables:
            self.close_para()
            self.tables[-1][1] = None
            self.tables[-1][2] = None
        elif tag in ("td", "th") and self.tables:
            self.close_para()
            self.tables[-1][2] = None
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.close_para()
        elif tag in BLOCK_TAGS:
            self.close_para()

    def handle_data(self, data):
        if self.skip:
            return
        if not self.pre:
            data = re.sub(r"[ \t\r\n]+", " ", data)
            if data == " " and self.cur_para is None:
                return
            if self.cur_para is None:
                data = data.lstrip()
            if not data:
                return
        else:
            data = data.replace("\r\n", "\n")
        if self.tables and self.tables[-1][2] is None:
            # text directly in a table/row: ignore whitespace
            if not data.strip():
                return
        f = self.fmt()
        p = self.ensure_para()
        if self.pre and "\n" in data:
            parts = data.split("\n")
            for i, part in enumerate(parts):
                if i:
                    p.runs.append(Run("\n", br=True))
                if part:
                    p.runs.append(Run(part, f.bold, f.italic, f.underline, f.sub, f.sup, f.size, f.font, f.color))
            return
        p.runs.append(Run(data, f.bold, f.italic, f.underline, f.sub, f.sup, f.size, f.font, f.color))


def parse_html(html: str) -> list:
    p = Parser()
    p.feed(html)
    p.close()
    # drop trailing whitespace-only runs
    out = []
    for b in p.blocks:
        if isinstance(b, Para):
            for r in b.runs:
                r.text = r.text if r.br else r.text
            while b.runs and not b.runs[-1].br and not b.runs[-1].text.strip():
                b.runs.pop()
            if b.runs:
                b.runs[-1].text = b.runs[-1].text.rstrip() if not b.runs[-1].br else b.runs[-1].text
        out.append(b)
    return out


# --------------------------------------------------------------------------
# XML generation
# --------------------------------------------------------------------------

def _sub(parent, tag, **attrs):
    el = etree.SubElement(parent, w(tag))
    for k, v in attrs.items():
        el.set(W + k, str(v))
    return el


def _rpr(run: Run, para: Para, defaults: dict):
    rpr = etree.Element(w("rPr"))
    font = run.font or para.font or defaults.get("font")
    if font:
        _sub(rpr, "rFonts", ascii=font, hAnsi=font, cs=font)
    if run.bold:
        _sub(rpr, "b")
        _sub(rpr, "bCs")
    if run.italic:
        _sub(rpr, "i")
        _sub(rpr, "iCs")
    if run.color:
        _sub(rpr, "color", val=run.color)
    size = run.size or para.size or defaults.get("size")
    if size:
        half = int(round(size * 2))
        _sub(rpr, "sz", val=half)
        _sub(rpr, "szCs", val=half)
    if run.underline:
        _sub(rpr, "u", val="single")
    if run.sub:
        _sub(rpr, "vertAlign", val="subscript")
    elif run.sup:
        _sub(rpr, "vertAlign", val="superscript")
    return rpr if len(rpr) else None


def para_xml(para: Para, defaults: dict, in_cell=False) -> etree._Element:
    p = etree.Element(w("p"))
    ppr = _sub(p, "pPr")
    sb = para.space_before
    sa = para.space_after
    if in_cell and sb is None and sa is None:
        sb, sa = 0.0, 0.0
    if sb is not None or sa is not None:
        sp = _sub(ppr, "spacing")
        if sb is not None:
            sp.set(W + "before", str(int(round(sb * 20))))
        if sa is not None:
            sp.set(W + "after", str(int(round(sa * 20))))
        sp.set(W + "line", "240")
        sp.set(W + "lineRule", "auto")
    if in_cell:
        _sub(ppr, "ind", left=0, right=0, firstLine=0)
    align = para.align or defaults.get("align")
    if align:
        _sub(ppr, "jc", val=align)
    elif in_cell:
        _sub(ppr, "jc", val="left")
    mark = Run("", size=para.size, font=para.font)
    mrpr = _rpr(mark, para, defaults)
    if mrpr is not None:
        ppr.append(mrpr)
    if not len(ppr):
        p.remove(ppr)
    for run in para.runs:
        r = _sub(p, "r")
        rpr = _rpr(run, para, defaults)
        if rpr is not None:
            r.append(rpr)
        if run.br:
            _sub(r, "br")
        else:
            t = _sub(r, "t")
            t.text = run.text
            if run.text != run.text.strip() or "  " in run.text:
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return p


def _measure(text: str, size: float, bold: bool, font: str) -> float:
    from .layout.para import pango_context
    import gi
    gi.require_version("Pango", "1.0")
    from gi.repository import Pango
    layout = Pango.Layout.new(pango_context())
    fd = Pango.FontDescription()
    fd.set_family(font)
    fd.set_size(int(size * Pango.SCALE))
    fd.set_weight(Pango.Weight.BOLD if bold else Pango.Weight.NORMAL)
    layout.set_font_description(fd)
    layout.set_text(text, -1)
    return layout.get_size()[0] / Pango.SCALE


def _grid(spec: TableSpec):
    """Assign grid columns considering rowspans; returns number of columns."""
    occupied: dict[int, set] = {}
    ncols = 0
    for ri, row in enumerate(spec.rows):
        col = 0
        taken = occupied.get(ri, set())
        for cell in row:
            while col in taken:
                col += 1
            cell.col = col
            for k in range(1, cell.rowspan):
                occupied.setdefault(ri + k, set()).update(range(col, col + cell.colspan))
            col += cell.colspan
        ncols = max(ncols, col, max(taken, default=-1) + 1)
    return ncols


def _col_needs(spec, ncols, defaults):
    # -- column widths like the CSS/Word auto algorithm: each column has a
    # minimum (longest unbreakable word) and a maximum (longest line); the
    # available width is shared so that wrapping happens in the columns
    # that have the most to give (long descriptions), not in numbers.
    mins = [0.0] * ncols
    maxs = [0.0] * ncols
    spans = []
    for row in spec.rows:
        for cell in row:
            st = cell.style
            pad = (css_len(st.get("padding-left")) if st.get("padding-left") else None)
            padr = (css_len(st.get("padding-right")) if st.get("padding-right") else None)
            if pad is None or padr is None:
                pp = st.get("padding", "2pt 5pt").split()
                vals = [css_len(x) or 0.0 for x in pp]
                if len(vals) == 1:
                    vals = vals * 4
                elif len(vals) == 2:
                    vals = [vals[0], vals[1], vals[0], vals[1]]
                elif len(vals) == 3:
                    vals = [vals[0], vals[1], vals[2], vals[1]]
                pad = vals[3] if pad is None else pad
                padr = vals[1] if padr is None else padr
            cmin = cmax = 0.0
            for para in cell.paras:
                size = para.size or defaults.get("size") or 9.0
                font = para.font or defaults.get("font") or "Arial"
                bold = any(r.bold for r in para.runs) or cell.header
                rs = max((r.size for r in para.runs if r.size), default=size)
                for line in para.text().split("\n"):
                    if line.strip():
                        cmax = max(cmax, _measure(line.strip(), rs, bold, font))
                    for word in re.split(r"\s+", line):
                        if word:
                            cmin = max(cmin, _measure(word, rs, bold, font))
            extra = pad + padr + 1.5
            cmin += extra
            cmax += extra
            if cell.colspan == 1:
                mins[cell.col] = max(mins[cell.col], cmin)
                maxs[cell.col] = max(maxs[cell.col], cmax)
            else:
                spans.append((cell.col, cell.colspan, cmin, cmax))
    for col, span, cmin, cmax in spans:
        for arr, need_w in ((mins, cmin), (maxs, cmax)):
            have = sum(arr[col:col + span])
            if need_w > have:
                add = (need_w - have) / span
                for k in range(col, col + span):
                    arr[k] += add
    for i in range(ncols):
        mins[i] = max(mins[i], 8.0)
        maxs[i] = max(maxs[i], mins[i])
    return mins, maxs


def _min_total(spec, ncols, defaults):
    return sum(_col_needs(spec, ncols, defaults)[0])


def _scale_fonts(spec: TableSpec, factor: float, defaults: dict) -> dict:
    base = defaults.get("size") or 9.0
    d = dict(defaults)
    d["size"] = round(base * factor, 1)
    for row in spec.rows:
        for cell in row:
            fs = css_len(cell.style.get("font-size"))
            if fs:
                cell.style["font-size"] = "%.1fpt" % (fs * factor)
            for para in cell.paras:
                if para.size:
                    para.size = round(para.size * factor, 1)
                for r in para.runs:
                    if r.size:
                        r.size = round(r.size * factor, 1)
    return d


def table_xml(spec: TableSpec, avail_width: float, defaults: dict, max_width: float | None = None) -> etree._Element:
    ncols = _grid(spec)
    if ncols == 0:
        return None
    # if even the unbreakable words do not fit on the paper, shrink the
    # table's fonts once (like a scaled picture of the table would be)
    limit = max(avail_width, max_width or avail_width)
    smin = _min_total(spec, ncols, defaults)
    if smin > limit:
        factor = max(0.6, limit / smin * 0.98)
        defaults = _scale_fonts(spec, factor, defaults)
    tbl_border = css_border(spec.style.get("border"))
    collapse = spec.style.get("border-collapse", "").lower() == "collapse"
    mins, maxs = _col_needs(spec, ncols, defaults)
    smin, smax = sum(mins), sum(maxs)
    if smax <= avail_width:
        widths = maxs
    elif smin >= avail_width:
        # words would have to break: let the table run into the margin
        # (Word does the same) up to max_width, then give up and scale
        limit = max(avail_width, max_width or avail_width)
        if smin <= limit:
            widths = mins
        else:
            scale = limit / smin
            widths = [m * scale for m in mins]
    else:
        share = (avail_width - smin) / (smax - smin)
        widths = [mn + (mx - mn) * share for mn, mx in zip(mins, maxs)]
    widths = [round(x, 1) for x in widths]

    tbl = etree.Element(w("tbl"))
    tblpr = _sub(tbl, "tblPr")
    _sub(tblpr, "tblW", w=int(round(sum(widths) * 20)), type="dxa")
    if tbl_border:
        bw, bs, bc = tbl_border
        b = _sub(tblpr, "tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            _sub(b, side, val=bs, sz=int(round(bw * 8)), space=0, color=bc)
    _sub(tblpr, "tblLayout", type="fixed")
    mar = _sub(tblpr, "tblCellMar")
    _sub(mar, "left", w=0, type="dxa")
    _sub(mar, "right", w=0, type="dxa")
    _sub(tblpr, "tblLook", val="04A0", firstRow="1", lastRow="0", firstColumn="1", lastColumn="0", noHBand="0", noVBand="1")
    grid = _sub(tbl, "tblGrid")
    for wd in widths:
        _sub(grid, "gridCol", w=int(round(wd * 20)))

    # vertical merges: (row, col) -> "restart"/"continue"
    vmerge: dict = {}
    for ri, row in enumerate(spec.rows):
        for cell in row:
            if cell.rowspan > 1:
                vmerge[(ri, cell.col)] = ("restart", cell)
                for k in range(1, cell.rowspan):
                    vmerge[(ri + k, cell.col)] = ("continue", cell)

    for ri, row in enumerate(spec.rows):
        tr = _sub(tbl, "tr")
        if any(c.header for c in row) and ri == 0:
            trpr = _sub(tr, "trPr")
            _sub(trpr, "tblHeader")
        # build the cells in grid order, adding continuation cells for rowspans
        by_col = {c.col: c for c in row}
        col = 0
        while col < ncols:
            if col in by_col:
                cell = by_col[col]
                self_merge = vmerge.get((ri, col))
                tc = _cell_xml(cell, widths, defaults, tbl_border, collapse,
                               "restart" if self_merge and self_merge[0] == "restart" else None)
                tr.append(tc)
                col += cell.colspan
            elif (ri, col) in vmerge and vmerge[(ri, col)][0] == "continue":
                src = vmerge[(ri, col)][1]
                tc = _cell_xml(src, widths, defaults, tbl_border, collapse, "continue", empty=True)
                tr.append(tc)
                col += src.colspan
            else:
                empty = CellSpec(paras=[], style={})
                empty.col = col
                tr.append(_cell_xml(empty, widths, defaults, tbl_border, collapse, None))
                col += 1
    return tbl


def _cell_xml(cell: CellSpec, widths, defaults, tbl_border, collapse, vmerge, empty=False):
    tc = etree.Element(w("tc"))
    tcpr = _sub(tc, "tcPr")
    wd = sum(widths[cell.col:cell.col + cell.colspan])
    _sub(tcpr, "tcW", w=int(round(wd * 20)), type="dxa")
    if cell.colspan > 1:
        _sub(tcpr, "gridSpan", val=cell.colspan)
    if vmerge == "restart":
        _sub(tcpr, "vMerge", val="restart")
    elif vmerge == "continue":
        _sub(tcpr, "vMerge")
    st = cell.style
    borders = {}
    generic = css_border(st.get("border")) if "border" in st else ("inherit" if tbl_border else None)
    for side in ("top", "left", "bottom", "right"):
        v = st.get(f"border-{side}")
        if v is not None:
            borders[side] = css_border(v)
        elif "border" in st:
            borders[side] = generic
        elif tbl_border:
            borders[side] = tbl_border
        else:
            borders[side] = None
    if any(k in st for k in ("border", "border-top", "border-left", "border-bottom", "border-right")) or tbl_border:
        b = _sub(tcpr, "tcBorders")
        for side in ("top", "left", "bottom", "right"):
            bd = borders.get(side)
            if bd:
                _sub(b, side, val=bd[1], sz=int(round(bd[0] * 8)), space=0, color=bd[2])
            else:
                _sub(b, side, val="nil")
    bg = css_color(st.get("background-color") or st.get("background"))
    if bg:
        _sub(tcpr, "shd", val="clear", color="auto", fill=bg)
    # cell margins from padding
    pp = st.get("padding")
    pads = {}
    if pp:
        vals = [css_len(x) or 0.0 for x in pp.split()]
        if len(vals) == 1:
            vals = vals * 4
        elif len(vals) == 2:
            vals = [vals[0], vals[1], vals[0], vals[1]]
        elif len(vals) == 3:
            vals = [vals[0], vals[1], vals[2], vals[1]]
        pads = dict(zip(("top", "right", "bottom", "left"), vals))
    for side in ("top", "right", "bottom", "left"):
        v = st.get(f"padding-{side}")
        if v is not None:
            pads[side] = css_len(v) or 0.0
    if not pads:
        pads = {"top": 2.0, "right": 5.0, "bottom": 2.0, "left": 5.0}
    m = _sub(tcpr, "tcMar")
    for side in ("top", "left", "bottom", "right"):
        _sub(m, side, w=int(round(pads.get(side, 0.0) * 20)), type="dxa")
    va = st.get("vertical-align")
    if va in ("middle", "center"):
        _sub(tcpr, "vAlign", val="center")
    elif va == "bottom":
        _sub(tcpr, "vAlign", val="bottom")
    elif va == "top":
        _sub(tcpr, "vAlign", val="top")
    cell_defaults = dict(defaults)
    ta = st.get("text-align")
    if ta:
        cell_defaults["align"] = {"left": "left", "center": "center", "right": "right", "justify": "both"}.get(ta)
    elif cell.header:
        cell_defaults["align"] = "center"
    fs = css_len(st.get("font-size"))
    if fs:
        cell_defaults["size"] = fs
    ff = font_family(st.get("font-family"))
    if ff:
        cell_defaults["font"] = ff
    paras = [] if empty else cell.paras
    if not paras:
        p = Para()
        if cell.header:
            pass
        tc.append(para_xml(p, cell_defaults, in_cell=True))
    else:
        for para in paras:
            tc.append(para_xml(para, cell_defaults, in_cell=True))
    return tc


def html_to_blocks(html: str, avail_width: float, default_font: str | None = None,
                   default_size: float | None = None, max_width: float | None = None) -> list:
    """Returns a list of <w:p>/<w:tbl> elements."""
    defaults = {"font": default_font, "size": default_size}
    body_style = {}
    m = re.search(r"<body[^>]*style=\"([^\"]*)\"", html, re.I)
    if m:
        body_style = parse_style(m.group(1))
        if font_family(body_style.get("font-family")):
            defaults["font"] = font_family(body_style.get("font-family"))
        if css_len(body_style.get("font-size")):
            defaults["size"] = css_len(body_style.get("font-size"))
    blocks = parse_html(html)
    out = []
    prev_table = False
    for b in blocks:
        if isinstance(b, TableSpec):
            if prev_table:
                # Word needs a paragraph between two tables
                out.append(para_xml(Para(space_after=0.0, space_before=0.0), defaults))
            el = table_xml(b, avail_width, defaults, max_width)
            if el is not None:
                out.append(el)
                prev_table = True
        else:
            out.append(para_xml(b, defaults))
            prev_table = False
    if out and out[-1].tag == w("tbl"):
        out.append(para_xml(Para(space_after=0.0, space_before=0.0), defaults))
    return out
