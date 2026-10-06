#!/usr/bin/env python3
"""Compare our pagination with the page breaks Word recorded in the file
(<w:lastRenderedPageBreak/>). Prints the page Word assigned to each
paragraph vs ours, and a summary of mismatches.

  compare_breaks.py file.docx [-v]
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pero.docx.document import Document  # noqa: E402
from pero.docx.package import W, w  # noqa: E402
from pero.layout.engine import Engine  # noqa: E402


def main():
    path = sys.argv[1]
    verbose = "-v" in sys.argv
    doc = Document(path)
    pages = Engine(doc).layout()
    ours = {}
    for p in pages:
        for ln in p.lines:
            if ln.elem not in ours:
                ours[ln.elem] = p.index + 1
    body = doc.body
    word_page = 1
    rows = []
    has_lrpb = body.find(".//" + w("lastRenderedPageBreak")) is not None
    if not has_lrpb:
        print("file has no lastRenderedPageBreak marks (not saved by Word)")
        return
    for p in body.iter(w("p")):
        # a break inside this paragraph means Word started a new page here
        # (before the text that follows the mark; we count the paragraph as
        # starting on the page of its first character)
        marks = p.findall(".//" + w("lastRenderedPageBreak"))
        text = "".join(t.text or "" for t in p.iter(w("t")))
        first_char_page = word_page
        if marks:
            # is the mark before any text?
            before = True
            for el in p.iter():
                if el.tag == w("lastRenderedPageBreak"):
                    break
                if el.tag == w("t") and (el.text or "").strip():
                    before = False
                    break
            if before:
                first_char_page = word_page + 1
            word_page += len(marks)
        if p.find(w("pPr") + "/" + w("sectPr")) is not None:
            pass
        rows.append((first_char_page, ours.get(p), text[:60]))
    mism = [(a, b, t) for a, b, t in rows if b is not None and a != b]
    for a, b, t in rows:
        if verbose or (b is not None and a != b):
            print(f"word {a:3}  ours {b if b else '-':>3}  {t}")
    print(f"\n{len(rows)} paragraphs, {len(mism)} on a different page, "
          f"word pages ~{word_page}, ours {len(pages)}")


if __name__ == "__main__":
    main()
