# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/prisma-ddti/nonfulltext/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/prisma-ddti/nonfulltext/releases/tag/v0.1.0
