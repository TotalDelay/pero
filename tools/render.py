#!/usr/bin/env python3
"""Render a .docx to PNG pages or a PDF without opening a window.

  render.py file.docx out_dir [--pdf out.pdf] [--pages 1,2,5] [--dpi 96]
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pero.docx.document import Document  # noqa: E402
from pero.layout.engine import Engine  # noqa: E402
from pero.layout.render import render_pdf, render_png  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("docx")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--pdf")
    ap.add_argument("--pages")
    ap.add_argument("--dpi", type=float, default=96.0)
    a = ap.parse_args()
    t0 = time.time()
    doc = Document(a.docx)
    t1 = time.time()
    pages = Engine(doc).layout()
    t2 = time.time()
    print(f"load {t1 - t0:.2f}s, layout {t2 - t1:.2f}s, {len(pages)} pages")
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        idx = None
        if a.pages:
            idx = {int(x) - 1 for x in a.pages.split(",")}
        files = render_png(doc, pages, os.path.join(a.out, "page-%03d.png"), a.dpi, idx)
        print(f"png {time.time() - t2:.2f}s:", ", ".join(files))
    if a.pdf:
        render_pdf(doc, pages, a.pdf)
        print("pdf", a.pdf)


if __name__ == "__main__":
    main()
