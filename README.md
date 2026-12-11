# Pero

A paged editor for Word documents (.docx) on Linux, with its own layout engine.

Office documents arrive as .docx and have to go back as .docx. Converting them through another format loses things,
so Pero edits the document's XML in place: it shows real pages, and whatever it does not understand is written back
untouched.

    pero file.docx        # or from the app menu / double-click a .docx

## Features
- Real pages: styles, numbering, tables, sections, headers and footers, footnotes, floating images, Word line
  heights and tab leaders.
- Saving keeps every part it did not change byte for byte.
- Undo/redo, bold/italic/underline, paragraphs, line and page breaks, zoom, PNG and PDF export, paste from HTML.

## Tech
Python 3, GTK 4, Pango and cairo. No converter in between.

## Layout
- `pero/docx/package.py`   zip container; untouched parts saved byte for byte
- `pero/docx/props.py`     style resolution (defaults -> style chain -> numbering -> direct)
- `pero/docx/numbering.py` list labels
- `pero/docx/document.py`  loaded document, media decoding, notes, new blank doc
- `pero/layout/text.py`    paragraph -> flat text + segments (runs, tabs, images, fields, notes)
- `pero/layout/para.py`    paragraph -> lines (Pango), tabs, leaders, Word line heights
- `pero/layout/engine.py`  sections, tables, pagination, headers/footers, footnotes, floats
- `pero/layout/render.py`  cairo drawing, PNG/PDF export
- `pero/edit.py`           XML editing: insert/delete/split/merge/format/undo snapshots
- `pero/ui/`               GTK window, page canvas (caret, selection, keys, mouse), theme

## Checks
- `tools/roundtrip.py [files]`  open+save must be byte-identical (by default every .docx under your home folder)
- `tools/render.py f.docx out/ [--pages 1,2] [--pdf out.pdf]`  headless render
- `tools/compare_breaks.py f.docx [-v]`  our page breaks vs the ones Word saved in the file
- `tools/edit_test.py f.docx out.docx`  scripted editing session + reopen + LibreOffice check
- `tools/smoke.py f.docx shot.png`  open a window, edit, screenshot

## Keys
Ctrl+O/S/Shift+S/N/W, Ctrl+Z/Y, Ctrl+B/I/U, Ctrl+A/C/X/V, Enter (paragraph),
Shift+Enter (line break), Ctrl+Enter (page break), Tab, Ctrl+arrows (words),
Ctrl+Home/End, Ctrl+scroll or Ctrl +/-/0 (zoom), click the zoom % to fit width.


## Licence
MIT, see `LICENSE`.

By [David Grubešić](https://github.com/DavidGrubesic).
