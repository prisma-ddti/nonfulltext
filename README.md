# Thesis Non-Fulltext Splitter

Thesis Non-Fulltext Splitter extracts the five public sections (`Cover`, `Abstract`, `First Chapter`, `Last Chapter`, and `Bibliography`) from full-text thesis PDFs and writes `<stem>_NONFULLTEXT.pdf` for DSpace repositories.
Everything else is excluded, including front matter (such as approval sheets and prefaces), middle/discussion chapters, and appendices.

## How Detection Works

- The tool runs `pdftotext -layout` to inspect text page by page.
- Positional selection keeps the first and last detected chapters and drops everything between them so chapter title variations across faculties never matter.
- Safety guards suppress chapter ranges when fewer than two chapters are detected, suppress the last chapter when the table of contents lists a higher chapter number than the body, ignore mid-page chapter references, and warn when more than 5% of pages have no text layer (likely scanned).
- Detection supports Indonesian, English, and Arabic theses, including `pdftotext` bidi control characters and transposed Arabic ligatures.

## Requirements

- Python 3 (standard library only, no third-party packages).
- `poppler-utils` (`pdftotext`; `pdfseparate` and `pdfunite` serve as a CLI fallback when `qpdf` is unavailable).
- `qpdf` (required for `server.py`, and recommended for `splitter.py --emit` to preserve shared PDF resources and produce smaller files).

## Usage

### CLI

Inspect detected page ranges without writing output files:

```bash
python3 splitter.py examples/*.pdf
```

Write `<stem>_NONFULLTEXT.pdf` alongside each input file:

```bash
python3 splitter.py --emit examples/thesis.pdf
```

Run the built-in self-test suite:

```bash
python3 splitter.py --selftest
```

### Web UI

Start the local web server (binds to `127.0.0.1:8787` by default):

```bash
python3 server.py
```

Bind to all interfaces on a custom port for library LAN access:

```bash
python3 server.py --host 0.0.0.0 --port 8787
```

The web server has no authentication and is intended only for a trusted library LAN or intranet.
Uploads are limited to 150 MB, and generated output files are evicted automatically after 40 stored results.

## Limitations

- Scanned pages without an embedded text layer cannot be detected automatically and must be filled in manually.

> [!IMPORTANT]
> Always review detected page ranges before publishing, especially when a faculty merges discussion and conclusion into a single final chapter.

## License

Licensed under the Apache License, Version 2.0; see [LICENSE](LICENSE).
