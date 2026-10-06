"""Turn a paragraph element into a flat string plus segments.

Each segment remembers which XML element it came from and its run
formatting, so the layout can style it and the editor can map a character
position back to the exact <w:t> to modify.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from lxml import etree

from ..docx.package import A, MC, PIC, R, V, W, WP, qn, w
from ..docx.props import EMU, RunProps, Styles, twips

OBJ = "\ufffc"

SKIP = {w("pPr"), w("rPr"), w("del"), w("moveFrom"), w("proofErr"), w("bookmarkStart"),
        w("bookmarkEnd"), w("commentRangeStart"), w("commentRangeEnd"), w("delText"),
        w("delInstrText"), w("lastRenderedPageBreak"), w("commentReference"),
        w("permStart"), w("permEnd"), w("moveFromRangeStart"), w("moveFromRangeEnd"),
        w("moveToRangeStart"), w("moveToRangeEnd"), w("annotationRef"), w("sectPr"),
        w("tblPr"), w("tblGrid"), w("tcPr"), w("trPr"), w("cellIns"), w("cellDel"),
        w("cellMerge"), w("ins")}
CONTAINERS = {w("hyperlink"), w("sdt"), w("sdtContent"), w("ins"), w("smartTag"), w("customXml"),
              w("moveTo"), w("dir"), w("bdo"), w("fldSimple"), w("rt"), w("ruby"), w("rubyBase")}
SKIP.discard(w("ins"))


@dataclass
class Image:
    data: bytes | None
    width: float  # points
    height: float
    ext: str = ""
    anchor: dict | None = None  # for floating images
    crop: tuple[float, float, float, float] | None = None  # l,t,r,b fractions
    elem: etree._Element | None = None
    textbox: etree._Element | None = None  # <w:txbxContent> for text boxes


@dataclass
class Seg:
    start: int
    end: int
    kind: str  # text|tab|br|obj|ref|page|label
    elem: etree._Element | None  # the <w:t> / <w:tab> / drawing element
    run: etree._Element | None  # the <w:r>
    rpr: RunProps
    image: Image | None = None
    note: etree._Element | None = None  # footnote/endnote element
    note_num: int = 0
    hyperlink: str | None = None


@dataclass
class ParaText:
    text: str = ""
    segs: list[Seg] = field(default_factory=list)
    page_break_before_index: int | None = None  # index of a <w:br w:type="page"/>
    floats: list[Image] = field(default_factory=list)
    has_page_break: bool = False
    page_break_run: etree._Element | None = None

    def rpr_at(self, index: int, prefer_before=True) -> RunProps | None:
        cand = None
        for s in self.segs:
            if s.start <= index < s.end:
                return s.rpr
            if s.end == index and prefer_before:
                cand = s.rpr
        if cand:
            return cand
        for s in self.segs:
            if s.start == index:
                return s.rpr
        return self.segs[0].rpr if self.segs else None


class Collector:
    """Walks paragraph content; needs access to styles, media, notes."""

    def __init__(self, styles: Styles, resolve_media, note_lookup=None, page_number=None,
                 page_count=None):
        self.styles = styles
        self.resolve_media = resolve_media  # (part, rId) -> (bytes, ext) | None
        self.note_lookup = note_lookup  # (kind, id) -> (element, number)
        self.page_number = page_number
        self.page_count = page_count

    def collect(self, p: etree._Element, para_rp: RunProps, part) -> ParaText:
        pt = ParaText()
        self._buf: list[str] = []
        self._pos = 0
        self._fields: list[dict] = []
        self._pt = pt
        self._part = part
        self._para_rp = para_rp
        self._walk(p, None)
        pt.text = "".join(self._buf)
        return pt

    # -- walking -------------------------------------------------------------

    def _emit(self, text: str, kind: str, elem, run, rpr, **kw):
        if not text:
            return
        start = self._pos
        self._buf.append(text)
        self._pos += len(text)
        self._pt.segs.append(Seg(start, self._pos, kind, elem, run, rpr, **kw))

    def _walk(self, el, hyperlink):
        for child in el:
            tag = child.tag
            if tag == w("r"):
                self._run(child, hyperlink)
            elif tag == w("hyperlink"):
                self._walk(child, child.get(R + "id") or child.get(W + "anchor") or "")
            elif tag == w("fldSimple"):
                instr = (child.get(W + "instr") or "").strip()
                if self._special_field(instr, None):
                    continue
                self._walk(child, hyperlink)
            elif tag in CONTAINERS:
                self._walk(child, hyperlink)
            elif tag == MC + "AlternateContent":
                choice = child.find(MC + "Choice")
                fb = child.find(MC + "Fallback")
                # prefer the fallback: modern shapes (wps) are not rendered, VML is
                if fb is not None:
                    self._walk(fb, hyperlink)
                elif choice is not None:
                    self._walk(choice, hyperlink)
            elif tag in SKIP or tag == w("del"):
                continue
            else:
                # unknown container: walk it if it holds runs
                if isinstance(tag, str) and len(child) and child.find(".//" + w("r")) is not None:
                    self._walk(child, hyperlink)

    def _special_field(self, instr: str, rpr) -> bool:
        """Emit computed text for PAGE/NUMPAGES when a page number is known."""
        parts = instr.split()
        if not parts:
            return False
        name = parts[0].upper()
        if name == "PAGE" and self.page_number is not None:
            self._emit(str(self.page_number), "page", None, None, rpr or self._para_rp)
            return True
        if name in ("NUMPAGES", "SECTIONPAGES") and self.page_count is not None:
            self._emit(str(self.page_count), "page", None, None, rpr or self._para_rp)
            return True
        return False

    def _run(self, r, hyperlink):
        rpr = self.styles.resolve_run(r, self._para_rp)
        if rpr.hidden:
            return
        in_instr = bool(self._fields) and not self._fields[-1]["shown"]
        for child in r:
            tag = child.tag
            if tag == w("fldChar"):
                t = child.get(W + "fldCharType")
                if t == "begin":
                    self._fields.append({"instr": "", "shown": False, "start": self._pos, "rpr": rpr})
                elif t == "separate" and self._fields:
                    self._fields[-1]["shown"] = True
                    self._fields[-1]["result_start"] = self._pos
                elif t == "end" and self._fields:
                    f = self._fields.pop()
                    instr = f["instr"].strip()
                    name = instr.split()[0].upper() if instr.split() else ""
                    if name in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                        # drop cached result, emit the live value
                        if "result_start" in f:
                            self._truncate(f["result_start"])
                        self._special_field(instr, f["rpr"])
                in_instr = bool(self._fields) and not self._fields[-1]["shown"]
                continue
            if tag == w("instrText"):
                if self._fields:
                    self._fields[-1]["instr"] += child.text or ""
                continue
            if in_instr:
                continue
            if tag == w("t"):
                self._emit(_apply_caps(child.text or "", rpr), "text", child, r, rpr, hyperlink=hyperlink)
            elif tag == w("tab"):
                self._emit("\t", "tab", child, r, rpr)
            elif tag == w("ptab"):
                self._emit("\t", "tab", child, r, rpr)
            elif tag == w("br"):
                if child.get(W + "type") == "page" or child.get(W + "type") == "column":
                    self._pt.has_page_break = True
                    self._pt.page_break_run = r
                    self._pt.page_break_before_index = self._pos
                    self._emit("\n", "br", child, r, rpr)
                else:
                    self._emit("\n", "br", child, r, rpr)
            elif tag == w("cr"):
                self._emit("\n", "br", child, r, rpr)
            elif tag == w("sym"):
                ch = child.get(W + "char", "")
                font = child.get(W + "font", "")
                try:
                    code = int(ch, 16)
                except ValueError:
                    code = 0x2022
                from ..docx.numbering import SYMBOL_MAP
                text = SYMBOL_MAP.get(code, chr(code) if code < 0xF000 else SYMBOL_MAP.get(code & 0xFFFF, "\u2022"))
                self._emit(text, "sym", child, r, rpr)
            elif tag == w("noBreakHyphen"):
                self._emit("\u2011", "sym", child, r, rpr)
            elif tag == w("softHyphen"):
                self._emit("\u00ad", "sym", child, r, rpr)
            elif tag == w("drawing"):
                self._drawing(child, r, rpr)
            elif tag == w("pict") or tag == w("object"):
                self._pict(child, r, rpr)
            elif tag == w("footnoteReference") or tag == w("endnoteReference"):
                kind = "footnote" if tag == w("footnoteReference") else "endnote"
                nid = child.get(W + "id")
                note, num = (None, 0)
                if self.note_lookup:
                    note, num = self.note_lookup(kind, nid)
                rp = RunProps(**{k: getattr(rpr, k) for k in rpr.__dataclass_fields__})
                rp.vert_align = "superscript"
                self._emit(str(num) if num else "*", "ref", child, r, rp, note=note, note_num=num)
            elif tag == w("separator") or tag == w("continuationSeparator"):
                self._emit("\u2500" * 20, "sym", child, r, rpr)
            elif tag == MC + "AlternateContent":
                fb = child.find(MC + "Fallback")
                ch = child.find(MC + "Choice")
                handled = False
                if ch is not None:
                    d = ch.find(w("drawing"))
                    if d is not None and d.find(".//" + A + "blip") is not None:
                        self._drawing(d, r, rpr)
                        handled = True
                if not handled and fb is not None:
                    for sub in fb:
                        if sub.tag == w("pict"):
                            self._pict(sub, r, rpr)
                        elif sub.tag == w("drawing"):
                            self._drawing(sub, r, rpr)
                elif not handled and ch is not None:
                    d = ch.find(w("drawing"))
                    if d is not None:
                        self._drawing(d, r, rpr)

    def _truncate(self, pos):
        text = "".join(self._buf)[:pos]
        self._buf = [text]
        self._pos = pos
        self._pt.segs = [s for s in self._pt.segs if s.end <= pos]

    # -- images ----------------------------------------------------------------

    def _blip_image(self, container, r_id_attr=R + "embed") -> tuple[bytes | None, str]:
        blip = container.find(".//" + A + "blip")
        if blip is None:
            return None, ""
        rid = blip.get(R + "embed") or blip.get(R + "link")
        if not rid:
            return None, ""
        res = self.resolve_media(self._part, rid)
        if res is None:
            return None, ""
        return res

    def _drawing(self, d, r, rpr):
        inline = d.find(WP + "inline")
        anchor = d.find(WP + "anchor")
        node = inline if inline is not None else anchor
        if node is None:
            return
        ext = node.find(WP + "extent")
        cx = int(ext.get("cx", 0)) * EMU if ext is not None else 0
        cy = int(ext.get("cy", 0)) * EMU if ext is not None else 0
        data, fext = self._blip_image(node)
        crop = None
        src = node.find(".//" + A + "srcRect")
        if src is not None:
            crop = tuple(int(src.get(k, 0) or 0) / 100000 for k in ("l", "t", "r", "b"))
        is_textbox = node.find(".//" + qn("wps:txbx")) is not None
        img = Image(data=data, width=cx, height=cy, ext=fext, crop=crop, elem=d)
        if is_textbox and data is None:
            img.textbox = node.find(".//" + qn("wps:txbx"))
        if inline is not None:
            self._emit(OBJ, "obj", d, r, rpr, image=img)
        else:
            img.anchor = _anchor_info(anchor)
            self._pt.floats.append(img)
            # keep an (empty-width) marker so the editor can find the run
            self._emit("\u200b", "anchor", d, r, rpr, image=img)

    def _pict(self, pict, r, rpr):
        shape = pict.find(".//" + V + "shape")
        if shape is None:
            shape = pict.find(".//" + V + "rect")
        if shape is None:
            return
        imgdata = shape.find(V + "imagedata")
        style = shape.get("style", "")
        st = _parse_style(style)
        wpt = _css_len(st.get("width"))
        hpt = _css_len(st.get("height"))
        data, ext = None, ""
        if imgdata is not None:
            rid = imgdata.get(R + "id")
            if rid:
                res = self.resolve_media(self._part, rid)
                if res:
                    data, ext = res
        img = Image(data=data, width=wpt or 100, height=hpt or 60, ext=ext, elem=pict)
        tb = shape.find(V + "textbox")
        if tb is not None:
            img.textbox = tb.find(w("txbxContent"))
        if st.get("position") == "absolute":
            img.anchor = {
                "h_rel": {"page": "page", "margin": "margin"}.get(shape.get(qn("o:hrelative") if False else "{urn:schemas-microsoft-com:office:office}hrelative") or "", "column"),
                "v_rel": "paragraph",
                "x": _css_len(st.get("margin-left")) or 0,
                "y": _css_len(st.get("margin-top")) or 0,
                "wrap": "none",
                "behind": (st.get("z-index", "0").startswith("-")),
            }
            w7 = pict.find(".//{urn:schemas-microsoft-com:office:word}wrap")
            if w7 is not None:
                img.anchor["wrap"] = w7.get("type", "none")
            mh = st.get("mso-position-horizontal-relative")
            mv = st.get("mso-position-vertical-relative")
            if mh:
                img.anchor["h_rel"] = mh
            if mv:
                img.anchor["v_rel"] = mv
            self._pt.floats.append(img)
            self._emit("\u200b", "anchor", pict, r, rpr, image=img)
        else:
            self._emit(OBJ, "obj", pict, r, rpr, image=img)


def _apply_caps(text: str, rpr: RunProps) -> str:
    if rpr.caps:
        return "".join(c.upper() if len(c.upper()) == 1 else c for c in text)
    return text


def _parse_style(s: str) -> dict:
    out = {}
    for item in s.split(";"):
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _css_len(v: str | None) -> float | None:
    if not v:
        return None
    v = v.strip()
    try:
        if v.endswith("pt"):
            return float(v[:-2])
        if v.endswith("in"):
            return float(v[:-2]) * 72
        if v.endswith("cm"):
            return float(v[:-2]) * 72 / 2.54
        if v.endswith("mm"):
            return float(v[:-2]) * 72 / 25.4
        if v.endswith("px"):
            return float(v[:-2]) * 0.75
        return float(v)
    except ValueError:
        return None


def _anchor_info(anchor) -> dict:
    info = {"h_rel": "column", "v_rel": "paragraph", "x": 0.0, "y": 0.0, "wrap": "none",
            "behind": anchor.get("behindDoc") == "1", "h_align": None, "v_align": None,
            "dist_t": 0.0, "dist_b": 0.0}
    ph = anchor.find(WP + "positionH")
    pv = anchor.find(WP + "positionV")
    if ph is not None:
        info["h_rel"] = ph.get("relativeFrom", "column")
        off = ph.find(WP + "posOffset")
        al = ph.find(WP + "align")
        if off is not None and off.text:
            info["x"] = int(off.text) * EMU
        if al is not None:
            info["h_align"] = al.text
    if pv is not None:
        info["v_rel"] = pv.get("relativeFrom", "paragraph")
        off = pv.find(WP + "posOffset")
        al = pv.find(WP + "align")
        if off is not None and off.text:
            info["y"] = int(off.text) * EMU
        if al is not None:
            info["v_align"] = al.text
    for tag in ("wrapNone", "wrapSquare", "wrapTight", "wrapThrough", "wrapTopAndBottom"):
        if anchor.find(WP + tag) is not None:
            info["wrap"] = tag[4:].lower()
    info["dist_t"] = int(anchor.get("distT", 0) or 0) * EMU
    info["dist_b"] = int(anchor.get("distB", 0) or 0) * EMU
    info["dist_l"] = int(anchor.get("distL", 0) or 0) * EMU
    info["dist_r"] = int(anchor.get("distR", 0) or 0) * EMU
    return info
