"""Document -> pages.

Flow: body elements are grouped into sections; each section's blocks are
laid out at the section's text width (paragraph lines via ParaLayout,
tables as rows of cells holding nested blocks) and then poured into pages
line by line, respecting widow/orphan control, keep-with-next, keep-lines,
page breaks, footnotes and header/footer heights.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from ..docx.package import RT_FOOTER, RT_HEADER, R, W, Part, w
from ..docx.props import Border, ParaProps, RunProps, twips
from .para import ParaLayout
from .text import Collector, Image, ParaText

AUTO_SPACE = 14.0


# --------------------------------------------------------------------------
# sections
# --------------------------------------------------------------------------

@dataclass
class Section:
    page_w: float = 595.3
    page_h: float = 841.9
    m_top: float = 70.85
    m_bottom: float = 70.85
    m_left: float = 70.85
    m_right: float = 70.85
    m_header: float = 35.4
    m_footer: float = 35.4
    gutter: float = 0.0
    headers: dict = field(default_factory=dict)
    footers: dict = field(default_factory=dict)
    title_pg: bool = False
    start: str = "nextPage"
    pg_start: int | None = None
    cols: int = 1
    col_space: float = 36.0
    col_widths: list | None = None
    blocks: list = field(default_factory=list)
    landscape: bool = False
    vertical_align: str = "top"
    footnote_pr: dict = field(default_factory=dict)

    @property
    def text_width(self):
        return self.page_w - self.m_left - self.m_right - self.gutter

    def columns(self) -> list[tuple[float, float]]:
        """(x, width) per column."""
        tw = self.text_width
        if self.cols <= 1:
            return [(self.m_left + self.gutter, tw)]
        if self.col_widths:
            out = []
            x = self.m_left + self.gutter
            for cw, sp in self.col_widths:
                out.append((x, cw))
                x += cw + sp
            return out
        cw = (tw - self.col_space * (self.cols - 1)) / self.cols
        return [(self.m_left + self.gutter + i * (cw + self.col_space), cw) for i in range(self.cols)]


def parse_sectpr(sp: etree._Element | None, prev: Section | None, doc, part: Part) -> Section:
    s = Section()
    if prev is not None:
        s.headers = dict(prev.headers)
        s.footers = dict(prev.footers)
        for k in ("page_w", "page_h", "m_top", "m_bottom", "m_left", "m_right", "m_header",
                  "m_footer", "gutter", "cols", "col_space"):
            setattr(s, k, getattr(prev, k))
    if sp is None:
        return s
    pg = sp.find(w("pgSz"))
    if pg is not None:
        s.page_w = twips(pg.get(W + "w"), s.page_w)
        s.page_h = twips(pg.get(W + "h"), s.page_h)
        s.landscape = pg.get(W + "orient") == "landscape"
    mar = sp.find(w("pgMar"))
    if mar is not None:
        s.m_top = abs(twips(mar.get(W + "top"), s.m_top))
        s.m_bottom = abs(twips(mar.get(W + "bottom"), s.m_bottom))
        s.m_left = twips(mar.get(W + "left"), s.m_left)
        s.m_right = twips(mar.get(W + "right"), s.m_right)
        s.m_header = twips(mar.get(W + "header"), s.m_header)
        s.m_footer = twips(mar.get(W + "footer"), s.m_footer)
        s.gutter = twips(mar.get(W + "gutter"), 0.0)
    t = sp.find(w("type"))
    if t is not None:
        s.start = t.get(W + "val", "nextPage")
    s.title_pg = sp.find(w("titlePg")) is not None and \
        (sp.find(w("titlePg")).get(W + "val", "1") not in ("0", "false"))
    pn = sp.find(w("pgNumType"))
    if pn is not None and pn.get(W + "start") is not None:
        try:
            s.pg_start = int(pn.get(W + "start"))
        except ValueError:
            pass
    cols = sp.find(w("cols"))
    if cols is not None:
        try:
            s.cols = int(cols.get(W + "num", 1))
        except ValueError:
            s.cols = 1
        s.col_space = twips(cols.get(W + "space"), 36.0)
        cl = cols.findall(w("col"))
        if cl and cols.get(W + "equalWidth") in ("0", "false"):
            s.col_widths = [(twips(c.get(W + "w")), twips(c.get(W + "space"), 0.0)) for c in cl]
            s.cols = len(cl)
    va = sp.find(w("vAlign"))
    if va is not None:
        s.vertical_align = va.get(W + "val", "top")
    # explicit references replace inherited ones of the same type
    for ref in sp.findall(w("headerReference")):
        p = doc.pkg.part_for(part, ref.get(R + "id"))
        if p is not None:
            s.headers[ref.get(W + "type", "default")] = p
    for ref in sp.findall(w("footerReference")):
        p = doc.pkg.part_for(part, ref.get(R + "id"))
        if p is not None:
            s.footers[ref.get(W + "type", "default")] = p
    return s


# --------------------------------------------------------------------------
# blocks
# --------------------------------------------------------------------------

@dataclass
class ParaBlock:
    elem: etree._Element
    pl: ParaLayout
    pp: ParaProps
    space_before: float
    space_after: float
    page_break_before: bool = False
    forced_breaks: set = field(default_factory=set)  # line indexes that must start a new page
    section_end: bool = False
    part: Part | None = None

    @property
    def height(self):
        return self.space_before + self.pl.height + self.space_after

    @property
    def keep_next(self):
        return self.pp.keep_next

    @property
    def keep_lines(self):
        return self.pp.keep_lines


@dataclass
class Cell:
    elem: etree._Element
    x: float  # relative to table left
    width: float
    blocks: list
    margins: tuple  # top, left, bottom, right
    borders: dict
    shade: str | None
    valign: str
    grid_start: int
    grid_span: int
    vmerge: str | None  # "restart" | "continue" | None
    rowspan: int = 1
    content_height: float = 0.0


@dataclass
class Row:
    elem: etree._Element
    cells: list
    height: float
    min_height: float
    exact: bool
    cant_split: bool
    header: bool


@dataclass
class TableBlock:
    elem: etree._Element
    rows: list
    x: float  # offset from column left
    width: float
    part: Part | None = None

    @property
    def height(self):
        return sum(r.height for r in self.rows)

    keep_next = False
    keep_lines = False
    page_break_before = False
    space_before = 0.0
    space_after = 0.0


# --------------------------------------------------------------------------
# page model
# --------------------------------------------------------------------------

@dataclass
class PlacedLine:
    x: float  # column/cell left + line.x
    y: float  # line top on page
    col_x: float  # left edge of the flow the paragraph belongs to
    pl: ParaLayout
    line: object
    elem: etree._Element
    part: Part | None = None
    editable: bool = True


@dataclass
class Page:
    index: int
    number: int
    section: Section
    w: float
    h: float
    items: list = field(default_factory=list)
    behind: list = field(default_factory=list)
    front: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    columns: list = field(default_factory=list)
    body_top: float = 0.0
    body_bottom: float = 0.0
    footnotes: list = field(default_factory=list)  # (blocks) in order
    footnote_h: float = 0.0
    header_items: list = field(default_factory=list)
    footer_items: list = field(default_factory=list)
    page_count: int = 0


# --------------------------------------------------------------------------
# flow: elements -> blocks
# --------------------------------------------------------------------------

class Flow:
    def __init__(self, engine, part: Part, page_number=None, page_count=None, note_num=None):
        self.engine = engine
        self.doc = engine.doc
        self.styles = engine.doc.styles
        self.part = part
        self.page_number = page_number
        self.page_count = page_count
        self.note_num = note_num

    def blocks(self, elements, width: float, table_ctx=None) -> list:
        out = []
        for el in elements:
            if el.tag == w("p"):
                out.append(self.para(el, width, table_ctx))
            elif el.tag == w("tbl"):
                out.append(self.table(el, width))
            elif el.tag == w("sdt"):
                c = el.find(w("sdtContent"))
                if c is not None:
                    out.extend(self.blocks(list(c), width, table_ctx))
            elif el.tag in (w("customXml"), w("ins"), w("moveTo"), w("smartTag")):
                out.extend(self.blocks(list(el), width, table_ctx))
        # contextual spacing between paragraphs of the same style
        for a, b in zip(out, out[1:]):
            if isinstance(a, ParaBlock) and isinstance(b, ParaBlock):
                if a.pp.contextual_spacing and a.pp.style_id == b.pp.style_id:
                    a.space_after = 0.0
                if b.pp.contextual_spacing and a.pp.style_id == b.pp.style_id:
                    b.space_before = 0.0
        return out

    def para(self, el, width, table_ctx=None) -> ParaBlock:
        styles = self.styles
        pp, rp = styles.resolve_paragraph(el, table_ctx)
        label = None
        if pp.num_id and self.engine.numbering is not None:
            label = self.engine.numbering.next_label(pp.num_id, pp.num_level, rp)
            if label is not None and pp.num_level is not None:
                pass
        mark_rp = rp
        ppr = el.find(w("pPr"))
        if ppr is not None:
            mrpr = ppr.find(w("rPr"))
            if mrpr is not None:
                from dataclasses import replace
                mark_rp = replace(rp)
                styles.apply_rpr(mark_rp, mrpr)
        key = (el, round(width, 2), label.text if label else None,
               self.page_number if self.part is not self.doc.main else None,
               self.page_count if self.part is not self.doc.main else None, self.note_num)
        cached = self.doc.layout_cache.get(key)
        if cached is not None:
            pt, pl = cached
        else:
            coll = Collector(styles, self.doc.resolve_media, self.engine.note_lookup,
                             page_number=self.page_number, page_count=self.page_count)
            coll.note_num = self.note_num
            pt = coll.collect(el, rp, self.part)
            if not pt.text:
                base = mark_rp
            else:
                base = mark_rp
            pl = ParaLayout(pt, pp, base, width, label, styles.default_tab)
            self.doc.layout_cache[key] = (pt, pl)
        sb = AUTO_SPACE if pp.space_before_auto else pp.space_before
        sa = AUTO_SPACE if pp.space_after_auto else pp.space_after
        blk = ParaBlock(el, pl, pp, sb, sa, page_break_before=pp.page_break_before, part=self.part)
        if pt.has_page_break:
            idx = pt.page_break_before_index + pl.prefix_len
            # lines that start after the break character
            for ln in pl.lines:
                if ln.start > idx:
                    blk.forced_breaks.add(ln.index)
                    break
            else:
                blk.forced_breaks.add(len(pl.lines))  # break after the paragraph
        if ppr is not None and ppr.find(w("sectPr")) is not None:
            blk.section_end = True
        return blk

    # -- tables ----------------------------------------------------------------

    def table(self, tbl, width) -> TableBlock:
        styles = self.styles
        tblpr = tbl.find(w("tblPr"))
        style_id = None
        if tblpr is not None:
            st = tblpr.find(w("tblStyle"))
            if st is not None:
                style_id = st.get(W + "val")
        chain = styles.chain(style_id or styles.default_table)
        # merged table-level properties: borders, cell margins, para/run props
        borders: dict[str, Border] = {}
        cell_mar = [0.0, 5.4, 0.0, 5.4]  # top left bottom right
        tp = tr_ = None
        tpprs = []
        trprs = []
        for st in chain:
            spr = st.find(w("tblPr"))
            if spr is not None:
                self._read_borders(spr.find(w("tblBorders")), borders)
                self._read_margins(spr.find(w("tblCellMar")), cell_mar)
            p = st.find(w("pPr"))
            r = st.find(w("rPr"))
            if p is not None:
                tpprs.append(p)
            if r is not None:
                trprs.append(r)
        if tblpr is not None:
            self._read_borders(tblpr.find(w("tblBorders")), borders)
            self._read_margins(tblpr.find(w("tblCellMar")), cell_mar)
        table_ctx = (tpprs[-1] if tpprs else None, trprs[-1] if trprs else None)
        # table-style shading applies to all cells
        style_shade = None
        for st in chain:
            spr = st.find(w("tblPr"))
            if spr is not None and spr.find(w("shd")) is not None:
                style_shade = styles._shade(spr.find(w("shd")))
        # grid
        grid = [twips(g.get(W + "w")) for g in tbl.findall(w("tblGrid") + "/" + w("gridCol"))]
        rows_el = [r for r in tbl if r.tag == w("tr")]
        if not grid:
            ncols = max((self._row_span(r) for r in rows_el), default=1)
            grid = [width / ncols] * ncols
        if tblpr is not None:
            tw = tblpr.find(w("tblW"))
            if tw is not None and tw.get(W + "type") == "pct":
                try:
                    v = tw.get(W + "w", "0").rstrip("%")
                    pct = float(v) / (100.0 if "%" in tw.get(W + "w", "") else 5000.0)
                    total = sum(grid)
                    if total > 0 and pct > 0:
                        target = width * pct
                        grid = [g * target / total for g in grid]
                except ValueError:
                    pass
        total_w = sum(grid)
        # indent and alignment
        x = 0.0
        if tblpr is not None:
            ind = tblpr.find(w("tblInd"))
            if ind is not None:
                x = twips(ind.get(W + "w"))
            jc = tblpr.find(w("jc"))
            if jc is not None:
                v = jc.get(W + "val")
                if v == "center":
                    x = (width - total_w) / 2
                elif v in ("right", "end"):
                    x = width - total_w
        if self.doc.compat_mode < 15 and x == 0.0:
            x = -cell_mar[1]
        elif self.doc.compat_mode < 15:
            x -= cell_mar[1]
        # rows
        rows: list[Row] = []
        col_x = [0.0]
        for g in grid:
            col_x.append(col_x[-1] + g)
        for ri, tr in enumerate(rows_el):
            trpr = tr.find(w("trPr"))
            min_h = 0.0
            exact = False
            cant = False
            header = False
            if trpr is not None:
                th = trpr.find(w("trHeight"))
                if th is not None:
                    min_h = twips(th.get(W + "val"))
                    exact = th.get(W + "hRule") == "exact"
                cant = trpr.find(w("cantSplit")) is not None
                header = trpr.find(w("tblHeader")) is not None
            cells: list[Cell] = []
            gi = 0
            # gridBefore
            if trpr is not None:
                gb = trpr.find(w("gridBefore"))
                if gb is not None:
                    try:
                        gi = int(gb.get(W + "val", 0))
                    except ValueError:
                        pass
            for tc in tr:
                if tc.tag == w("sdt"):
                    c = tc.find(w("sdtContent"))
                    tcs = [t for t in c] if c is not None else []
                else:
                    tcs = [tc]
                for tc2 in tcs:
                    if tc2.tag != w("tc"):
                        continue
                    tcpr = tc2.find(w("tcPr"))
                    span = 1
                    vm = None
                    cb = dict(borders)
                    shade = style_shade
                    mar = list(cell_mar)
                    valign = "top"
                    if tcpr is not None:
                        gs = tcpr.find(w("gridSpan"))
                        if gs is not None:
                            try:
                                span = max(1, int(gs.get(W + "val", 1)))
                            except ValueError:
                                pass
                        v = tcpr.find(w("vMerge"))
                        if v is not None:
                            vm = v.get(W + "val", "continue")
                        self._read_borders(tcpr.find(w("tcBorders")), cb, cell=True)
                        shd = tcpr.find(w("shd"))
                        if shd is not None:
                            shade = styles._shade(shd) or shade
                        self._read_margins(tcpr.find(w("tcMar")), mar)
                        va = tcpr.find(w("vAlign"))
                        if va is not None:
                            valign = va.get(W + "val", "top")
                    if gi >= len(grid):
                        cw = grid[-1] if grid else 50.0
                        cx = col_x[-1]
                    else:
                        end = min(len(grid), gi + span)
                        cx = col_x[gi]
                        cw = col_x[end] - col_x[gi]
                    inner_w = max(5.0, cw - mar[1] - mar[3])
                    content = [c for c in tc2 if c.tag in (w("p"), w("tbl"), w("sdt"))]
                    blocks = self.blocks(content, inner_w, table_ctx)
                    cell = Cell(tc2, cx, cw, blocks, tuple(mar), cb, shade, valign, gi, span, vm)
                    cell.content_height = sum(b.height for b in blocks)
                    cells.append(cell)
                    gi += span
            rows.append(Row(tr, cells, 0.0, min_h, exact, cant, header))
        # vertical merges: a restart cell spans following continue cells in the same column
        for ri, row in enumerate(rows):
            for cell in row.cells:
                if cell.vmerge == "restart":
                    n = 1
                    for nxt in rows[ri + 1:]:
                        hit = next((c for c in nxt.cells if c.grid_start == cell.grid_start and c.vmerge == "continue"), None)
                        if hit is None:
                            break
                        n += 1
                    cell.rowspan = n
        # row heights from cells that do not span
        for row in rows:
            h = row.min_height
            for cell in row.cells:
                if cell.vmerge == "continue" or cell.rowspan > 1:
                    continue
                h = max(h, cell.content_height + cell.margins[0] + cell.margins[2])
            if row.exact and row.min_height > 0:
                h = row.min_height
            row.height = max(h, 2.0)
        # spanning cells may need more room: grow the last spanned row
        for ri, row in enumerate(rows):
            for cell in row.cells:
                if cell.rowspan > 1:
                    have = sum(r.height for r in rows[ri:ri + cell.rowspan])
                    need = cell.content_height + cell.margins[0] + cell.margins[2]
                    if need > have:
                        rows[ri + cell.rowspan - 1].height += need - have
        # interior borders: top/left of interior cells use insideH/insideV
        self._apply_inside_borders(rows, borders, len(grid))
        return TableBlock(tbl, rows, x, total_w, part=self.part)

    @staticmethod
    def _row_span(tr) -> int:
        n = 0
        for tc in tr.iter(w("tc")):
            gs = tc.find(w("tcPr") + "/" + w("gridSpan"))
            try:
                n += int(gs.get(W + "val")) if gs is not None else 1
            except ValueError:
                n += 1
        return n

    def _read_borders(self, el, out: dict, cell=False):
        if el is None:
            return
        for side in ("top", "left", "bottom", "right", "insideH", "insideV", "start", "end"):
            e = el.find(w(side))
            if e is not None:
                k = {"start": "left", "end": "right"}.get(side, side)
                out[k] = self.styles._border(e)
                if cell:
                    out[k + "_explicit"] = True

    @staticmethod
    def _read_margins(el, out: list):
        if el is None:
            return
        for i, side in enumerate(("top", "left", "bottom", "right")):
            e = el.find(w(side))
            if e is None and side in ("left", "right"):
                e = el.find(w("start" if side == "left" else "end"))
            if e is not None and e.get(W + "type", "dxa") == "dxa":
                out[i] = twips(e.get(W + "w"))

    @staticmethod
    def _apply_inside_borders(rows, tbl_borders, ncols):
        nrows = len(rows)
        for ri, row in enumerate(rows):
            for cell in row.cells:
                b = cell.borders
                last_row = ri + cell.rowspan >= nrows
                if ri > 0 and not b.get("top_explicit"):
                    if "insideH" in tbl_borders:
                        b["top"] = tbl_borders["insideH"]
                if not last_row and not b.get("bottom_explicit"):
                    if "insideH" in tbl_borders:
                        b["bottom"] = tbl_borders["insideH"]
                if cell.grid_start > 0 and not b.get("left_explicit"):
                    if "insideV" in tbl_borders:
                        b["left"] = tbl_borders["insideV"]
                if cell.grid_start + cell.grid_span < ncols and not b.get("right_explicit"):
                    if "insideV" in tbl_borders:
                        b["right"] = tbl_borders["insideV"]


# --------------------------------------------------------------------------
# engine: sections + pagination
# --------------------------------------------------------------------------

class Engine:
    def __init__(self, doc):
        self.doc = doc
        self.pages: list[Page] = []
        self.numbering = doc.numbering
        self._notes = {}
        self._note_numbers = {}
        doc.compat_mode = doc.settings_compat_mode()

    # -- notes -----------------------------------------------------------------

    def note_lookup(self, kind, nid):
        el = self._notes.get((kind, nid))
        num = self._note_numbers.get((kind, nid), 0)
        return el, num

    def _number_notes(self):
        self._notes = {}
        self._note_numbers = {}
        for kind in ("footnote", "endnote"):
            for nid, el in self.doc.note_elements(kind).items():
                self._notes[(kind, nid)] = el
        n_f = n_e = 0
        tag_f, tag_e = w("footnoteReference"), w("endnoteReference")
        for el in self.doc.body.iter(tag_f, tag_e):
            nid = el.get(W + "id")
            if el.tag == tag_f:
                if el.get(W + "customMarkFollows") == "1":
                    continue
                n_f += 1
                self._note_numbers[("footnote", nid)] = n_f
            else:
                n_e += 1
                self._note_numbers[("endnote", nid)] = n_e

    # -- sections ----------------------------------------------------------------

    def sections(self) -> list[Section]:
        doc = self.doc
        blocks = doc.body_blocks()
        sections = []
        cur: list = []
        prev = None
        for el in blocks:
            cur.append(el)
            if el.tag == w("p"):
                ppr = el.find(w("pPr"))
                sp = ppr.find(w("sectPr")) if ppr is not None else None
                if sp is not None:
                    s = parse_sectpr(sp, prev, doc, doc.main)
                    s.blocks = cur
                    sections.append(s)
                    prev = s
                    cur = []
        s = parse_sectpr(doc.final_sectpr(), prev, doc, doc.main)
        s.blocks = cur
        sections.append(s)
        return sections

    # -- main entry ----------------------------------------------------------------

    def layout(self) -> list[Page]:
        self.numbering.reset()
        self._number_notes()
        self.pages = []
        self._page = None
        self._col = 0
        self._y = 0.0
        self._page_number = 0
        self._placed_para_in_col = 0
        self._first_page_of_doc = True
        self._hard_break = True
        sections = self.sections()
        self._note_cache = {}
        for si, sec in enumerate(sections):
            self._section = sec
            flow = Flow(self, self.doc.main)
            blocks = flow.blocks(sec.blocks, sec.text_width)
            new_page = si == 0 or sec.start != "continuous" or self._page is None
            if new_page:
                self._new_page(sec)
            else:
                # continuous: switch geometry on the current page from here
                self._page.section = sec
                self._page.columns = sec.columns()
                self._col = 0
            self._hard_break = True
            self._place_blocks(blocks)
        # final pass: headers and footers with the true page count
        total = len(self.pages)
        for p in self.pages:
            p.page_count = total
            self._layout_header_footer(p, final=True)
        return self.pages

    # -- pages ----------------------------------------------------------------------

    def _new_page(self, sec: Section | None = None):
        sec = sec or self._section
        if self._page is None or sec is not self._page.section or True:
            pass
        if self.pages and sec.pg_start is not None and (self._page is None or self._page.section is not sec):
            self._page_number = sec.pg_start
        elif not self.pages and sec.pg_start is not None:
            self._page_number = sec.pg_start
        else:
            self._page_number += 1
        page = Page(index=len(self.pages), number=self._page_number, section=sec, w=sec.page_w, h=sec.page_h)
        page.columns = sec.columns()
        self.pages.append(page)
        self._page = page
        self._col = 0
        self._layout_header_footer(page, final=False)
        self._y = page.body_top
        self._placed_para_in_col = 0
        self._col_start_y = self._y
        return page

    def _layout_header_footer(self, page: Page, final: bool):
        sec = page.section
        kind = "default"
        first_of_section = page.index == 0 or self.pages[page.index - 1].section is not sec
        if sec.title_pg and first_of_section and "first" in sec.headers | sec.footers:
            kind = "first"
        elif self.doc.even_odd_headers() and page.number % 2 == 0 and ("even" in sec.headers or "even" in sec.footers):
            kind = "even"
        page.header_items = []
        page.footer_items = []
        width = sec.text_width
        count = page.page_count if final else None
        hpart = sec.headers.get(kind) or (sec.headers.get("default") if kind != "first" or not sec.title_pg else None)
        if kind == "first" and sec.title_pg and "first" not in sec.headers:
            hpart = None
        fpart = sec.footers.get(kind) or (sec.footers.get("default") if kind != "first" or not sec.title_pg else None)
        if kind == "first" and sec.title_pg and "first" not in sec.footers:
            fpart = None
        body_top = sec.m_top
        body_bottom = sec.page_h - sec.m_bottom
        if hpart is not None:
            flow = Flow(self, hpart, page_number=page.number, page_count=count)
            blocks = flow.blocks([c for c in hpart.root if c.tag in (w("p"), w("tbl"), w("sdt"))], width)
            h = self._emit_blocks(page.header_items, blocks, sec.m_left + sec.gutter, sec.m_header, page,
                                  editable=False, part=hpart)
            body_top = max(body_top, sec.m_header + h)
        if fpart is not None:
            flow = Flow(self, fpart, page_number=page.number, page_count=count)
            blocks = flow.blocks([c for c in fpart.root if c.tag in (w("p"), w("tbl"), w("sdt"))], width)
            tmp: list = []
            h = self._emit_blocks(tmp, blocks, sec.m_left + sec.gutter, 0.0, page, editable=False, part=fpart,
                                  lines_out=None)
            top = sec.page_h - sec.m_footer - h
            page.footer_items = []
            self._emit_blocks(page.footer_items, blocks, sec.m_left + sec.gutter, top, page,
                              editable=False, part=fpart)
            body_bottom = min(body_bottom, top)
        if not final:
            page.body_top = body_top
            page.body_bottom = body_bottom

    def _col_rect(self):
        page = self._page
        x, wdt = page.columns[self._col]
        return x, wdt

    def _col_bottom(self):
        return self._page.body_bottom - self._page.footnote_h

    def _new_column(self):
        if self._col + 1 < len(self._page.columns):
            self._col += 1
            self._y = self._page.body_top
            self._placed_para_in_col = 0
        else:
            self._new_page()
        self._hard_break = False

    # -- block placement ------------------------------------------------------------

    def _snapshot(self):
        p = self._page
        return (len(self.pages), self._col, self._y, len(p.items), len(p.lines), len(p.behind),
                len(p.front), len(p.footnotes), p.footnote_h, self._placed_para_in_col, self._page_number,
                self._hard_break)

    def _restore(self, snap):
        npages, col, y, ni, nl, nb, nf, nfn, fh, ppc, pn, hb = snap
        del self.pages[npages:]
        self._page = self.pages[-1]
        p = self._page
        del p.items[ni:]
        del p.lines[nl:]
        del p.behind[nb:]
        del p.front[nf:]
        del p.footnotes[nfn:]
        p.footnote_h = fh
        self._col, self._y, self._placed_para_in_col = col, y, ppc
        self._page_number = pn
        self._hard_break = hb

    def _place_blocks(self, blocks):
        i = 0
        n = len(blocks)
        keep_start = None  # (block index, snapshot) where a keep-with-next chain began
        while i < n:
            b = blocks[i]
            if b.keep_next and keep_start is None:
                keep_start = (i, self._snapshot())
            before_pages = len(self.pages)
            before_col = self._col
            moved = self._place_block(b, needs_keep=(i > 0 and blocks[i - 1].keep_next))
            if moved and keep_start is not None and keep_start[0] < i:
                # the block after a keep-with-next chain moved to a new column:
                # move the chain along with it (unless it began the column)
                start_i, snap = keep_start
                snap_pages, snap_col, snap_y = snap[0], snap[1], snap[2]
                chain_began_column = snap_y <= self.pages[snap_pages - 1].body_top + 0.01
                if not chain_began_column and len(self.pages) - snap_pages <= 1:
                    self._restore(snap)
                    self._new_column()
                    keep_start = None
                    i = start_i
                    continue
            if not b.keep_next:
                keep_start = None
            elif keep_start is None:
                keep_start = (i, self._snapshot())
            i += 1

    def _place_block(self, b, needs_keep=False) -> bool:
        """Place a block; returns True if it had to start on a new column."""
        if isinstance(b, ParaBlock):
            return self._place_para(b)
        if isinstance(b, TableBlock):
            return self._place_table(b)
        return False

    def _place_para(self, b: ParaBlock) -> bool:
        moved = False
        page = self._page
        if b.page_break_before and self._placed_para_in_col > 0:
            self._new_column()
            self._hard_break = True
            moved = True
        pl = b.pl
        lines = pl.lines
        nlines = len(lines)
        i = 0
        col_x, col_w = self._col_rect()
        # floats anchored to this paragraph: position on first placement
        floats = list(pl.pt.floats)
        while True:
            bottom = self._col_bottom()
            avail = bottom - self._y
            sb = b.space_before
            if i == 0 and self._placed_para_in_col == 0 and not self._hard_break and not self._first_page_of_doc:
                sb = 0.0
            if i == 0 and self._placed_para_in_col == 0 and self._page.index == 0 and self._col == 0:
                pass
            remaining = nlines - i
            # how many lines fit
            h = sb if i == 0 else 0.0
            fit = 0
            notes_h = 0.0
            for k in range(i, nlines):
                ln = lines[k]
                extra = 0.0
                if ln.notes:
                    extra = self._notes_height(ln.notes, page)
                if h + ln.height + extra + notes_h > avail + 0.01:
                    break
                if k in b.forced_breaks and k > i:
                    break
                h += ln.height
                notes_h += extra
                fit += 1
                if k + 1 in b.forced_breaks:
                    break
            forced = fit < remaining and (i + fit) in b.forced_breaks
            if not forced and fit < remaining:
                if b.keep_lines:
                    fit = 0
                elif b.pp.widow_control and nlines > 1:
                    if fit == 1:
                        fit = 0
                    elif remaining - fit == 1 and fit > 1:
                        fit -= 1
            if fit == 0 and remaining > 0:
                if self._placed_para_in_col == 0 or (i > 0 and self._y <= self._page.body_top + 0.01):
                    # nothing else on this column: place what physically fits
                    h = sb if i == 0 else 0.0
                    for k in range(i, nlines):
                        if h + lines[k].height > avail + 0.01 and fit > 0:
                            break
                        h += lines[k].height
                        fit += 1
                        if k + 1 in b.forced_breaks:
                            break
                    fit = max(fit, 1)
                else:
                    self._new_column()
                    moved = moved or i == 0
                    page = self._page
                    col_x, col_w = self._col_rect()
                    continue
            # emit lines i .. i+fit
            y = self._y + (sb if i == 0 else 0.0)
            if i == 0 and floats:
                y = self._place_floats(b, floats, col_x, col_w, y)
                floats = []
            self._emit_para_lines(page.items, page.lines, b, i, i + fit, col_x, y, page, part=b.part)
            for k in range(i, i + fit):
                for note, num in lines[k].notes:
                    self._add_footnote(page, note, num)
            self._y = y + sum(lines[k].height for k in range(i, i + fit))
            i += fit
            self._placed_para_in_col += 1
            self._first_page_of_doc = False
            if i < nlines:
                self._new_column()
                if (i in b.forced_breaks):
                    self._hard_break = True
                page = self._page
                col_x, col_w = self._col_rect()
                continue
            break
        self._y += b.space_after
        if nlines in b.forced_breaks:
            self._new_column()
            self._hard_break = True
        elif b.section_end:
            pass
        else:
            self._hard_break = False
        return moved

    def _place_table(self, t: TableBlock) -> bool:
        moved = False
        page = self._page
        col_x, col_w = self._col_rect()
        header_rows = [r for r in t.rows if r.header]
        first_on_col = True
        for ri, row in enumerate(t.rows):
            bottom = self._col_bottom()
            if self._y + row.height > bottom + 0.01 and self._placed_para_in_col > 0:
                self._new_column()
                moved = moved or ri == 0
                page = self._page
                col_x, col_w = self._col_rect()
                if header_rows and ri > 0 and not row.header:
                    for hr in header_rows:
                        self._emit_row(page.items, page.lines, t, hr, col_x + t.x, self._y, page, part=t.part)
                        self._y += hr.height
            self._emit_row(page.items, page.lines, t, row, col_x + t.x, self._y, page, part=t.part)
            self._y += row.height
            self._placed_para_in_col += 1
            self._first_page_of_doc = False
        self._hard_break = False
        return moved

    # -- floats ------------------------------------------------------------------------

    def _place_floats(self, b: ParaBlock, floats: list[Image], col_x, col_w, y) -> float:
        page = self._page
        sec = page.section
        for img in floats:
            a = img.anchor or {}
            rel_h = a.get("h_rel", "column")
            if rel_h == "page":
                base_x = 0.0
                ref_w = page.w
            elif rel_h in ("margin", "column", "character", "leftMargin"):
                base_x = col_x if rel_h != "margin" else sec.m_left + sec.gutter
                ref_w = col_w if rel_h != "margin" else sec.text_width
            elif rel_h == "rightMargin":
                base_x = page.w - sec.m_right
                ref_w = sec.m_right
            else:
                base_x = col_x
                ref_w = col_w
            x = base_x + a.get("x", 0.0)
            if a.get("h_align"):
                al = a["h_align"]
                if al == "center":
                    x = base_x + (ref_w - img.width) / 2
                elif al in ("right", "outside"):
                    x = base_x + ref_w - img.width
                else:
                    x = base_x
            rel_v = a.get("v_rel", "paragraph")
            if rel_v == "page":
                base_y = 0.0
                ref_h = page.h
            elif rel_v == "margin":
                base_y = page.body_top
                ref_h = page.body_bottom - page.body_top
            elif rel_v == "topMargin":
                base_y = 0.0
                ref_h = sec.m_top
            elif rel_v == "bottomMargin":
                base_y = page.h - sec.m_bottom
                ref_h = sec.m_bottom
            else:
                base_y = y
                ref_h = 0.0
            yy = base_y + a.get("y", 0.0)
            if a.get("v_align"):
                al = a["v_align"]
                if al == "center":
                    yy = base_y + (ref_h - img.height) / 2
                elif al in ("bottom", "outside"):
                    yy = base_y + ref_h - img.height
                else:
                    yy = base_y
            item = ("image", img, x, yy, img.width, img.height)
            if a.get("behind"):
                page.behind.append(item)
            else:
                page.front.append(item)
            if img.textbox is not None:
                self._emit_textbox(page.front, img, x, yy)
            if a.get("wrap") == "topandbottom" and rel_v in ("paragraph", "line"):
                y = yy + img.height + a.get("dist_b", 0.0)
            elif a.get("wrap") == "topAndBottom":
                y = yy + img.height + a.get("dist_b", 0.0)
        return y

    def _emit_textbox(self, out, img: Image, x, y):
        content = img.textbox
        if content is None:
            return
        flow = Flow(self, self.doc.main)
        inner_w = max(10.0, img.width - 10.0)
        blocks = flow.blocks([c for c in content if c.tag in (w("p"), w("tbl"), w("sdt"))], inner_w)
        items: list = []
        self._emit_blocks(items, blocks, x + 5.0, y + 3.6, self._page, editable=False, part=self.doc.main)
        out.append(("group", items))

    # -- footnotes ----------------------------------------------------------------------

    def _note_blocks(self, note, num):
        key = (note, num, round(self._section.text_width, 2))
        if key in self._note_cache:
            return self._note_cache[key]
        part = self.doc.note_part("footnote")
        flow = Flow(self, part, note_num=num)
        blocks = flow.blocks([c for c in note if c.tag in (w("p"), w("tbl"), w("sdt"))], self._section.text_width)
        self._note_cache[key] = blocks
        return blocks

    def _notes_height(self, notes, page) -> float:
        h = 0.0
        for note, num in notes:
            if any(n is note for n, _ in page.footnotes):
                continue
            h += sum(b.height for b in self._note_blocks(note, num))
        if h > 0 and not page.footnotes:
            h += 12.0  # separator line + gap
        return h

    def _add_footnote(self, page, note, num):
        if any(n is note for n, _ in page.footnotes):
            return
        blocks = self._note_blocks(note, num)
        h = sum(b.height for b in blocks)
        if not page.footnotes:
            h += 12.0
        page.footnotes.append((note, blocks))
        page.footnote_h += h
        self._render_footnotes(page)

    def _render_footnotes(self, page):
        # footnotes are redrawn from scratch each time one is added
        page.items = [it for it in page.items if not (it[0] == "note")]
        page.lines = [ln for ln in page.lines if not getattr(ln, "footnote", False)]
        sec = page.section
        x = sec.m_left + sec.gutter
        y = page.body_bottom - page.footnote_h + 4.0
        items: list = []
        items.append(("hline", x, y, x + sec.text_width / 3, y, 0.5, "000000"))
        y += 8.0
        lines_out: list = []
        for note, blocks in page.footnotes:
            h = self._emit_blocks(items, blocks, x, y, page, editable=False, part=self.doc.note_part("footnote"),
                                  lines_out=lines_out)
            y += h
        for ln in lines_out:
            ln.footnote = True
        page.items.append(("note", items))
        page.lines.extend(lines_out)

    # -- emission --------------------------------------------------------------------------

    def _emit_blocks(self, items, blocks, x, y, page, editable=True, part=None, lines_out=None) -> float:
        """Emit blocks without pagination (cells, headers, footers). Returns height."""
        y0 = y
        lines_out = page.lines if lines_out is None and editable else (lines_out if lines_out is not None else [])
        for b in blocks:
            if isinstance(b, ParaBlock):
                yy = y + b.space_before
                if b.pl.pt.floats:
                    yy = self._place_floats(b, list(b.pl.pt.floats), x, b.pl.width, yy)
                self._emit_para_lines(items, lines_out, b, 0, len(b.pl.lines), x, yy, page, editable=editable, part=part)
                y = yy + b.pl.height + b.space_after
            elif isinstance(b, TableBlock):
                for row in b.rows:
                    self._emit_row(items, lines_out, b, row, x + b.x, y, page, editable=editable, part=part)
                    y += row.height
        return y - y0

    def _emit_para_lines(self, items, lines_out, b: ParaBlock, i0, i1, col_x, y, page, editable=True, part=None):
        pl = b.pl
        pp = b.pp
        lines = pl.lines[i0:i1]
        if not lines:
            return
        total_h = sum(ln.height for ln in lines)
        left = col_x + pp.ind_left
        right = col_x + pl.width - pp.ind_right
        if pp.shade:
            items.append(("rect", left, y, right - left, total_h, pp.shade))
        # paragraph borders
        bd = pp.borders
        if bd:
            top = bd.get("top")
            bottom = bd.get("bottom")
            lft = bd.get("left")
            rgt = bd.get("right")
            if top and top.style not in ("none", "nil") and i0 == 0:
                yy = y - top.space - top.width / 2
                items.append(("hline", left - (lft.space if lft else 0), yy, right + (rgt.space if rgt else 0), yy, top.width, top.color or "000000"))
            if bottom and bottom.style not in ("none", "nil") and i1 == len(pl.lines):
                yy = y + total_h + bottom.space + bottom.width / 2
                items.append(("hline", left - (lft.space if lft else 0), yy, right + (rgt.space if rgt else 0), yy, bottom.width, bottom.color or "000000"))
            if lft and lft.style not in ("none", "nil"):
                xx = left - lft.space - lft.width / 2
                items.append(("hline", xx, y, xx, y + total_h, lft.width, lft.color or "000000"))
            if rgt and rgt.style not in ("none", "nil"):
                xx = right + rgt.space + rgt.width / 2
                items.append(("hline", xx, y, xx, y + total_h, rgt.width, rgt.color or "000000"))
        yy = y
        for ln in lines:
            placed = PlacedLine(x=col_x + ln.x, y=yy, col_x=col_x, pl=pl, line=ln, elem=b.elem, part=part,
                                editable=editable)
            items.append(("text", placed))
            lines_out.append(placed)
            for it in ln.items:
                if it.kind == "image":
                    items.append(("image", it.data, col_x + it.x, yy + it.y, it.w, it.h))
                    img = it.data
                    if img.textbox is not None:
                        self._emit_textbox(items, img, col_x + it.x, yy + it.y)
                elif it.kind == "leader":
                    items.append(("leader", col_x + it.x, yy + it.y, it.w, it.data))
            yy += ln.height

    def _emit_row(self, items, lines_out, t: TableBlock, row: Row, x, y, page, editable=True, part=None):
        rows = t.rows
        ri = rows.index(row)
        for cell in row.cells:
            if cell.vmerge == "continue":
                continue
            cx = x + cell.x
            ch = sum(r.height for r in rows[ri:ri + cell.rowspan])
            if cell.shade:
                items.append(("rect", cx, y, cell.width, ch, cell.shade))
            # content
            inner_h = cell.content_height
            top, lft, bot, rgt = cell.margins
            cy = y + top
            if cell.valign == "center":
                cy = y + (ch - inner_h) / 2
            elif cell.valign == "bottom":
                cy = y + ch - bot - inner_h
            cy = max(cy, y + top)
            self._emit_blocks(items, cell.blocks, cx + lft, cy, page, editable=editable, part=part,
                              lines_out=lines_out)
            # borders
            b = cell.borders
            for side, (x1, y1, x2, y2) in (
                ("top", (cx, y, cx + cell.width, y)),
                ("bottom", (cx, y + ch, cx + cell.width, y + ch)),
                ("left", (cx, y, cx, y + ch)),
                ("right", (cx + cell.width, y, cx + cell.width, y + ch)),
            ):
                bd = b.get(side)
                if bd and bd.style not in ("none", "nil") and bd.width > 0:
                    items.append(("hline", x1, y1, x2, y2, bd.width, bd.color or "000000", bd.style))
