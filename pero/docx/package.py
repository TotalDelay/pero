"""The .docx container.

A docx is a zip of parts. We keep every part's original bytes and only parse
the ones we work with (document, styles, numbering, settings, theme, headers,
footers, footnotes). On save, parts that were never touched are written back
byte for byte; parsed parts are serialised from their tree only if marked
dirty. That is what makes the editor lossless: an open + save of a document we
did not edit produces an identical zip payload.
"""
from __future__ import annotations

import os
import posixpath
import zipfile
from dataclasses import dataclass, field

from lxml import etree

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "v": "urn:schemas-microsoft-com:vml",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
}
W = "{%s}" % NS["w"]
R = "{%s}" % NS["r"]
A = "{%s}" % NS["a"]
WP = "{%s}" % NS["wp"]
PIC = "{%s}" % NS["pic"]
MC = "{%s}" % NS["mc"]
V = "{%s}" % NS["v"]
REL = "{%s}" % NS["rel"]

RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
RT_DOCUMENT = RT + "officeDocument"
RT_STYLES = RT + "styles"
RT_NUMBERING = RT + "numbering"
RT_SETTINGS = RT + "settings"
RT_THEME = RT + "theme"
RT_HEADER = RT + "header"
RT_FOOTER = RT + "footer"
RT_FOOTNOTES = RT + "footnotes"
RT_ENDNOTES = RT + "endnotes"
RT_IMAGE = RT + "image"
RT_HYPERLINK = RT + "hyperlink"
RT_FONT_TABLE = RT + "fontTable"


def w(tag: str) -> str:
    return W + tag


def qn(prefixed: str) -> str:
    prefix, local = prefixed.split(":")
    return "{%s}%s" % (NS[prefix], local)


@dataclass
class Relationship:
    id: str
    type: str
    target: str
    mode: str  # "Internal" or "External"

    @property
    def external(self) -> bool:
        return self.mode == "External"


@dataclass
class Part:
    name: str  # zip name, e.g. "word/document.xml"
    data: bytes
    tree: etree._ElementTree | None = None
    dirty: bool = False
    rels: dict[str, Relationship] = field(default_factory=dict)
    rels_name: str | None = None
    rels_data: bytes | None = None
    rels_dirty: bool = False

    @property
    def root(self):
        if self.tree is None:
            parser = etree.XMLParser(remove_blank_text=False, huge_tree=True)
            self.tree = etree.ElementTree(etree.fromstring(self.data, parser))
        return self.tree.getroot()

    def resolve(self, rel_id: str) -> str | None:
        """Zip name of the internal part behind a relationship id."""
        rel = self.rels.get(rel_id)
        if rel is None or rel.external:
            return None
        base = posixpath.dirname(self.name)
        return posixpath.normpath(posixpath.join(base, rel.target)).lstrip("/")

    def rels_of_type(self, rtype: str) -> list[Relationship]:
        return [r for r in self.rels.values() if r.type == rtype]

    def serialise(self) -> bytes:
        if self.tree is None or not self.dirty:
            return self.data
        body = etree.tostring(self.tree.getroot(), encoding="UTF-8", xml_declaration=False)
        return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + body


def _rels_name(part_name: str) -> str:
    d, f = posixpath.split(part_name)
    return posixpath.join(d, "_rels", f + ".rels")


class Package:
    def __init__(self, path: str | None = None):
        self.path = path
        self.parts: dict[str, Part] = {}
        self.order: list[str] = []
        self._zip_infos: dict[str, zipfile.ZipInfo] = {}
        self.main: Part | None = None
        if path:
            self._load(path)

    # -- loading -----------------------------------------------------------

    def _load(self, path: str):
        with zipfile.ZipFile(path) as zf:
            raw: dict[str, bytes] = {}
            for info in zf.infolist():
                self.order.append(info.filename)
                self._zip_infos[info.filename] = info
                raw[info.filename] = zf.read(info.filename)
        for name, data in raw.items():
            if name.endswith("/"):
                continue
            if "/_rels/" in name or name.startswith("_rels/"):
                continue
            self.parts[name] = Part(name=name, data=data)
        for name, part in self.parts.items():
            rn = _rels_name(name)
            if rn in raw:
                part.rels_name = rn
                part.rels_data = raw[rn]
                part.rels = self._parse_rels(raw[rn])
        # package-level rels tell us which part is the main document
        root_rels = self._parse_rels(raw.get("_rels/.rels", b""))
        for rel in root_rels.values():
            if rel.type == RT_DOCUMENT:
                self.main = self.parts.get(rel.target.lstrip("/"))
        self._root_rels_data = raw.get("_rels/.rels", b"")
        self._raw_dirs = [n for n in self.order if n.endswith("/")]
        if self.main is None:
            self.main = self.parts.get("word/document.xml")
        if self.main is None:
            raise ValueError("Not a Word document: no main document part")

    @staticmethod
    def _parse_rels(data: bytes) -> dict[str, Relationship]:
        rels = {}
        if not data:
            return rels
        root = etree.fromstring(data)
        for el in root.iter(REL + "Relationship"):
            rid = el.get("Id")
            rels[rid] = Relationship(
                id=rid,
                type=el.get("Type"),
                target=el.get("Target"),
                mode=el.get("TargetMode", "Internal"),
            )
        return rels

    # -- part access -------------------------------------------------------

    def related(self, part: Part, rtype: str) -> Part | None:
        for rel in part.rels_of_type(rtype):
            name = part.resolve(rel.id)
            if name in self.parts:
                return self.parts[name]
        return None

    def part_for(self, part: Part, rel_id: str) -> Part | None:
        name = part.resolve(rel_id)
        return self.parts.get(name) if name else None

    @property
    def styles(self) -> Part | None:
        return self.related(self.main, RT_STYLES)

    @property
    def numbering(self) -> Part | None:
        return self.related(self.main, RT_NUMBERING)

    @property
    def settings(self) -> Part | None:
        return self.related(self.main, RT_SETTINGS)

    @property
    def theme(self) -> Part | None:
        return self.related(self.main, RT_THEME)

    @property
    def footnotes(self) -> Part | None:
        return self.related(self.main, RT_FOOTNOTES)

    @property
    def endnotes(self) -> Part | None:
        return self.related(self.main, RT_ENDNOTES)

    # -- writing new parts (images etc.) -------------------------------------

    def add_rel(self, part: Part, rtype: str, target: str, external: bool = False) -> str:
        n = 1
        while f"rId{n}" in part.rels:
            n += 1
        rid = f"rId{n}"
        part.rels[rid] = Relationship(rid, rtype, target, "External" if external else "Internal")
        part.rels_dirty = True
        if part.rels_name is None:
            part.rels_name = _rels_name(part.name)
        return rid

    def add_part(self, name: str, data: bytes, content_type: str | None = None) -> Part:
        p = Part(name=name, data=data)
        self.parts[name] = p
        if name not in self.order:
            self.order.append(name)
        if content_type:
            ct = self.parts.get("[Content_Types].xml")
            if ct is not None:
                ext = posixpath.splitext(name)[1].lstrip(".").lower()
                root = ct.root
                CT = "{%s}" % NS["ct"]
                have = any(d.get("Extension", "").lower() == ext for d in root.iter(CT + "Default"))
                if not have:
                    el = etree.SubElement(root, CT + "Default")
                    el.set("Extension", ext)
                    el.set("ContentType", content_type)
                    ct.dirty = True
        return p

    # -- saving ------------------------------------------------------------

    def _serialise_rels(self, part: Part) -> bytes:
        if not part.rels_dirty and part.rels_data is not None:
            return part.rels_data
        root = etree.Element(REL + "Relationships", nsmap={None: NS["rel"]})
        for rel in part.rels.values():
            el = etree.SubElement(root, REL + "Relationship")
            el.set("Id", rel.id)
            el.set("Type", rel.type)
            el.set("Target", rel.target)
            if rel.external:
                el.set("TargetMode", "External")
        return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n' + etree.tostring(root)

    def save(self, path: str | None = None):
        path = path or self.path
        tmp = path + ".part"
        written: set[str] = set()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            def put(name: str, data: bytes):
                if name in written:
                    return
                written.add(name)
                info = self._zip_infos.get(name)
                if info is not None:
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                else:
                    zi = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, data)

            for name in self.order:
                if name.endswith("/"):
                    continue
                if name == "_rels/.rels":
                    put(name, self._root_rels_data)
                elif name in self.parts:
                    put(name, self.parts[name].serialise())
                else:
                    # a .rels file: find its owner
                    for part in self.parts.values():
                        if part.rels_name == name:
                            put(name, self._serialise_rels(part))
                            break
            for name, part in self.parts.items():
                put(name, part.serialise())
                if part.rels_name and (part.rels or part.rels_data):
                    put(part.rels_name, self._serialise_rels(part))
        os.replace(tmp, path)
        self.path = path
