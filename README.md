# Thesis Non-Fulltext Splitter

Thesis Non-Fulltext Splitter extracts the four public sections (`Front Matter`, `First Chapter`, `Last Chapter`, and `Bibliography`) from full-text thesis PDFs and writes `<stem>_NONFULLTEXT.pdf` for DSpace repositories.
`Front Matter` covers from the cover up to before the first chapter while excluding tables of contents and lists of tables, figures, appendices, or abbreviations.
The tool excludes all other pages: tables of contents, lists of tables, figures, or appendices, all middle chapters including the discussion chapter, and appendices.

## How Detection Works

- The tool runs `pdftotext -layout` and reads the text of each page.
- Positional selection keeps the first and the last detected chapter and drops all chapters between them.
  Thus chapter titles, which differ between faculties, have no effect on the selection.
- Safety guards:
    - If the tool detects fewer than two chapters, it leaves the chapter ranges empty for manual entry.
    - If the table of contents lists a higher chapter number than the body, the tool leaves the last chapter range empty.
    - The tool ignores chapter references in the middle of a page.
    - If more than 5% of the pages have no text layer (likely scanned), the tool shows a warning.
- Detection supports Indonesian, English, and Arabic theses, including `pdftotext` bidi control characters and transposed Arabic ligatures.

## Requirements

The package names are the same on Debian-based and RPM-based distributions.

| Package         | Role                                                                                                                                   |
| --------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `python3`       | Runs `splitter.py`, `metadata.py`, and `server.py`. The tool uses only the standard library.                                           |
| `poppler-utils` | Supplies `pdftotext`. It also supplies `pdfseparate` and `pdfunite`, which the CLI uses when `qpdf` is not installed.                  |
| `qpdf`          | `server.py` needs it. `splitter.py --emit` also uses it when available, because it keeps shared PDF resources and makes smaller files. |

Debian and Ubuntu (`.deb`):

```bash
sudo apt install python3 poppler-utils qpdf
```

Fedora and RHEL (`.rpm`):

```bash
sudo dnf install python3 poppler-utils qpdf
```

## Usage

### CLI

Show the detected page ranges without writing output files:

```bash
python3 splitter.py examples/*.pdf
```

Write `<stem>_NONFULLTEXT.pdf` next to each input file:

```bash
python3 splitter.py --emit examples/thesis.pdf
```

Print a draft title, author, and Indonesian abstract for DSpace, plus review warnings, after the page ranges:

```bash
python3 splitter.py --metadata examples/thesis.pdf
```

Run the built-in self-test suites:

```bash
python3 splitter.py --selftest
python3 metadata.py --selftest
python3 server.py --selftest
```

### Web UI

Start the local web server.
By default, it binds to `127.0.0.1:8787`:

```bash
python3 server.py
```

To give access on the library LAN, bind to all interfaces on a custom port:

```bash
python3 server.py --host 0.0.0.0 --port 8787
```

The result page has a `Lihat` button and an `Unduh` button for each output PDF.
`Lihat` opens the PDF in a new browser tab without saving it, so staff can check it first, and `Unduh` saves the file for the DSpace upload.
PDF responses carry `Cache-Control: no-store`, so the browser does not keep them in its disk cache.
Staff browsers must open PDFs in the browser instead of downloading them, which is the default in Chrome, Edge, and Firefox.
Under `Halaman PDF Publik`, the result page shows every page of the public PDF as a small sheet, grouped by section.
Click a sheet to leave that page out, and click it again to put it back; `Lihat` and `Unduh` then use only the pages that stay in.
The list holds only the detected public pages, so staff can remove pages but cannot add them.

After each run, the result page shows a collapsed panel named `Draf metadata untuk DSpace`.
It holds editable draft values for the title, the author (`Last, First`), and the Indonesian abstract, which `metadata.py` extracts from the PDF.
Each field has a `Salin` button that copies the value, and it also works on a plain HTTP LAN address.
Notes in the panel tell staff which values to check, because the draft is a starting point and not a final record.
If extraction fails, the panel does not appear and the public PDF is still produced.

The web server has no authentication.
Use it only on a trusted library LAN or intranet.
The server accepts uploads of 150 MB or less.
It keeps at most the 40 most recent output files, up to 256 MiB in total, and deletes older files automatically.

### Docker

Each release publishes a distroless image to `ghcr.io/prisma-ddti/nonfulltext`.
Start it with the hardened settings in `docker-compose.yaml`:

```bash
docker compose up -d
```

The server then listens on port 8787 of the host.
Compose reads `NONFULLTEXT_INSTITUTION`, `NONFULLTEXT_WATERMARK`, and `NONFULLTEXT_WATERMARK_PATH` from `.env`, if the file exists (see `.env.example`).

### Output Metadata

The public file keeps the title and author of the full-text PDF, marks itself as the non-fulltext version, and names this tool as its producer.
`server.py` loads `.env` automatically when present, without overriding variables already set in the environment.
To set the institution name for `splitter.py` or override `.env` from a POSIX shell, export `NONFULLTEXT_INSTITUTION` first:

```bash
set -a; . ./.env; set +a; python3 splitter.py --emit examples/thesis.pdf
```

### Watermark

Watermarking is disabled by default.
When `qpdf` is installed, enable it with `NONFULLTEXT_WATERMARK=true` (overlaying `assets/watermark.png` or `NONFULLTEXT_WATERMARK_PATH` onto every page of the public PDF, scaled to each page's dimensions) or per run with `--watermark <path>` in `splitter.py`.
`assets/watermark.png` is ignored by Git so each institution can place its own watermark there, and `docker-compose.yaml` mounts `./assets` into `/app/assets` read-only.
To use a custom `.png` or `.pdf` watermark with `NONFULLTEXT_WATERMARK=true`, set `NONFULLTEXT_WATERMARK_PATH` in the environment.
When the watermark is on, the web UI also offers `<stem>_FULLTEXT_WATERMARK.pdf`, which holds every page of the uploaded PDF with the same watermark.
That file keeps the metadata of the uploaded PDF, and staff must never upload it as the public file.

## Limitations

- The tool cannot detect sections on scanned pages that have no embedded text layer.
  For these pages, enter the page ranges manually.

> [!IMPORTANT]
> Always review the detected page ranges before publishing, especially when a faculty merges discussion and conclusion into a single final chapter.

## License

This project uses the Apache License, Version 2.0.
See [LICENSE](LICENSE).
