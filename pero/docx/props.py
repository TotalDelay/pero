"""Resolved formatting.

Word stores formatting as layers: document defaults, then a style and its
parents, then numbering level properties, then the paragraph's own
properties, then the run style, then the run's own properties. Every layer
may set any subset. This module walks the layers and returns plain
dataclasses the layout engine can use directly.

All lengths are in points. Font sizes in points. Colours as "rrggbb" or None.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import lru_cache

from lxml import etree

from .package import NS, W, A, Package, Part, w

TWIP = 1 / 20.0  # twips -> points
EMU = 1 / 12700.0  # EMU -> points


def twips(v, default=0.0):
    try:
        return int(v) * TWIP
    except (TypeError, ValueError):
        return default


def _bool(el, tag) -> bool | None:
    e = el.find(w(tag))
    if e is None:
        return None
    v = e.get(W + "val")
    return v not in ("0", "false", "off")


def _val(el, tag, attr="val"):
    e = el.find(w(tag))
    return None if e is None else e.get(W + attr)


@dataclass
class Tab:
    pos: float  # points from paragraph left edge
    align: str = "left"  # left|center|right|decimal|bar|clear
    leader: str = "none"  # none|dot|hyphen|underscore|heavy|middleDot


@dataclass
class Border:
    style: str = "none"
    width: float = 0.0  # points
    color: str | None = None
    space: float = 0.0


@dataclass
class ParaProps:
    style_id: str | None = None
    align: str = "left"  # left|center|right|both|distribute
    ind_left: float = 0.0
    ind_right: float = 0.0
    ind_first: float = 0.0  # positive first line, negative hanging
    space_before: float = 0.0
    space_after: float = 0.0
    space_before_auto: bool = False
    space_after_auto: bool = False
    line: float = 240.0
    line_rule: str = "auto"  # auto|exact|atLeast
    tabs: list[Tab] = field(default_factory=list)
    keep_next: bool = False
    keep_lines: bool = False
    page_break_before: bool = False
    widow_control: bool = True
    num_id: str | None = None
    num_level: int = 0
    shade: str | None = None
    borders: dict[str, Border] = field(default_factory=dict)
    outline_level: int | None = None
    contextual_spacing: bool = False
    rtl: bool = False


@dataclass
class RunProps:
    font: str = "Times New Roman"
    size: float = 10.0
    bold: bool = False
    italic: bool = False
    underline: str | None = None
    strike: bool = False
    dstrike: bool = False
    color: str | None = None
    highlight: str | None = None
    shade: str | None = None
    vert_align: str = "baseline"  # baseline|superscript|subscript
    caps: bool = False
    small_caps: bool = False
    hidden: bool = False
    spacing: float = 0.0  # character spacing, points
    rtl: bool = False
    style_id: str | None = None

    def key(self):
        return (self.font, self.size, self.bold, self.italic, self.underline, self.strike,
                self.dstrike, self.color, self.highlight, self.shade, self.vert_align,
                self.caps, self.small_caps, self.spacing)


HIGHLIGHTS = {
    "yellow": "ffff00", "green": "00ff00", "cyan": "00ffff", "magenta": "ff00ff",
    "blue": "0000ff", "red": "ff0000", "darkBlue": "000080", "darkCyan": "008080",
    "darkGreen": "008000", "darkMagenta": "800080", "darkRed": "800000",
    "darkYellow": "808000", "darkGray": "808080", "lightGray": "c0c0c0", "black": "000000",
    "white": "ffffff",
}


class Theme:
    def __init__(self, part: Part | None):
        self.major = "Cambria"
        self.minor = "Calibri"
        self.colors: dict[str, str] = {}
        if part is None:
            return
        root = part.root
        fs = root.find(".//" + A + "fontScheme")
        if fs is not None:
            mj = fs.find(A + "majorFont/" + A + "latin")
            mn = fs.find(A + "minorFont/" + A + "latin")
            if mj is not None and mj.get("typeface"):
                self.major = mj.get("typeface")
            if mn is not None and mn.get("typeface"):
                self.minor = mn.get("typeface")
        cs = root.find(".//" + A + "clrScheme")
        if cs is not None:
            for child in cs:
                name = etree.QName(child).localname
                for c in child:
                    ln = etree.QName(c).localname
                    if ln == "srgbClr":
                        self.colors[name] = c.get("val").lower()
                    elif ln == "sysClr":
                        self.colors[name] = (c.get("lastClr") or "000000").lower()
        # Word maps the theme colour names used in w:color/@themeColor
        alias = {"dark1": "dk1", "light1": "lt1", "dark2": "dk2", "light2": "lt2",
                 "text1": "dk1", "background1": "lt1", "text2": "dk2", "background2": "lt2"}
        for k, v in alias.items():
            if v in self.colors:
                self.colors.setdefault(k, self.colors[v])

    def font(self, theme_name: str | None) -> str | None:
        if not theme_name:
            return None
        if theme_name.startswith("major"):
            return self.major
        if theme_name.startswith("minor"):
            return self.minor
        return None


def _shade_lum(hexcolor: str, mod: str | None, off: str | None) -> str:
    """Apply lumMod/lumOff (in 1/1000 %) like Word does for theme tints."""
    if not mod and not off:
        return hexcolor
    r, g, b = (int(hexcolor[i:i + 2], 16) / 255 for i in (0, 2, 4))
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2
    if mx == mn:
        h = s = 0.0
    else:
        d = mx - mn
        s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
        if mx == r:
            h = (g - b) / d + (6 if g < b else 0)
        elif mx == g:
            h = (b - r) / d + 2
        else:
            h = (r - g) / d + 4
        h /= 6
    if mod:
        l *= int(mod) / 100000
    if off:
        l += int(off) / 100000
    l = max(0.0, min(1.0, l))

    def hue(p, q, t):
        t %= 1
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p

    if s == 0:
        r = g = b = l
    else:
        q = l * (1 + s) if l < 0.5 else l + s - l * s
        p = 2 * l - q
        r, g, b = hue(p, q, h + 1 / 3), hue(p, q, h), hue(p, q, h - 1 / 3)
    return "%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


class Styles:
    """Style sheet + document defaults + theme, with resolution and caching."""

    def __init__(self, pkg: Package):
        self.pkg = pkg
        self.theme = Theme(pkg.theme)
        self.by_id: dict[str, etree._Element] = {}
        self.default_para: str | None = None
        self.default_char: str | None = None
        self.default_table: str | None = None
        self.doc_ppr: etree._Element | None = None
        self.doc_rpr: etree._Element | None = None
        part = pkg.styles
        if part is not None:
            root = part.root
            for st in root.iter(w("style")):
                sid = st.get(W + "styleId")
                if sid:
                    self.by_id[sid] = st
                if st.get(W + "default") in ("1", "true"):
                    t = st.get(W + "type")
                    if t == "paragraph":
                        self.default_para = sid
                    elif t == "character":
                        self.default_char = sid
                    elif t == "table":
                        self.default_table = sid
            dd = root.find(w("docDefaults"))
            if dd is not None:
                p = dd.find(w("pPrDefault") + "/" + w("pPr"))
                r = dd.find(w("rPrDefault") + "/" + w("rPr"))
                self.doc_ppr, self.doc_rpr = p, r
        self.default_tab = 720 * TWIP
        s = pkg.settings
        if s is not None:
            dt = s.root.find(w("defaultTabStop"))
            if dt is not None:
                self.default_tab = twips(dt.get(W + "val"), self.default_tab)
        self._para_cache: dict[str | None, tuple[ParaProps, RunProps]] = {}
        self._char_cache: dict[str, RunProps] = {}
        self.numbering = None  # set by Numbering

    def invalidate(self):
        self._para_cache.clear()
        self._char_cache.clear()

    # -- chain walking -----------------------------------------------------

    def chain(self, style_id: str | None) -> list[etree._Element]:
        """Style and its ancestors, root first."""
        out = []
        seen = set()
        sid = style_id
        while sid and sid in self.by_id and sid not in seen:
            seen.add(sid)
            st = self.by_id[sid]
            out.append(st)
            sid = _val(st, "basedOn")
        out.reverse()
        return out

    def para_style_props(self, style_id: str | None) -> tuple[ParaProps, RunProps]:
        key = style_id
        if key in self._para_cache:
            return self._para_cache[key]
        pp = ParaProps()
        rp = RunProps()
        if self.doc_rpr is not None:
            self.apply_rpr(rp, self.doc_rpr)
        if self.doc_ppr is not None:
            self.apply_ppr(pp, self.doc_ppr)
        # the default paragraph style applies when a paragraph has no style
        sid = style_id or self.default_para
        for st in self.chain(sid):
            p = st.find(w("pPr"))
            r = st.find(w("rPr"))
            if p is not None:
                self.apply_ppr(pp, p)
            if r is not None:
                self.apply_rpr(rp, r)
        pp.style_id = sid
        self._para_cache[key] = (pp, rp)
        return pp, rp

    def char_style_props(self, style_id: str) -> RunProps | None:
        """Only the deltas of a character style, applied over a blank RunProps.
        Caller must apply them via apply_rpr on the real base, so we return
        the chain of rPr elements instead."""
        return None

    def char_style_chain(self, style_id: str | None) -> list[etree._Element]:
        return [st.find(w("rPr")) for st in self.chain(style_id) if st.find(w("rPr")) is not None]

    # -- paragraph ---------------------------------------------------------

    def resolve_paragraph(self, p: etree._Element, table_ctx=None) -> tuple[ParaProps, RunProps]:
        ppr = p.find(w("pPr"))
        style_id = _val(ppr, "pStyle") if ppr is not None else None
        base_pp, base_rp = self.para_style_props(style_id)
        pp = replace(base_pp, tabs=list(base_pp.tabs), borders=dict(base_pp.borders))
        rp = replace(base_rp)
        if table_ctx is not None:
            # table style paragraph/run properties sit between doc defaults and
            # the paragraph style in Word's model; approximating by applying
            # them here only when the paragraph has no explicit style
            tp, tr = table_ctx
            if style_id is None:
                if tp is not None:
                    self.apply_ppr(pp, tp)
                if tr is not None:
                    self.apply_rpr(rp, tr)
        if ppr is not None:
            num = ppr.find(w("numPr"))
            if num is not None and self.numbering is not None:
                nid = _val(num, "numId")
                lvl = _val(num, "ilvl")
                lvl_el = self.numbering.level_element(nid, int(lvl) if lvl else 0)
                if lvl_el is not None:
                    lp = lvl_el.find(w("pPr"))
                    if lp is not None:
                        self.apply_ppr(pp, lp)
        elif base_pp.num_id and self.numbering is not None:
            lvl_el = self.numbering.level_element(base_pp.num_id, base_pp.num_level)
            if lvl_el is not None:
                lp = lvl_el.find(w("pPr"))
                if lp is not None:
                    self.apply_ppr(pp, lp)
        if ppr is not None:
            self.apply_ppr(pp, ppr)
            # paragraph mark run properties do not affect text runs
        return pp, rp

    def resolve_run(self, r: etree._Element, para_rp: RunProps) -> RunProps:
        rpr = r.find(w("rPr"))
        rp = replace(para_rp)
        if rpr is None:
            return rp
        sid = _val(rpr, "rStyle")
        if sid:
            for el in self.char_style_chain(sid):
                self.apply_rpr(rp, el)
            rp.style_id = sid
        self.apply_rpr(rp, rpr)
        return rp

    # -- property application ----------------------------------------------

    def apply_ppr(self, pp: ParaProps, ppr: etree._Element):
        jc = _val(ppr, "jc")
        if jc:
            pp.align = {"start": "left", "end": "right", "center": "center", "right": "right",
                        "both": "both", "distribute": "both", "left": "left"}.get(jc, "left")
        ind = ppr.find(w("ind"))
        if ind is not None:
            if ind.get(W + "left") is not None or ind.get(W + "start") is not None:
                pp.ind_left = twips(ind.get(W + "left", ind.get(W + "start")))
            if ind.get(W + "right") is not None or ind.get(W + "end") is not None:
                pp.ind_right = twips(ind.get(W + "right", ind.get(W + "end")))
            if ind.get(W + "hanging") is not None:
                pp.ind_first = -twips(ind.get(W + "hanging"))
            elif ind.get(W + "firstLine") is not None:
                pp.ind_first = twips(ind.get(W + "firstLine"))
        sp = ppr.find(w("spacing"))
        if sp is not None:
            if sp.get(W + "before") is not None:
                pp.space_before = twips(sp.get(W + "before"))
            if sp.get(W + "after") is not None:
                pp.space_after = twips(sp.get(W + "after"))
            if sp.get(W + "beforeAutospacing") is not None:
                pp.space_before_auto = sp.get(W + "beforeAutospacing") in ("1", "true")
            if sp.get(W + "afterAutospacing") is not None:
                pp.space_after_auto = sp.get(W + "afterAutospacing") in ("1", "true")
            if sp.get(W + "line") is not None:
                try:
                    pp.line = float(sp.get(W + "line"))
                except ValueError:
                    pass
                pp.line_rule = sp.get(W + "lineRule", "auto")
        tabs = ppr.find(w("tabs"))
        if tabs is not None:
            for t in tabs.findall(w("tab")):
                pos = twips(t.get(W + "pos"))
                kind = t.get(W + "val", "left")
                if kind == "clear":
                    pp.tabs = [x for x in pp.tabs if abs(x.pos - pos) > 0.01]
                    continue
                pp.tabs = [x for x in pp.tabs if abs(x.pos - pos) > 0.01]
                pp.tabs.append(Tab(pos, {"start": "left", "end": "right", "num": "left"}.get(kind, kind),
                                   t.get(W + "leader", "none")))
            pp.tabs.sort(key=lambda x: x.pos)
        for tag, attr in (("keepNext", "keep_next"), ("keepLines", "keep_lines"),
                          ("pageBreakBefore", "page_break_before"), ("widowControl", "widow_control"),
                          ("contextualSpacing", "contextual_spacing"), ("bidi", "rtl")):
            b = _bool(ppr, tag)
            if b is not None:
                setattr(pp, attr, b)
        num = ppr.find(w("numPr"))
        if num is not None:
            nid = _val(num, "numId")
            if nid is not None:
                pp.num_id = nid if nid != "0" else None
            lvl = _val(num, "ilvl")
            if lvl is not None:
                try:
                    pp.num_level = int(lvl)
                except ValueError:
                    pass
        shd = ppr.find(w("shd"))
        if shd is not None:
            pp.shade = self._shade(shd)
        ol = _val(ppr, "outlineLvl")
        if ol is not None:
            try:
                pp.outline_level = int(ol)
            except ValueError:
                pass
        bdr = ppr.find(w("pBdr"))
        if bdr is not None:
            for side in ("top", "left", "bottom", "right", "between", "bar"):
                e = bdr.find(w(side))
                if e is not None:
                    pp.borders[side] = self._border(e)

    def _shade(self, shd) -> str | None:
        fill = shd.get(W + "fill")
        theme_fill = shd.get(W + "themeFill")
        if theme_fill and theme_fill in self.theme.colors:
            return _shade_lum(self.theme.colors[theme_fill],
                              None, None)
        if fill and fill.lower() not in ("auto", "none"):
            return fill.lower()
        return None

    def _border(self, e) -> Border:
        style = e.get(W + "val", "none")
        sz = e.get(W + "sz")
        width = int(sz) / 8.0 if sz and sz.isdigit() else 0.0
        color = e.get(W + "color")
        if e.get(W + "themeColor") in self.theme.colors:
            color = self.theme.colors[e.get(W + "themeColor")]
        if color and color.lower() == "auto":
            color = None
        return Border(style=style, width=width, color=(color or "").lower() or None,
                      space=float(e.get(W + "space", 0) or 0))

    def apply_rpr(self, rp: RunProps, rpr: etree._Element):
        f = rpr.find(w("rFonts"))
        if f is not None:
            name = (self.theme.font(f.get(W + "asciiTheme")) or f.get(W + "ascii")
                    or self.theme.font(f.get(W + "hAnsiTheme")) or f.get(W + "hAnsi"))
            if name:
                rp.font = name
        sz = _val(rpr, "sz")
        if sz:
            try:
                rp.size = int(sz) / 2.0
            except ValueError:
                pass
        for tag, attr in (("b", "bold"), ("i", "italic"), ("strike", "strike"), ("dstrike", "dstrike"),
                          ("caps", "caps"), ("smallCaps", "small_caps"), ("vanish", "hidden"),
                          ("rtl", "rtl")):
            b = _bool(rpr, tag)
            if b is not None:
                setattr(rp, attr, b)
        u = rpr.find(w("u"))
        if u is not None:
            v = u.get(W + "val", "single")
            rp.underline = None if v == "none" else v
        c = rpr.find(w("color"))
        if c is not None:
            tc = c.get(W + "themeColor")
            v = c.get(W + "val")
            if tc and tc in self.theme.colors:
                rp.color = _shade_lum(self.theme.colors[tc], c.get(W + "themeShade") and None,
                                      None)
                # themeTint/themeShade are hex 00-ff multipliers
                tint = c.get(W + "themeTint")
                shade = c.get(W + "themeShade")
                if tint:
                    rp.color = _tint(rp.color, int(tint, 16) / 255, True)
                elif shade:
                    rp.color = _tint(rp.color, int(shade, 16) / 255, False)
            elif v and v.lower() != "auto":
                rp.color = v.lower()
            elif v and v.lower() == "auto":
                rp.color = None
        h = _val(rpr, "highlight")
        if h is not None:
            rp.highlight = None if h == "none" else HIGHLIGHTS.get(h, None)
        shd = rpr.find(w("shd"))
        if shd is not None:
            rp.shade = self._shade(shd)
        va = _val(rpr, "vertAlign")
        if va:
            rp.vert_align = va
        sp = _val(rpr, "spacing")
        if sp:
            rp.spacing = twips(sp)

    # -- table style -------------------------------------------------------

    def table_style(self, style_id: str | None):
        """Returns (tblPr chain, pPr, rPr, tcPr) merged from the style chain."""
        chain = self.chain(style_id or self.default_table)
        return chain

    def color_from(self, el) -> str | None:
        """Resolve a colour attribute set (val/themeColor) on an element."""
        tc = el.get(W + "themeColor")
        if tc and tc in self.theme.colors:
            return self.theme.colors[tc]
        v = el.get(W + "val") or el.get(W + "color")
        if v and v.lower() not in ("auto", "none"):
            return v.lower()
        return None


def _tint(hexcolor: str, factor: float, lighten: bool) -> str:
    r, g, b = (int(hexcolor[i:i + 2], 16) for i in (0, 2, 4))
    if lighten:
        r, g, b = (round(255 - (255 - c) * factor) for c in (r, g, b))
    else:
        r, g, b = (round(c * factor) for c in (r, g, b))
    return "%02x%02x%02x" % (r, g, b)
