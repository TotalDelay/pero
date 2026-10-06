"""A loaded document: package + resolved styles + numbering + media + notes."""
from __future__ import annotations

import io
import posixpath

import cairo
from lxml import etree

from .numbering import Numbering
from .package import (RT_IMAGE, W, Package, Part, w)
from .props import Styles


class Document:
    def __init__(self, path: str | None = None):
        self.pkg = Package(path) if path else new_package()
        self.path = self.pkg.path
        self.reload_styles()
        self._image_cache: dict[str, object] = {}
        self.layout_cache: dict = {}
        self.dirty = False

    def reload_styles(self):
        self.styles = Styles(self.pkg)
        self.numbering = Numbering(self.pkg, self.styles)
        self.layout_cache = {}

    @property
    def main(self) -> Part:
        return self.pkg.main

    @property
    def body(self) -> etree._Element:
        return self.main.root.find(w("body"))

    def body_blocks(self) -> list[etree._Element]:
        """Block-level children of the body, unwrapping structured document tags."""
        out = []

        def visit(el):
            for child in el:
                if child.tag in (w("p"), w("tbl")):
                    out.append(child)
                elif child.tag == w("sdt"):
                    c = child.find(w("sdtContent"))
                    if c is not None:
                        visit(c)
                elif child.tag in (w("customXml"), w("ins"), w("moveTo")):
                    visit(child)
        visit(self.body)
        return out

    def final_sectpr(self):
        return self.body.find(w("sectPr"))

    # -- media -----------------------------------------------------------------

    def resolve_media(self, part: Part, rid: str):
        name = part.resolve(rid)
        if name is None:
            return None
        p = self.pkg.parts.get(name)
        if p is None:
            return None
        return p.data, posixpath.splitext(name)[1].lower().lstrip(".")

    def image_surface(self, data: bytes, ext: str, key: str | None = None):
        """Decode image bytes to a cairo surface; None if the format is unsupported."""
        key = key or ("%d:%s" % (hash(data), ext))
        if key in self._image_cache:
            return self._image_cache[key]
        surf = None
        try:
            if ext == "png":
                surf = cairo.ImageSurface.create_from_png(io.BytesIO(data))
            elif ext in ("jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp"):
                from PIL import Image
                im = Image.open(io.BytesIO(data))
                im.load()
                buf = io.BytesIO()
                im.convert("RGBA").save(buf, "PNG")
                buf.seek(0)
                surf = cairo.ImageSurface.create_from_png(buf)
            elif ext == "svg":
                surf = _svg_surface(data)
            elif ext in ("emf", "wmf"):
                surf = _emf_surface(data)
        except Exception:  # noqa: BLE001 - any decode failure -> placeholder
            surf = None
        self._image_cache[key] = surf
        return surf

    # -- notes -----------------------------------------------------------------

    def note_elements(self, kind: str) -> dict[str, etree._Element]:
        part = self.pkg.footnotes if kind == "footnote" else self.pkg.endnotes
        if part is None:
            return {}
        tag = w("footnote") if kind == "footnote" else w("endnote")
        return {n.get(W + "id"): n for n in part.root.findall(tag)}

    def note_part(self, kind: str):
        return self.pkg.footnotes if kind == "footnote" else self.pkg.endnotes

    # -- saving ----------------------------------------------------------------

    def mark_dirty(self):
        self.main.dirty = True
        self.dirty = True

    def save(self, path: str | None = None):
        self.pkg.save(path)
        self.path = self.pkg.path
        self.dirty = False

    def settings_compat_mode(self) -> int:
        s = self.pkg.settings
        if s is None:
            return 15
        for cs in s.root.iter(w("compatSetting")):
            if cs.get(W + "name") == "compatibilityMode":
                try:
                    return int(cs.get(W + "val", 15))
                except ValueError:
                    return 15
        return 12

    def even_odd_headers(self) -> bool:
        s = self.pkg.settings
        if s is None:
            return False
        e = s.root.find(w("evenAndOddHeaders"))
        return e is not None and e.get(W + "val", "1") not in ("0", "false")


def _svg_surface(data: bytes):
    try:
        import gi
        gi.require_version("Rsvg", "2.0")
        from gi.repository import Rsvg
    except (ImportError, ValueError):
        return None
    h = Rsvg.Handle.new_from_data(data)
    dim = h.get_intrinsic_size_in_pixels()
    wpx, hpx = (int(dim[1]) or 300, int(dim[2]) or 200) if dim[0] else (300, 200)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, wpx, hpx)
    cr = cairo.Context(surf)
    rect = Rsvg.Rectangle()
    rect.x, rect.y, rect.width, rect.height = 0, 0, wpx, hpx
    h.render_document(cr, rect)
    return surf


def _emf_surface(data: bytes):
    """EMF/WMF are Windows metafiles; decode through LibreOffice or
    ImageMagick if either exists, else show a placeholder."""
    import shutil
    import subprocess
    import tempfile
    import os
    for tool in ("magick", "convert"):
        exe = shutil.which(tool)
        if exe:
            with tempfile.TemporaryDirectory() as td:
                src = os.path.join(td, "in.emf")
                dst = os.path.join(td, "out.png")
                with open(src, "wb") as f:
                    f.write(data)
                try:
                    subprocess.run([exe, "-density", "150", src, dst], check=True,
                                   capture_output=True, timeout=20)
                    return cairo.ImageSurface.create_from_png(dst)
                except Exception:  # noqa: BLE001
                    break
    return None


MINIMAL_DOC = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body><w:p/><w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1417" w:right="1417" w:bottom="1417" w:left="1417" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>"""

MINIMAL_STYLES = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/><w:lang w:val="hr-HR"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="160" w:line="259" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="240" w:after="0"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:rFonts w:ascii="Calibri Light" w:hAnsi="Calibri Light"/><w:color w:val="2F5496"/><w:sz w:val="32"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="40" w:after="0"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:rFonts w:ascii="Calibri Light" w:hAnsi="Calibri Light"/><w:color w:val="2F5496"/><w:sz w:val="26"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/><w:contextualSpacing/></w:pPr><w:rPr><w:rFonts w:ascii="Calibri Light" w:hAnsi="Calibri Light"/><w:spacing w:val="-10"/><w:sz w:val="56"/></w:rPr></w:style></w:styles>"""

CONTENT_TYPES = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Default Extension="jpeg" ContentType="image/jpeg"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/><Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>"""

ROOT_RELS = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>"""

DOC_RELS = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>"""


def new_package() -> Package:
    """An empty A4 document with a Normal style and two headings."""
    import tempfile
    import zipfile
    import os
    fd, tmp = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", ROOT_RELS)
        zf.writestr("word/document.xml", MINIMAL_DOC)
        zf.writestr("word/_rels/document.xml.rels", DOC_RELS)
        zf.writestr("word/styles.xml", MINIMAL_STYLES)
    pkg = Package(tmp)
    os.unlink(tmp)
    pkg.path = None
    return pkg
