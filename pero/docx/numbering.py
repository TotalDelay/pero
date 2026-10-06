"""List numbering (numbering.xml).

A paragraph points at a num (numId) and a level. The num points at an
abstractNum that defines up to nine levels: number format, text pattern
("%1.%2"), alignment, indent, and the run formatting of the label. Counters
are kept per abstract list, restarted by lvlOverride/startOverride, and a
deeper level restarts whenever a shallower one advances.
"""
from __future__ import annotations

from dataclasses import dataclass

from lxml import etree

from .package import W, Package, w
from .props import RunProps, Styles, twips

SYMBOL_MAP = {
    0xF0B7: "\u2022", 0xF0A7: "\u25AA", 0xF0D8: "\u27A2", 0xF0FC: "\u2713", 0xF076: "\u2756",
    0xF06E: "\u25A0", 0xF0A8: "\u25E6", 0xF0B2: "\u25CB", 0xF0E0: "\u2192", 0xF0A1: "\u25CB",
    0xF0BE: "\u2013", 0xF02D: "-", 0xF06F: "\u25A1", 0xF0FE: "\u2611", 0xF0AD: "\u2013",
}


def _roman(n: int) -> str:
    vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
            (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = ""
    for v, s in vals:
        while n >= v:
            out += s
            n -= v
    return out or "0"


def _letter(n: int) -> str:
    n = max(1, n)
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(ord("a") + r) + s
    return s


def format_number(fmt: str, n: int) -> str:
    if fmt == "decimal":
        return str(n)
    if fmt == "decimalZero":
        return "%02d" % n
    if fmt == "lowerLetter":
        return _letter(n)
    if fmt == "upperLetter":
        return _letter(n).upper()
    if fmt == "lowerRoman":
        return _roman(n).lower()
    if fmt == "upperRoman":
        return _roman(n)
    if fmt == "none":
        return ""
    if fmt == "ordinal":
        return f"{n}."
    if fmt == "bullet":
        return "\u2022"
    return str(n)


@dataclass
class Label:
    text: str
    rpr: RunProps
    suffix: str  # tab|space|nothing
    align: str  # left|center|right


class Numbering:
    def __init__(self, pkg: Package, styles: Styles):
        self.styles = styles
        self.abstract: dict[str, etree._Element] = {}
        self.nums: dict[str, etree._Element] = {}
        part = pkg.numbering
        if part is not None:
            root = part.root
            for a in root.findall(w("abstractNum")):
                self.abstract[a.get(W + "abstractNumId")] = a
            for n in root.findall(w("num")):
                self.nums[n.get(W + "numId")] = n
        styles.numbering = self
        self.reset()

    def reset(self):
        self.counters: dict[str, list[int]] = {}
        self.started_nums: set[str] = set()

    def _abstract_for(self, num_id: str) -> etree._Element | None:
        n = self.nums.get(num_id)
        if n is None:
            return None
        aid = n.find(w("abstractNumId"))
        if aid is None:
            return None
        a = self.abstract.get(aid.get(W + "val"))
        if a is None:
            return None
        # numStyleLink: the abstract list borrows its levels from a style
        link = a.find(w("numStyleLink"))
        if link is not None:
            st = self.styles.by_id.get(link.get(W + "val"))
            if st is not None:
                nid = st.find(w("pPr") + "/" + w("numPr") + "/" + w("numId"))
                if nid is not None and nid.get(W + "val") != num_id:
                    return self._abstract_for(nid.get(W + "val"))
        return a

    def level_element(self, num_id: str | None, level: int) -> etree._Element | None:
        if num_id is None:
            return None
        n = self.nums.get(num_id)
        if n is not None:
            for ov in n.findall(w("lvlOverride")):
                if ov.get(W + "ilvl") == str(level):
                    lvl = ov.find(w("lvl"))
                    if lvl is not None:
                        return lvl
        a = self._abstract_for(num_id)
        if a is None:
            return None
        for lvl in a.findall(w("lvl")):
            if lvl.get(W + "ilvl") == str(level):
                return lvl
        return None

    def _start(self, num_id: str, level: int) -> int:
        n = self.nums.get(num_id)
        if n is not None:
            for ov in n.findall(w("lvlOverride")):
                if ov.get(W + "ilvl") == str(level):
                    so = ov.find(w("startOverride"))
                    if so is not None:
                        return int(so.get(W + "val", 1))
        lvl = self.level_element(num_id, level)
        if lvl is not None:
            s = lvl.find(w("start"))
            if s is not None:
                try:
                    return int(s.get(W + "val"))
                except (TypeError, ValueError):
                    pass
        return 1

    def _has_override(self, num_id: str) -> bool:
        n = self.nums.get(num_id)
        return n is not None and n.find(w("lvlOverride")) is not None

    def next_label(self, num_id: str, level: int, base_rpr: RunProps) -> Label | None:
        """Advance the counter for this paragraph and return its label."""
        a = self._abstract_for(num_id)
        lvl = self.level_element(num_id, level)
        if a is None or lvl is None:
            return None
        key = a.get(W + "abstractNumId")
        counters = self.counters.get(key)
        fresh = counters is None
        if fresh:
            counters = [0] * 9
            self.counters[key] = counters
        # a num with overrides restarts the list the first time it is used
        if num_id not in self.started_nums:
            self.started_nums.add(num_id)
            if self._has_override(num_id) and not fresh:
                for i in range(9):
                    counters[i] = 0
        if counters[level] == 0:
            counters[level] = self._start(num_id, level)
        else:
            counters[level] += 1
        for i in range(level + 1, 9):
            counters[i] = 0
        fmt = (lvl.findtext(w("numFmt") + "/@val") if False else None)
        nf = lvl.find(w("numFmt"))
        fmt = nf.get(W + "val") if nf is not None else "decimal"
        lt = lvl.find(w("lvlText"))
        pattern = lt.get(W + "val", "") if lt is not None else ""
        if fmt == "bullet":
            text = pattern or "\u2022"
        else:
            text = pattern
            for i in range(9):
                if "%%%d" % (i + 1) in text:
                    li = self.level_element(num_id, i)
                    lf = li.find(w("numFmt")) if li is not None else None
                    f = lf.get(W + "val") if lf is not None else "decimal"
                    v = counters[i] if counters[i] else self._start(num_id, i)
                    text = text.replace("%%%d" % (i + 1), format_number(f, v))
        rpr = RunProps(**{k: getattr(base_rpr, k) for k in base_rpr.__dataclass_fields__})
        r = lvl.find(w("rPr"))
        if r is not None:
            self.styles.apply_rpr(rpr, r)
        if rpr.font in ("Symbol", "Wingdings", "Wingdings 2", "Wingdings 3", "Webdings"):
            text = "".join(SYMBOL_MAP.get(ord(c), "\u2022" if ord(c) >= 0xF000 else c) for c in text)
            rpr.font = base_rpr.font
        else:
            text = "".join(SYMBOL_MAP.get(ord(c), c) for c in text)
        suf = lvl.find(w("suff"))
        suffix = suf.get(W + "val", "tab") if suf is not None else "tab"
        jc = lvl.find(w("lvlJc"))
        align = jc.get(W + "val", "left") if jc is not None else "left"
        return Label(text=text, rpr=rpr, suffix=suffix, align={"start": "left", "end": "right"}.get(align, align))
