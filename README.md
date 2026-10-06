# Pero

A paged editor for Word documents (.docx), written for this machine.
Opens files made by Word, shows real pages, saves back to .docx without
converting: the document's XML is edited in place, so everything the
editor does not understand is written back untouched.

    pero file.docx        # or from the app menu / double-click a .docx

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

## Tools
- `tools/roundtrip.py [files]`  open+save must be byte-identical (all docx under ~ by default)
- `tools/render.py f.docx out/ [--pages 1,2] [--pdf out.pdf]`  headless render
- `tools/compare_breaks.py f.docx [-v]`  our page breaks vs the ones Word saved in the file
- `tools/edit_test.py f.docx out.docx`  scripted editing session + reopen + LibreOffice check
- `tools/smoke.py f.docx shot.png`  open a window, edit, screenshot

## Keys
Ctrl+O/S/Shift+S/N/W, Ctrl+Z/Y, Ctrl+B/I/U, Ctrl+A/C/X/V, Enter (paragraph),
Shift+Enter (line break), Ctrl+Enter (page break), Tab, Ctrl+arrows (words),
Ctrl+Home/End, Ctrl+scroll or Ctrl +/-/0 (zoom), click the zoom % to fit width.
