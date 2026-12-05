# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.1] - 2026-12-06

### Changed

- `docker-compose.yaml` limits the service to one CPU core.

## [0.2.0] - 2026-12-06

### Added

- Page map on the web UI result page. It shows the public pages and the private pages of the thesis, and it labels the middle chapters as private.
- Metadata in the public PDF: `Subject` marks the non-fulltext version, `Producer` names this tool and its GitHub repository, and `NonFulltextPages` and `NonFulltextSourcePages` record the source pages.
- `NONFULLTEXT_INSTITUTION` environment variable that adds the institution name to the PDF metadata. The tool also reads it from `.env` through the shell or Docker Compose.
- Distroless container image on `ghcr.io/prisma-ddti/nonfulltext`, with build provenance attestation.
- `docker-compose.yaml` with a read-only file system, no capabilities, and memory and process limits.

### Changed

- The web UI upload form accepts a dropped PDF and shows the name of the selected file.
- The result page shows the length of each section and a review reminder before the download button.
- The public PDF no longer carries the XMP metadata stream of the full-text PDF.

## [0.1.0] - 2026-12-05

First public release.

### Added

- `splitter.py` CLI that detects five public sections in a full-text thesis PDF: cover, abstract, first chapter, last chapter, and bibliography.
- `--emit` option that writes `<stem>_NONFULLTEXT.pdf` next to the input file.
- Positional chapter selection that keeps the first and the last detected chapter and drops all middle chapters, including the discussion chapter.
- Detection for Indonesian, English, and Arabic theses, including transposed Arabic ligatures and bidi control characters from `pdftotext`.
- Table of contents detection by dot or ellipsis leaders, or by three or more chapters on one page.
- Safety guards that leave a chapter range empty for manual entry when fewer than two chapters are found, or when the table of contents lists more chapters than the body.
- Bibliography estimate when the bibliography has no heading, marked as estimated in the report.
- Warning when more than 5% of the pages have no text layer.
- `server.py` web UI for library staff, with uploads of 150 MB or less and a download link for the public file.
- `qpdf` page joining, with a `pdfseparate` and `pdfunite` fallback for the CLI.
- `--selftest` option that runs the built-in fixture suite.

[Unreleased]: https://github.com/prisma-ddti/nonfulltext/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/prisma-ddti/nonfulltext/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/prisma-ddti/nonfulltext/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/prisma-ddti/nonfulltext/releases/tag/v0.1.0
