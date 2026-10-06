#!/usr/bin/env python3
"""Round-trip test: open every .docx given (or found under ~), save it to a
temp file, and verify

  1. untouched:  every zip entry's bytes are identical to the original
  2. reserialised: after forcing the main document tree through lxml and
     back, the XML is canonically identical (same elements, attributes, text)

Usage: roundtrip.py [files or directories...]
"""
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from lxml import etree

from pero.docx.package import Package


def find_docx(paths):
    if not paths:
        paths = [os.path.expanduser("~")]
    for p in paths:
        if os.path.isfile(p):
            yield p
        else:
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
                for f in files:
                    if f.lower().endswith(".docx") and not f.startswith("~$"):
                        yield os.path.join(root, f)


def entries(path):
    with zipfile.ZipFile(path) as zf:
        return {i.filename: zf.read(i.filename) for i in zf.infolist() if not i.filename.endswith("/")}


def canon(data: bytes) -> bytes:
    root = etree.fromstring(data, etree.XMLParser(huge_tree=True))
    return etree.tostring(root, method="c14n")


def check(path):
    orig = entries(path)
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "out.docx")
        pkg = Package(path)
        pkg.save(out)
        new = entries(out)
        missing = set(orig) - set(new)
        extra = set(new) - set(orig)
        changed = [n for n in orig if n in new and orig[n] != new[n]]
        problems = []
        if missing:
            problems.append(f"missing {sorted(missing)}")
        if extra:
            problems.append(f"extra {sorted(extra)}")
        if changed:
            problems.append(f"changed {changed}")

        # 2. force reserialisation of every xml part and compare canonically
        pkg = Package(path)
        for part in pkg.parts.values():
            if part.name.endswith(".xml") or part.name.endswith(".rels"):
                try:
                    part.root
                    part.dirty = True
                except etree.XMLSyntaxError as e:
                    problems.append(f"{part.name}: parse error {e}")
        pkg.save(out)
        new = entries(out)
        for n in orig:
            if n.endswith(".xml") and n in new and orig[n] != new[n]:
                try:
                    if canon(orig[n]) != canon(new[n]):
                        problems.append(f"{n}: canonical mismatch after reserialise")
                except etree.XMLSyntaxError as e:
                    problems.append(f"{n}: {e}")
        return problems


def main():
    ok = bad = 0
    for path in find_docx(sys.argv[1:]):
        try:
            problems = check(path)
        except Exception as e:  # noqa: BLE001
            problems = [f"exception: {type(e).__name__}: {e}"]
        if problems:
            bad += 1
            print("FAIL", path)
            for p in problems:
                print("     ", p)
        else:
            ok += 1
            print("ok  ", path)
    print(f"\n{ok} ok, {bad} failed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
