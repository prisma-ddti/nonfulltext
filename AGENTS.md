# Project Overview

A university library uploads every undergraduate thesis, master's thesis, and dissertation to its DSpace repository in two versions: the full text, kept private, and a public file.
This project builds the public file, named `<stem>_NONFULLTEXT.pdf`.
The public file holds four sections, in document order: front matter, first chapter, last chapter, and bibliography.
Everything else stays out: tables of contents, lists of tables, figures, appendices, or abbreviations, every middle chapter, and the appendices.

The invariant that matters most: the discussion chapter never reaches the public file.
Faculties place it differently, in Chapter IV in one template and Chapter V in another, so the code never reads chapter titles.
It uses **positional selection**: keep the first and the last detected chapter, drop every chapter between them.
A detection miss that shifts which chapter counts as "last" publishes the discussion, so judge every change to detection by what it does to the public file.

## Pipeline

1. `read_pages`: `pdftotext -layout`, split on form feed, one string per page.
2. `find_headings`: per page, match heading patterns line by line and emit `(page, kind, numeral)`; pages that look like a table of contents or list emit `"list"` and contribute no chapters.
3. `propose_ranges`: turn headings into lists of inclusive 1-based page ranges per `LABELS` key; an empty list means the staff member fills that row in by hand.
4. `emit_public_pdf`: join the ranges with `qpdf --pages`; `pdfseparate`/`pdfunite` is a CLI-only fallback.
5. `apply_watermark`: overlay `assets/watermark.png` (disabled by default; controlled by `NONFULLTEXT_WATERMARK` and `NONFULLTEXT_WATERMARK_PATH`) onto every public page scaled to its `MediaBox` (qpdf only).
6. `write_metadata`: set the PDF Info dictionary and drop XMP (qpdf only).

In the web UI only, when `resolve_watermark()` returns a path, `emit_fulltext_pdf` copies the upload to `<stem>_FULLTEXT_WATERMARK.pdf` and applies the same watermark; it never calls `write_metadata`, because that marks a file as the public version.

`metadata.py` runs beside the pipeline, never inside it.
`extract_metadata(pdf, ranges, headings, total)` returns a `MetadataResult` with a draft title, author (`Last, First`), Indonesian abstract, and review warning codes.
It feeds only the `--metadata` CLI output and the web UI draft panel, and it must not change detection, the page ranges, or the `/Title` and `/Author` of the public file.
A failure in it must never block the public PDF: `splitter.py` and `server.py` catch the exception and carry on without a draft.
`server.py` maps every warning code to an Indonesian note in `UI_META_NOTES`, so add a note there when `metadata.py` gains a code.

## Input quirks

The input is real student PDFs from many faculty templates, in Indonesian, English, and Arabic.
The source carries no comments. Before changing a pattern, read `git log -p -S '<pattern>' -- splitter.py`: the comments that commit `641c8b6` held record the real thesis that forced each pattern.

- `pdftotext` transposes Arabic lam-alif ligatures (`المراجع` arrives as `املراجع`) and wraps right-to-left runs in invisible bidi controls. Arabic patterns match stems, and `BIDI` strips the controls before anchored matching.
- Arabic chapters are numbered by word, so `ARABIC_CHAPTER` hits are numbered by order of appearance.
- Contents pages repeat every heading; they are recognised by dot or ellipsis leaders, or by three or more chapters on one sheet.
- Scanned pages carry no text layer and are invisible to detection; `scanned_pages` warns when they exceed 5% of the document.

## Verifying a change

Run `python3 splitter.py --selftest`; it prints `selftest ok` or fails on an assert.
Run `python3 metadata.py --selftest` too; it prints `metadata selftest ok`.
Run `python3 server.py --selftest` too; it prints `server selftest ok`, and its PDF round trips run only when `qpdf` and `pdftotext` are installed.
Metadata fixtures use synthetic names and text, never content copied from `examples/` PDFs.
Every detection change ships with a new fixture in `selftest()` that fails before the change and passes after.
Fixtures copy text exactly as `pdftotext` returned it, transposed Arabic and bidi controls included, so a test goes red if a pattern is "corrected" back to proper spelling.
Against real PDFs: `python3 splitter.py <pdf>...`, add `--emit` to write the public file and `--metadata` to print the draft title, author, abstract, and review warnings.
CI never builds the image: after a `Dockerfile` change, build it and run `--selftest` inside.

## Releasing

Only when the user asks: add `## [X.Y.Z] - <date>` to `CHANGELOG.md`, then push `git tag -s vX.Y.Z`.

## Conventions

- Python stdlib only; external tools are `pdftotext` (poppler-utils) and `qpdf`.
- `LABELS` in `splitter.py` is the single source of truth for section keys and order; `server.py` maps those keys to Indonesian UI labels in `UI_LABELS`.
- All code, identifiers, CLI error messages, and CLI reports are in English; web UI text in `server.py` is in Indonesian following ASD-STE100 clarity principles.
- Calls to `pdftotext` and `qpdf` carry `timeout=TIMEOUT`, because the PDFs are untrusted.
- Metadata values come from untrusted PDFs: `server.py` escapes them with `html.escape(value, quote=True)` and the copy buttons reference fields by id.
- The web server has no authentication and binds to `127.0.0.1` by default; it is meant for the library LAN only.
- The web UI page selection only removes pages: `subset_spec` rejects any page outside the detected public pages, and `emit_subset_pdf` cuts the stored public PDF, so the watermark is never applied twice.
