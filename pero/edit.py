"""Editing operations on the document XML.

A position is (paragraph element, character index in that paragraph's flat
text, as produced by layout.text.Collector, without any numbering label).
Every operation edits the lxml tree in place, so anything we do not model
(bookmarks, comments, unknown elements) survives untouched.
"""
from __future__ import annotations

import copy

from lxml import etree

from .docx.package import W, w
from .layout.text import Collector, ParaText

XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

ATOMIC = {"tab", "br", "obj", "sym", "ref", "anchor", "page"}


def _fix_space(t: etree._Element):
    text = t.text or ""
    if text != text.strip() or "  " in text:
        t.set(XML_SPACE, "preserve")


def _run_of(el: etree._Element) -> etree._Element | None:
    while el is not None and el.tag != w("r"):
        el = el.getparent()
    return el


def _run_is_empty(r: etree._Element) -> bool:
    for c in r:
        if c.tag != w("rPr"):
            return False
    return True


def _prune(el: etree._Element, stop: etree._Element):
    """Remove `el`, then any run or container left empty, up to `stop`."""
    parent = el.getparent()
    if parent is None:
        return
    parent.remove(el)
    el = parent
    while el is not None and el is not stop:
        parent = el.getparent()
        if parent is None:
            return
        if el.tag == w("r"):
            if not _run_is_empty(el):
                return
        elif el.tag in (w("hyperlink"), w("sdtContent"), w("smartTag"), w("ins"), w("customXml")):
            if len([c for c in el if c.tag not in (w("rPr"), w("sdtPr"), w("sdtEndPr"))]):
                return
        elif el.tag == w("sdt"):
            c = el.find(w("sdtContent"))
            if c is not None and len(c):
                return
        else:
            return
        parent.remove(el)
        el = parent


class Editor:
    def __init__(self, doc):
        self.doc = doc
        self.styles = doc.styles

    # -- text access -------------------------------------------------------------

    def para_text(self, p: etree._Element) -> ParaText:
        pp, rp = self.styles.resolve_paragraph(p)
        coll = Collector(self.styles, self.doc.resolve_media, None)
        return coll.collect(p, rp, self.doc.main)

    def length(self, p) -> int:
        return len(self.para_text(p).text)

    # -- run splitting ----------------------------------------------------------

    def split_run_at(self, p: etree._Element, index: int) -> etree._Element | None:
        """Ensure a run boundary exists at `index`. Returns the element that
        starts at index (a run or atomic element), or None if index is at the
        paragraph end."""
        pt = self.para_text(p)
        if index >= len(pt.text):
            return None
        for s in pt.segs:
            if s.start < index < s.end and s.kind == "text":
                t = s.elem
                r = s.run
                off = index - s.start
                text = t.text or ""
                # new run with the tail, inserted after the current run
                r2 = copy.deepcopy(r)
                # keep only rPr + this t in the copy, and cut the others
                for c in list(r2):
                    if c.tag != w("rPr"):
                        r2.remove(c)
                t2 = etree.SubElement(r2, w("t"))
                t2.text = text[off:]
                _fix_space(t2)
                # everything after t in the original run also moves to r2
                after = []
                seen = False
                for c in list(r):
                    if c is t:
                        seen = True
                        continue
                    if seen and c.tag != w("rPr"):
                        after.append(c)
                for c in after:
                    r.remove(c)
                    r2.append(c)
                t.text = text[:off]
                _fix_space(t)
                r.addnext(r2)
                return r2
            if s.start == index:
                return s.run if s.run is not None else s.elem
        return None

    # -- insert / delete --------------------------------------------------------------

    def insert_text(self, p: etree._Element, index: int, text: str, rpr_from=None):
        pt = self.para_text(p)
        target = None
        # prefer the text segment ending at index, then the one starting there
        for s in pt.segs:
            if s.kind == "text" and s.start < index <= s.end:
                target = (s, index - s.start)
                break
        if target is None:
            for s in pt.segs:
                if s.kind == "text" and s.start == index:
                    target = (s, 0)
                    break
        if target is not None:
            s, off = target
            old = s.elem.text or ""
            s.elem.text = old[:off] + text + old[off:]
            _fix_space(s.elem)
            self.doc.mark_dirty()
            return
        # no text run at this position: make one
        r = etree.Element(w("r"))
        rpr = None
        if rpr_from is not None:
            rpr = rpr_from
        else:
            # copy run properties from the neighbouring run, else the paragraph mark
            neighbour = None
            for s in pt.segs:
                if s.end == index and s.run is not None:
                    neighbour = s.run
            if neighbour is None:
                for s in pt.segs:
                    if s.start == index and s.run is not None:
                        neighbour = s.run
                        break
            if neighbour is not None:
                rpr = neighbour.find(w("rPr"))
            else:
                ppr = p.find(w("pPr"))
                if ppr is not None:
                    rpr = ppr.find(w("rPr"))
        if rpr is not None:
            r.append(copy.deepcopy(rpr))
        t = etree.SubElement(r, w("t"))
        t.text = text
        _fix_space(t)
        anchor = self._element_at(p, pt, index)
        if anchor is None:
            p.append(r)
        else:
            # insert before the element that starts at index
            anchor.addprevious(r)
        self.doc.mark_dirty()

    def _element_at(self, p, pt: ParaText, index: int):
        """The run (or atomic element's run) that starts at or after index."""
        for s in pt.segs:
            if s.start >= index:
                return s.run if s.run is not None else s.elem
        return None

    def insert_break(self, p, index: int, kind: str = "tab"):
        """Insert a tab or a line break as its own run."""
        self.split_run_at(p, index)
        pt = self.para_text(p)
        r = etree.Element(w("r"))
        neighbour = None
        for s in pt.segs:
            if s.end == index and s.run is not None:
                neighbour = s.run
        if neighbour is not None and neighbour.find(w("rPr")) is not None:
            r.append(copy.deepcopy(neighbour.find(w("rPr"))))
        if kind == "tab":
            etree.SubElement(r, w("tab"))
        elif kind == "page":
            etree.SubElement(r, w("br")).set(W + "type", "page")
        else:
            etree.SubElement(r, w("br"))
        anchor = self._element_at(p, pt, index)
        if anchor is None:
            p.append(r)
        else:
            anchor.addprevious(r)
        self.doc.mark_dirty()

    def delete_range(self, p: etree._Element, a: int, b: int):
        if b <= a:
            return
        pt = self.para_text(p)
        for s in list(pt.segs):
            if s.end <= a or s.start >= b:
                continue
            if s.kind == "text":
                lo = max(a, s.start) - s.start
                hi = min(b, s.end) - s.start
                text = s.elem.text or ""
                s.elem.text = text[:lo] + text[hi:]
                if not s.elem.text:
                    _prune(s.elem, p)
                else:
                    _fix_space(s.elem)
            elif s.kind in ATOMIC:
                if s.start >= a and s.end <= b and s.elem is not None:
                    _prune(s.elem, p)
            elif s.kind == "label":
                pass
        self.doc.mark_dirty()

    # -- paragraphs ----------------------------------------------------------------------

    def split_paragraph(self, p: etree._Element, index: int) -> etree._Element:
        """Split p at index; returns the new paragraph that follows it."""
        self.split_run_at(p, index)
        pt = self.para_text(p)
        new = etree.Element(w("p"))
        ppr = p.find(w("pPr"))
        if ppr is not None:
            nppr = copy.deepcopy(ppr)
            sp = nppr.find(w("sectPr"))
            new.append(nppr)
            # the section break stays with the old paragraph? No: Word keeps
            # sectPr on the last paragraph of the section, which is the new one
            if sp is not None:
                ppr.remove(ppr.find(w("sectPr")))
            # page-break-before only on the first part
        start_el = self._element_at(p, pt, index)
        if start_el is not None:
            el = start_el
            while el.getparent() is not p:
                parent = el.getparent()
                el = self._split_container(parent, el)
            moving = []
            found = False
            for c in list(p):
                if c is el:
                    found = True
                if found and c.tag != w("pPr"):
                    moving.append(c)
            for c in moving:
                p.remove(c)
                new.append(c)
        p.addnext(new)
        self.doc.mark_dirty()
        return new

    def _split_container(self, container, first_moving):
        """Duplicate a container (hyperlink, sdt...) so that `first_moving`
        and its following siblings live in the copy placed right after it.
        Returns the copy."""
        if container.tag == w("sdtContent"):
            # the real container is the sdt around it
            sdt = container.getparent()
            dup = copy.deepcopy(sdt)
            dcontent = dup.find(w("sdtContent"))
            for c in list(dcontent):
                dcontent.remove(c)
            moving = []
            found = False
            for c in list(container):
                if c is first_moving:
                    found = True
                if found:
                    moving.append(c)
            for c in moving:
                container.remove(c)
                dcontent.append(c)
            sdt.addnext(dup)
            if not len(container):
                sdt.getparent().remove(sdt)
            return dup
        dup = copy.deepcopy(container)
        for c in list(dup):
            dup.remove(c)
        moving = []
        found = False
        for c in list(container):
            if c is first_moving:
                found = True
            if found:
                moving.append(c)
        for c in moving:
            container.remove(c)
            dup.append(c)
        container.addnext(dup)
        if not len([c for c in container if c.tag != w("rPr")]):
            container.getparent().remove(container)
        return dup

    def merge_with_next(self, p: etree._Element, nxt: etree._Element):
        """Append the content of nxt to p and remove nxt."""
        for c in list(nxt):
            if c.tag == w("pPr"):
                continue
            nxt.remove(c)
            p.append(c)
        # if p is empty and nxt had properties, Word keeps p's properties
        parent = nxt.getparent()
        if parent is not None:
            parent.remove(nxt)
        self.doc.mark_dirty()

    # -- formatting ----------------------------------------------------------------------

    def runs_in_range(self, p, a, b) -> list[etree._Element]:
        self.split_run_at(p, a)
        self.split_run_at(p, b)
        pt = self.para_text(p)
        runs = []
        for s in pt.segs:
            if s.start >= a and s.end <= b and s.run is not None and s.run not in runs:
                runs.append(s.run)
        return runs

    def run_props(self, runs):
        """Effective (bold, italic, underline) per run."""
        out = []
        for r in runs:
            p = r
            while p is not None and p.tag != w("p"):
                p = p.getparent()
            _, prp = self.styles.resolve_paragraph(p)
            rp = self.styles.resolve_run(r, prp)
            out.append(rp)
        return out

    def toggle(self, p, a, b, prop: str):
        """Toggle bold/italic/underline over [a, b) of paragraph p.
        Returns the new state."""
        runs = self.runs_in_range(p, a, b)
        if not runs:
            return None
        props = self.run_props(runs)
        tag = {"bold": "b", "italic": "i", "underline": "u"}[prop]
        all_on = all(getattr(rp, prop) for rp in props)
        for r in runs:
            rpr = r.find(w("rPr"))
            if rpr is None:
                rpr = etree.Element(w("rPr"))
                r.insert(0, rpr)
            for old in rpr.findall(w(tag)):
                rpr.remove(old)
            for old in rpr.findall(w(tag + "Cs")):
                rpr.remove(old)
            el = etree.SubElement(rpr, w(tag))
            if all_on:
                el.set(W + "val", "none" if tag == "u" else "0")
            elif tag == "u":
                el.set(W + "val", "single")
            self._order_rpr(rpr)
        self.doc.mark_dirty()
        return not all_on

    def set_run_prop(self, p, a, b, tag: str, attrs: dict | None):
        runs = self.runs_in_range(p, a, b)
        for r in runs:
            rpr = r.find(w("rPr"))
            if rpr is None:
                rpr = etree.Element(w("rPr"))
                r.insert(0, rpr)
            for old in rpr.findall(w(tag)):
                rpr.remove(old)
            if attrs is not None:
                el = etree.SubElement(rpr, w(tag))
                for k, v in attrs.items():
                    el.set(W + k, v)
            self._order_rpr(rpr)
        self.doc.mark_dirty()

    RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike",
                 "outline", "shadow", "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden",
                 "color", "spacing", "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect",
                 "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout",
                 "specVanish", "oMath"]

    def _order_rpr(self, rpr):
        order = {w(n): i for i, n in enumerate(self.RPR_ORDER)}
        children = list(rpr)
        children.sort(key=lambda c: order.get(c.tag, 999))
        for c in children:
            rpr.remove(c)
        for c in children:
            rpr.append(c)

    def set_para_prop(self, p, tag: str, attrs: dict | None, ordered_after=()):
        ppr = p.find(w("pPr"))
        if ppr is None:
            ppr = etree.Element(w("pPr"))
            p.insert(0, ppr)
        for old in ppr.findall(w(tag)):
            ppr.remove(old)
        if attrs is not None:
            el = etree.Element(w(tag))
            for k, v in attrs.items():
                el.set(W + k, v)
            # keep the schema order roughly: pStyle first, rPr/sectPr last
            idx = len(ppr)
            for i, c in enumerate(ppr):
                if c.tag in (w("rPr"), w("sectPr"), w("pPrChange")):
                    idx = i
                    break
            if tag == "pStyle":
                idx = 0
            ppr.insert(idx, el)
        self.doc.mark_dirty()

    def set_style(self, p, style_id: str | None):
        self.set_para_prop(p, "pStyle", {"val": style_id} if style_id else None)

    def set_alignment(self, p, align: str):
        self.set_para_prop(p, "jc", {"val": align})

    # -- undo snapshots -------------------------------------------------------------------

    def snapshot(self) -> bytes:
        return etree.tostring(self.doc.body)

    def restore(self, data: bytes):
        new_body = etree.fromstring(data)
        old = self.doc.body
        parent = old.getparent()
        parent.replace(old, new_body)
        self.doc.layout_cache.clear()
        self.doc.mark_dirty()
