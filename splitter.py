#!/usr/bin/env python3
"""Detect thesis sections and build the public non-fulltext PDF.

Runs `pdftotext -layout` on each PDF, applies heading heuristics to locate
the four public sections (front matter, first chapter, last chapter, and
bibliography), excluding tables of contents and lists of tables, figures,
or appendices, and prints the detected page ranges. Pass --emit to write
`<stem>_NONFULLTEXT.pdf`.

    python3 splitter.py examples/*.pdf
    python3 splitter.py --emit examples/thesis.pdf
    python3 splitter.py --selftest

Requires poppler-utils (pdftotext) and, for --emit, qpdf (or pdfunite).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}

TIMEOUT = 120

REPOSITORY_URL = "https://github.com/prisma-ddti/nonfulltext"
PRODUCER = f"Thesis Non-Fulltext Splitter ({REPOSITORY_URL})"
INSTITUTION_ENV = "NONFULLTEXT_INSTITUTION"

LABELS = {
    "front_matter": "Front Matter",
    "first_chapter": "First Chapter",
    "last_chapter": "Last Chapter",
    "bibliography": "Bibliography",
}

SCANNED_SHARE = 0.05
SCANNED_WARNING = (
    "{n} pages have no text layer and may be scanned. "
    "Sections on those pages will not be detected."
)

CHAPTER = re.compile(r"^\s*(?i:BAB)\s+([IVX]+|[ivx]+|l|\d+)\b")

ARABIC_CHAPTER = re.compile(r"^\s*الفصل\s+[اأإآ]")

APPENDIX = re.compile(r"^\s*(LAMPIRAN|(?:ال|ا)?م[لا]+حق)\b", re.IGNORECASE)

BIDI = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")

BIBLIOGRAPHY = re.compile(
    r"(DAFTAR\s+(PUSTAKA|RUJUKAN|REFERENSI|ACUAN)"
    r"|REFERENSI|REFERENCES|KEPUSTAKAAN|BIBLIOGRAFI"
    r"|قائمة\s+.*راجع\S*)\s*[:.]?",
    re.IGNORECASE,
)

CITATION = re.compile(r"\(\d{4}[a-z]?\)|https?://|doi\.org", re.IGNORECASE)

LIST_HEADING = re.compile(
    r"(?:"
    r"DAFTAR\s+(?:ISI|TABEL|GAMBAR|LAMPIRAN|SINGKATAN|SIMBOL|LAMBANG|NOTASI|ISTILAH|BAGAN|SKEMA|GRAFIK|DIAGRAM|PETA|RUMUS|PERSAMAAN|AKRONIM)"
    r"(?:\s+(?:DAN|&)\s+(?:ISI|TABEL|GAMBAR|LAMPIRAN|SINGKATAN|SIMBOL|LAMBANG|NOTASI|ISTILAH|BAGAN|SKEMA|GRAFIK|DIAGRAM|PETA|RUMUS|PERSAMAAN|AKRONIM))?"
    r"|TABLE\s+OF\s+CONTENTS?|CONTENTS"
    r"|LIST\s+OF\s+(?:TABLES|FIGURES|APPENDICES|ABBREVIATIONS|SYMBOLS|NOTATIONS|CHARTS|DIAGRAMS|MAPS|EQUATIONS|ILLUSTRATIONS)"
    r"(?:\s+(?:AND|&)\s+(?:TABLES|FIGURES|APPENDICES|ABBREVIATIONS|SYMBOLS|NOTATIONS|CHARTS|DIAGRAMS|MAPS|EQUATIONS|ILLUSTRATIONS))?"
    r"|فهرس(?:\s+(?:البحث|المحتويات|احملتويات|الموضوعات|املوضوعات|الجداول|اجلداول|الأشكال|األشكال|الملاحق|املالحق))?"
    r"|(?:محتويات|حمتوايت)(?:\s+البحث)?"
    r"|قائمة\s+(?:المحتويات|احملتويات|الجداول|اجلداول|الأشكال|األشكال|الرسوم|الملاحق|املالحق|الرموز|المختصرات|املختصرات)"
    r")\s*[:.]?",
    re.IGNORECASE,
)

TOC_LINE = re.compile(r"\.{6,}|…{2,}")

TOC_ENTRY = re.compile(
    r"(?:"
    r"\S.*(?:\.{6,}|…{2,})\s*(?:\d{1,3}|[ivxl]{1,6}|Error!\s*Bookmark\s+not\s+defined\.?)\s*$"
    r"|[\u0600-\u06ff].*\b\d{1,3}\s+(?:\.{6,}|…{2,})"
    r")",
    re.IGNORECASE,
)


def roman_to_int(text):
    if text.isdigit():
        return int(text)
    total, previous = 0, 0
    for char in reversed(text.upper()):
        value = ROMAN.get(char, 0)
        total = total - value if value < previous else total + value
        previous = max(previous, value)
    return total


def read_pages(pdf_path):
    """Return the text of each page as a list. Index 0 holds page 1."""
    result = subprocess.run(
        ["pdftotext", "-layout", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {result.stderr.strip()}")
    pages = result.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def find_headings(pages):
    """Return a (page_number, kind, numeral) tuple for each heading.

    A chapter on a table of contents page gets the kind "toc_chapter", and
    table of contents or list pages get the kind "list".
    """
    found = []
    for index, text in enumerate(pages, start=1):
        page_chapters, others = [], []
        lines = [BIDI.sub("", line) for line in text.splitlines()]

        contents = any(TOC_LINE.search(line) for line in lines)
        has_toc_entry = any(TOC_ENTRY.search(line) for line in lines)
        is_list_page = False

        pos = 0
        for line in lines:
            if not line.strip():
                continue
            cur_pos = pos
            pos += 1
            match = CHAPTER.match(line)
            if match:
                token = match.group(1)
                num = 1 if token == "l" else roman_to_int(token)
                page_chapters.append((cur_pos, num))
                continue
            if ARABIC_CHAPTER.match(line):
                page_chapters.append((cur_pos, 0))
                continue
            if TOC_LINE.search(line):
                continue
            stripped = line.strip()
            if BIBLIOGRAPHY.fullmatch(stripped):
                others.append((index, "bibliography", 0))
            elif APPENDIX.match(line):
                others.append((index, "appendix", 0))
            elif LIST_HEADING.fullmatch(stripped):
                is_list_page = True

        if is_list_page or has_toc_entry or len(page_chapters) >= 3:
            others.append((index, "list", 0))

        if contents or is_list_page or len(page_chapters) >= 3:
            for _, num in page_chapters:
                found.append((index, "toc_chapter", num))
        else:
            for cur_pos, num in page_chapters:
                if cur_pos < 3:
                    found.append((index, "chapter", num))
        found.extend(others)

    sequence = 0
    toc_sequence = 0
    seen_body_chapter = False
    numbered = []
    for page, kind, numeral in found:
        if kind == "chapter":
            seen_body_chapter = True
            if numeral == 0:
                sequence += 1
                numeral = sequence
        elif kind == "toc_chapter" and numeral == 0:
            if seen_body_chapter:
                continue
            toc_sequence += 1
            numeral = toc_sequence
        numbered.append((page, kind, numeral))
    return numbered


def scanned_pages(pages):
    """Return the number of pages with no usable text layer.

    Return 0 when this number is not more than SCANNED_SHARE of all pages.
    """
    blank = sum(1 for page in pages if len(page.strip()) < 50)
    return blank if blank > len(pages) * SCANNED_SHARE else 0


def guess_bibliography_start(pages, first, last):
    """Return the first page from first to last that looks like a reference list.

    Return None when no page in this window looks like a reference list.
    """
    for page in range(first, last + 1):
        hits = sum(1 for line in pages[page - 1].splitlines() if CITATION.search(line))
        if hits >= 3:
            return page
    return None


def group_pages(page_numbers):
    """Collapse sorted 1-based page numbers into inclusive (start, end) ranges."""
    spans = []
    for page in page_numbers:
        if spans and page == spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], page)
        else:
            spans.append((page, page))
    return spans


def propose_ranges(pages, headings):
    """Return the page ranges of each public section and the set of estimated keys.

    A range list is empty when detection fails.
    The staff member then enters that range manually.
    """
    total = len(pages)
    occurrences = {}
    for page, kind, numeral in headings:
        if kind == "chapter":
            occurrences.setdefault(numeral, []).append(page)

    chapters, floor = {}, 0
    for numeral in sorted(occurrences):
        page = next((p for p in occurrences[numeral] if p > floor), None)
        if page:
            chapters[numeral] = page
            floor = page
    ordered = sorted(chapters)
    first_chapter_page = chapters.get(1) or (chapters[ordered[0]] if ordered else None)

    last_chapter_page = chapters[ordered[-1]] if ordered else None

    max_toc_chapter = max((n for _, k, n in headings if k == "toc_chapter"), default=0)
    if len(ordered) < 2:
        first_chapter = None
        last_chapter = None
    else:
        first_chapter = first_chapter_page
        last_chapter = None if max_toc_chapter > ordered[-1] else last_chapter_page

    appendix_page = next(
        (
            p
            for p, k, _ in headings
            if k == "appendix" and (last_chapter_page is None or p > last_chapter_page)
        ),
        None,
    )
    bibliography_page = next(
        (
            p
            for p, k, _ in headings
            if k == "bibliography"
            and (last_chapter_page is None or p > last_chapter_page)
        ),
        None,
    )

    ranges = {}
    guessed = set()

    if bibliography_page is None and last_chapter:
        window_end = (appendix_page - 1) if appendix_page else total
        if window_end > last_chapter:
            bibliography_page = guess_bibliography_start(
                pages, last_chapter + 1, window_end
            )
            if bibliography_page:
                guessed.add("bibliography")

    list_pages = {p for p, k, _ in headings if k == "list"}
    front_stop = first_chapter or chapters.get(1)
    if front_stop:
        ranges["front_matter"] = group_pages(
            p for p in range(1, front_stop) if p not in list_pages
        )
    else:
        ranges["front_matter"] = []

    if first_chapter:
        stop = min([p for p in chapters.values() if p > first_chapter] + [total + 1])
        ranges["first_chapter"] = [(first_chapter, stop - 1)]
    else:
        ranges["first_chapter"] = []

    if last_chapter:
        if bibliography_page and bibliography_page > last_chapter:
            stop = bibliography_page
        elif appendix_page and appendix_page > last_chapter:
            stop = appendix_page
        else:
            stop = total + 1
        ranges["last_chapter"] = [(last_chapter, stop - 1)]
    else:
        ranges["last_chapter"] = []

    if bibliography_page:
        stop = next(
            (p for p, k, _ in headings if k == "appendix" and p > bibliography_page),
            total + 1,
        )
        ranges["bibliography"] = [(bibliography_page, stop - 1)]
    else:
        ranges["bibliography"] = []

    return ranges, guessed


def pdf_date(moment):
    """Return the moment as a PDF date string, for example D:20261206103005+07'00'."""
    offset = moment.strftime("%z")
    return f"D:{moment:%Y%m%d%H%M%S}{offset[:3]}'{offset[3:]}'"


def public_info(info, spec, source_pages, institution, moment):
    """Return the Info dictionary of the public PDF, in qpdf JSON form.

    The result keeps every entry of the source dictionary.
    It sets Subject, Producer, and ModDate, and it adds the page audit entries.
    It adds the Institution entry only when institution is not empty.
    """
    origin = f" from {institution}" if institution else ""
    updated = dict(info)
    updated.update(
        {
            "/Subject": f"u:Public non-fulltext version{origin}: "
            + ", ".join(LABELS.values()),
            "/Producer": f"u:{PRODUCER}",
            "/ModDate": f"u:{pdf_date(moment)}",
            "/NonFulltextPages": f"u:{spec}",
            "/NonFulltextSourcePages": f"u:{source_pages}",
        }
    )
    if institution:
        updated["/Institution"] = f"u:{institution}"
    return updated


def institution_name(raw):
    """Return the institution name without outer spaces and one pair of outer quotes.

    A .env file needs the quotes for the shell, but docker --env-file keeps them.
    """
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def run_qpdf(*args):
    result = subprocess.run(
        ["qpdf", *args], capture_output=True, text=True, timeout=TIMEOUT
    )
    if result.returncode not in (0, 3):
        raise RuntimeError(f"qpdf failed: {result.stderr.strip()}")
    return result.stdout


def read_objects(pdf_path, *refs):
    selectors = [
        "--json-object=" + (ref if ref == "trailer" else ref.split()[0]) for ref in refs
    ]
    dump = json.loads(
        run_qpdf("--json=2", "--json-key=qpdf", *selectors, str(pdf_path))
    )
    return dump["qpdf"]


def write_metadata(pdf_path, spec, source_pages):
    """Set the public Info dictionary in place and remove the XMP metadata stream."""
    header, objects = read_objects(pdf_path, "trailer")
    trailer = objects["trailer"]["value"]
    root = trailer["/Root"]
    info_ref = trailer.get("/Info")
    found = read_objects(pdf_path, *filter(None, (root, info_ref)))[1]

    catalog = dict(found[f"obj:{root}"]["value"])
    catalog.pop("/Metadata", None)
    update = {f"obj:{root}": {"value": catalog}}

    info = found[f"obj:{info_ref}"]["value"] if info_ref else {}
    if not info_ref:
        info_ref = f"{header['maxobjectid'] + 1} 0 R"
        update["trailer"] = {"value": {**trailer, "/Info": info_ref}}

    institution = institution_name(os.environ.get(INSTITUTION_ENV, ""))
    moment = datetime.now().astimezone()
    update[f"obj:{info_ref}"] = {
        "value": public_info(info, spec, source_pages, institution, moment)
    }

    with tempfile.TemporaryDirectory() as tmp:
        patch = Path(tmp) / "metadata.json"
        patch.write_text(json.dumps({"qpdf": [header, update]}))
        run_qpdf(str(pdf_path), f"--update-from-json={patch}", "--replace-input")


def emit_public_pdf(pdf_path, ranges, source_pages):
    """Write one PDF that holds all public sections in document order.

    With qpdf, the output also gets the public Info dictionary from write_metadata.
    """
    spans = [span for key_spans in ranges.values() for span in key_spans]
    spec = ",".join(f"{a}-{b}" for a, b in spans)
    out = pdf_path.with_name(pdf_path.stem + "_NONFULLTEXT.pdf")

    if shutil.which("qpdf"):
        run_qpdf(str(pdf_path), "--pages", str(pdf_path), spec, "--", str(out))
        if not out.exists():
            raise RuntimeError("qpdf failed: no output file")
        write_metadata(out, spec, source_pages)
        return out, spec

    with tempfile.TemporaryDirectory() as tmp:
        for first, last in spans:
            subprocess.run(
                [
                    "pdfseparate",
                    "-f",
                    str(first),
                    "-l",
                    str(last),
                    str(pdf_path),
                    f"{tmp}/page-%d.pdf",
                ],
                check=True,
                timeout=TIMEOUT,
            )
        parts = sorted(
            Path(tmp).glob("page-*.pdf"), key=lambda p: int(p.stem.split("-")[1])
        )
        subprocess.run(
            ["pdfunite", *map(str, parts), str(out)], check=True, timeout=TIMEOUT
        )
    return out, spec


def report(pdf_path, emit=False):
    pages = read_pages(pdf_path)
    print(f"\n{pdf_path.name} — {len(pages)} pages")

    blank = scanned_pages(pages)
    if blank:
        print("  ! " + SCANNED_WARNING.format(n=blank))
    if sum(len(p.strip()) for p in pages) == 0:
        return False

    headings = find_headings(pages)
    ranges, guessed = propose_ranges(pages, headings)

    missed = []
    width = max(len(label) for label in LABELS.values())
    for key, label in LABELS.items():
        spans = ranges[key]
        if spans:
            if len(spans) == 1:
                a, b = spans[0]
                formatted = f"{a:>4} – {b:<4}"
            else:
                formatted = ", ".join(f"{a}–{b}" for a, b in spans)
            note = "  (estimated, no section heading)" if key in guessed else ""
            print(f"  {label:<{width}} {formatted}{note}")
        else:
            print(f"  {label:<{width}} not found")
            missed.append(label)

    if emit and any(ranges.values()):
        out, spec = emit_public_pdf(pdf_path, ranges, len(pages))
        print(f"  → {out.name}  ({spec})")

    return not missed


def selftest():
    pages = [""] * 60
    pages[0] = "TOPIK PENELITIAN YANG BERBEDA TIAP MAHASISWA\nSKRIPSI"
    pages[1] = "TOPIK PENELITIAN YANG BERBEDA TIAP MAHASISWA\nHALAMAN SAMPUL"
    pages[2] = "MOTTO\nPergilah ke pangkuan Tuhan ..."
    pages[3] = "HALAMAN PENGESAHAN\niv"
    pages[4] = "ABSTRAK\nPenelitian ini membahas ..."
    pages[5] = "ABSTRACT\nThis study examines ..."
    pages[6] = (
        "DAFTAR ISI\n"
        "ABSTRAK ............................. vii\n"
        "BAB I PENDAHULUAN ................... 1\n"
        "DAFTAR PUSTAKA ..................... 120\n"
    )
    pages[7] = (
        "BAB I PENDAHULUAN\t1\n"
        "BAB II TINJAUAN PUSTAKA\t10\n"
        "BAB III METODE PENELITIAN\t30\n"
    )
    pages[8] = "BAB I PENDAHULUAN……………………………………………… 1"
    pages[9] = "BAB I\nPENDAHULUAN\n1.1 Latar Belakang"
    pages[11] = "BAB V akan menguraikan simpulan dari penelitian ini."
    pages[19] = "BAB II\nTINJAUAN PUSTAKA"
    pages[24] = "menyusun ringkasan materi pembelajaran untuk siswa"
    pages[39] = "BAB V\nPENUTUP"
    pages[49] = "DAFTAR RUJUKAN"
    pages[54] = "LAMPIRAN"

    headings = find_headings(pages)
    assert (7, "chapter", 1) not in headings, "TOC entry leaked into detection"
    assert (7, "list", 0) in headings, "TOC page not marked as list"
    assert (8, "chapter", 1) not in headings, "dot-less contents page leaked"
    assert (8, "list", 0) in headings, "dot-less contents page not marked as list"
    assert (9, "chapter", 1) not in headings, "ellipsis-led contents entry leaked"
    assert (9, "list", 0) in headings, "ellipsis-led contents page not marked as list"
    assert (10, "chapter", 1) in headings
    assert (50, "bibliography", 0) in headings, "DAFTAR RUJUKAN not recognised"

    ranges, guessed = propose_ranges(pages, headings)
    assert ranges["front_matter"] == [(1, 6)], ranges["front_matter"]
    assert ranges["first_chapter"] == [(10, 19)], ranges["first_chapter"]
    assert ranges["last_chapter"] == [(40, 49)], ranges["last_chapter"]
    assert ranges["bibliography"] == [(50, 54)], ranges["bibliography"]
    assert not guessed, guessed

    headless = list(pages)
    headless[49] = (
        "Beghetto, R. A. (2007). Toward a broader conception.\n"
        "Lin, C.-F. (2020). An adaptive scaffolding system.\n"
        "Osman, N. (2021). Students' digital readiness.\n"
        "https://doi.org/10.1234/abcd\n"
    )
    ranges2, guessed2 = propose_ranges(headless, find_headings(headless))
    assert ranges2["bibliography"] == [(50, 54)], ranges2["bibliography"]
    assert guessed2 == {"bibliography"}, guessed2

    early = list(pages)
    early[18] = "LAMPIRAN\nLampiran 1 Dokumentasi"
    ranges3, _ = propose_ranges(early, find_headings(early))
    assert ranges3["bibliography"] == [(50, 54)], ranges3["bibliography"]

    variants = [""] * 20
    variants[4] = "RINGKASAN PENELITIAN\nPenelitian ini membahas ..."
    variants[5] = "SUMMARY\nThis study examines ..."
    variants[6] = "KATA PENGANTAR\nPuji syukur ..."
    variants[8] = "ringkasan hasil belajar siswa selama satu semester"
    variants[9] = "BAB I\nPENDAHULUAN"
    ranges5, _ = propose_ranges(variants, find_headings(variants))
    assert ranges5["front_matter"] == [(1, 9)], ranges5["front_matter"]
    assert ranges5["first_chapter"] == [], ranges5["first_chapter"]

    lonely = [""] * 40
    lonely[6] = "ABSTRAK\nPenelitian ini membahas ..."
    lonely[7] = "ABSTRACT\nThis study examines ..."
    ranges4, _ = propose_ranges(lonely, find_headings(lonely))
    assert ranges4["front_matter"] == [], ranges4["front_matter"]
    assert ranges4["first_chapter"] == [], ranges4["first_chapter"]
    assert ranges4["last_chapter"] == [], ranges4["last_chapter"]

    arabic = [""] * 40
    arabic[5] = "‫ملخص البحث‬\nهتدف هذا البحث إىل وصف تطبيق"
    arabic[6] = "ABSTRAK\nPenelitian ini membahas ..."
    arabic[8] = "‫إستهالل‬\nبِس ِم هللا"
    arabic[11] = (
        "‫الفصل األول اساسيات البحث 1 ......................‬\n"
        "‫قائمة املراجع 66 ................................‬\n"
    )
    arabic[15] = "‫الفصل األول‬\n‫اساسيات البحث‬"
    arabic[26] = "‫الفصل الثاين‬\n‫الدراسة النظرية‬"
    arabic[30] = "‫الفصل السادس‬\n‫أهم النتائج‬"
    arabic[34] = "‫قائمة املراجع‬"
    arabic[37] = "‫مالحق‬"

    headings6 = find_headings(arabic)
    assert (12, "chapter", 1) not in headings6, "Arabic TOC entry leaked into detection"
    assert (16, "chapter", 1) in headings6, "word-numbered chapter not found"
    assert (
        31,
        "chapter",
        3,
    ) in headings6, "chapters not numbered by order of appearance"
    ranges6, guessed6 = propose_ranges(arabic, headings6)
    assert ranges6["front_matter"] == [(1, 11), (13, 15)], ranges6["front_matter"]
    assert ranges6["first_chapter"] == [(16, 26)], ranges6["first_chapter"]
    assert ranges6["last_chapter"] == [(31, 34)], ranges6["last_chapter"]
    assert ranges6["bibliography"] == [(35, 37)], ranges6["bibliography"]
    assert not guessed6, guessed6

    arabic7 = [""] * 40
    arabic7[5] = "‫مستخلص البحث‬\nهدف هذا البحث"
    arabic7[6] = "ABSTRACT\nThis study examines ..."
    arabic7[7] = "ABSTRAK\nPenelitian ini membahas ..."
    arabic7[8] = "‫االستهالل‬\nبِس ِم هللا"
    arabic7[11] = (
        "‫فهرس البحث‬\n"
        "‫مستخلص البحث .....................................‬\n"
        "‫الفصل األول :أساسيات البحث‬\n"
        "‫الفصل الثاين :اإلطار النظري‬\n"
    )
    arabic7[16] = "‫الفصل األول‬\n‫أساسيات البحث‬"
    arabic7[27] = "‫الفصل الثاين‬\n‫اإلطار النظري‬"
    arabic7[33] = "‫الفصل السادس‬\n‫أهم النتائج‬"
    arabic7[36] = "‫قائمة املراجع‬"
    arabic7[39] = "‫املالحق‬"

    headings7 = find_headings(arabic7)
    assert (12, "chapter", 1) not in headings7, "leaderless contents entry leaked"
    assert (17, "chapter", 1) in headings7, "first chapter lost to the contents page"
    ranges7, _ = propose_ranges(arabic7, headings7)
    assert ranges7["front_matter"] == [(1, 11), (13, 16)], ranges7["front_matter"]
    assert ranges7["first_chapter"] == [(17, 27)], ranges7["first_chapter"]
    assert ranges7["last_chapter"] == [(34, 36)], ranges7["last_chapter"]
    assert ranges7["bibliography"] == [(37, 39)], ranges7["bibliography"]

    arabic8 = [""] * 40
    arabic8[9] = "‫مستخلص البحث‬\nهدف هذا البحث"
    arabic8[10] = "Abstrack\nThis study examines ..."
    arabic8[11] = "Abstrak\nPenelitian ini membahas ..."
    arabic8[12] = "‫حمتوايت البحث‬\n‫تقرير املشرف ................................‬"
    arabic8[15] = "‫قائمة اجلداول‬\n‫اجلدول األول ................................‬"
    arabic8[17] = "‫الفصل األول‬\n‫أساسيات البحث‬"
    arabic8[28] = "‫الفصل الثاين‬\n‫اإلطار النظري‬"
    arabic8[33] = "‫الفصل السادس‬\n‫أهم النتائج‬"
    arabic8[36] = "‫قائمة املراجع‬"
    arabic8[38] = "‫املالحق‬"

    ranges8, _ = propose_ranges(arabic8, find_headings(arabic8))
    assert ranges8["front_matter"] == [
        (1, 12),
        (14, 15),
        (17, 17),
    ], ranges8["front_matter"]
    assert ranges8["first_chapter"] == [(18, 28)], ranges8["first_chapter"]
    assert ranges8["last_chapter"] == [(34, 36)], ranges8["last_chapter"]
    assert ranges8["bibliography"] == [(37, 38)], ranges8["bibliography"]

    assert roman_to_int("IV") == 4 and roman_to_int("6") == 6

    four_dots = list(pages)
    four_dots[39] = "BAB V\nPENUTUP\nPenelitian ini membahas a, b, dst...."
    r_dots, _ = propose_ranges(four_dots, find_headings(four_dots))
    assert r_dots["last_chapter"] == [(40, 49)], r_dots["last_chapter"]

    stray_ref = list(pages)
    stray_ref[32] = "Tabel 4.1\nReferensi\nHasil olah data"
    r_ref, _ = propose_ranges(stray_ref, find_headings(stray_ref))
    assert r_ref["last_chapter"] == [(40, 49)], r_ref["last_chapter"]
    assert r_ref["bibliography"] == [(50, 54)], r_ref["bibliography"]

    body_appendix = list(pages)
    body_appendix[42] = "Lampiran 3 yang memuat angket."
    r_app, _ = propose_ranges(body_appendix, find_headings(body_appendix))
    assert r_app["last_chapter"] == [(40, 49)], r_app["last_chapter"]
    assert r_app["bibliography"] == [(50, 54)], r_app["bibliography"]

    arabic_prose = list(arabic)
    arabic_prose[28] = "يلحق بهذا الفصل بيان"
    h_ar_prose = find_headings(arabic_prose)
    assert (29, "appendix", 0) not in h_ar_prose, h_ar_prose

    only_one = list(pages)
    only_one[11] = ""
    only_one[19] = "B A B  I I"
    only_one[39] = "B A B  V"
    r_one, _ = propose_ranges(only_one, find_headings(only_one))
    assert r_one["front_matter"] == [(1, 6)], r_one["front_matter"]
    assert r_one["first_chapter"] == [], r_one["first_chapter"]
    assert r_one["last_chapter"] == [], r_one["last_chapter"]
    assert r_one["bibliography"] == [(50, 54)], r_one["bibliography"]

    only_late = [""] * 20
    only_late[10] = "BAB IV\nHASIL DAN PEMBAHASAN"
    r_late, _ = propose_ranges(only_late, find_headings(only_late))
    assert r_late["front_matter"] == [], r_late["front_matter"]
    assert r_late["first_chapter"] == [], r_late["first_chapter"]
    assert r_late["last_chapter"] == [], r_late["last_chapter"]

    toc_mismatch = list(pages)
    toc_mismatch[6] = (
        "DAFTAR ISI\n"
        "BAB I PENDAHULUAN ................... 1\n"
        "BAB V PENUTUP ....................... 40\n"
    )
    toc_mismatch[29] = (
        "BAB IV\nHASIL DAN PEMBAHASAN\n"
        "Smith (2020) menyatakan A.\n"
        "Doe (2021) menyatakan B.\n"
        "Lee (2022) menyatakan C.\n"
    )
    toc_mismatch[39] = "B A B  V\nPENUTUP"
    r_mis, g_mis = propose_ranges(toc_mismatch, find_headings(toc_mismatch))
    assert r_mis["last_chapter"] == [], r_mis["last_chapter"]
    assert r_mis["bibliography"] == [(50, 54)], r_mis["bibliography"]
    assert "bibliography" not in g_mis, g_mis

    toc_mismatch_no_bib = list(toc_mismatch)
    toc_mismatch_no_bib[49] = "LAMPIRAN"
    r_mis2, g_mis2 = propose_ranges(
        toc_mismatch_no_bib, find_headings(toc_mismatch_no_bib)
    )
    assert r_mis2["last_chapter"] == [], r_mis2["last_chapter"]
    assert r_mis2["bibliography"] == [], r_mis2["bibliography"]
    assert "bibliography" not in g_mis2, g_mis2

    toc_match = list(pages)
    toc_match[6] = (
        "DAFTAR ISI\n"
        "BAB I PENDAHULUAN ................... 1\n"
        "BAB V PENUTUP ....................... 40\n"
    )
    r_match, _ = propose_ranges(toc_match, find_headings(toc_match))
    assert r_match["last_chapter"] == [(40, 49)], r_match["last_chapter"]

    arabic_toc_mis = list(arabic)
    arabic_toc_mis[11] = (
        "‫الفصل األول 1 ......................‬\n"
        "‫الفصل الثاين 10 ......................‬\n"
        "‫الفصل الثالث 20 ......................‬\n"
        "‫الفصل السادس 30 ......................‬\n"
    )
    r_ar_mis, _ = propose_ranges(arabic_toc_mis, find_headings(arabic_toc_mis))
    assert r_ar_mis["last_chapter"] == [], r_ar_mis["last_chapter"]

    chapter_l = [""] * 16
    chapter_l[1] = "ABSTRAK\nRingkasan"
    chapter_l[2] = "BAB l\nPENDAHULUAN"
    chapter_l[12] = "BAB VII\nPENUTUP"
    chapter_l[14] = "DAFTAR PUSTAKA"
    r_chap_l, _ = propose_ranges(chapter_l, find_headings(chapter_l))
    assert r_chap_l["front_matter"] == [(1, 2)], r_chap_l["front_matter"]
    assert r_chap_l["first_chapter"] == [(3, 12)], r_chap_l["first_chapter"]
    assert r_chap_l["last_chapter"] == [(13, 14)], r_chap_l["last_chapter"]

    outline = [""] * 25
    outline[1] = "Summary Executive\nRingkasan"
    outline[3] = "BAB I\nPENDAHULUAN"
    outline[13] = (
        "G. Sistematika Penulisan\n"
        "Uraian bab:\n"
        "BAB I Pendahuluan\n"
        "BAB II Tinjauan Pustaka\n"
    )
    outline[14] = (
        "21\n"
        "Uraian lanjutan dari bab sebelumnya.\n"
        "Penjelasan metode penelitian.\n"
        "BAB III Metode\n"
        "BAB IV Penutup\n"
    )
    outline[16] = "BAB IV\nKESIMPULAN DAN SARAN"
    outline[20] = "DAFTAR PUSTAKA"
    r_outline, _ = propose_ranges(outline, find_headings(outline))
    assert r_outline["front_matter"] == [(1, 3)], r_outline["front_matter"]
    assert r_outline["first_chapter"] == [(4, 16)], r_outline["first_chapter"]
    assert r_outline["last_chapter"] == [(17, 20)], r_outline["last_chapter"]

    bening = [""] * 30
    bening[0] = "SKRIPSI\nBENING AYUNDI ARIK SUGENG"
    bening[1] = "SKRIPSI\nHALAMAN SAMPUL DALAM"
    bening[2] = "ii"
    bening[3] = (
        "LEMBAR PENGESAHAN\n"
        "Malang, ................. 2026\n"
        "(............................)\n"
        "NIP. ......................"
    )
    bening[4] = "BIODATA MAHASISWA\nNama : Bening"
    bening[5] = "MOTTO\nKalo hari ini aku gagal"
    bening[6] = "PERSEMBAHAN\nUntuk kedua orang tua"
    bening[7] = "KATA PENGANTAR\nDaftar tabel berikut ini menyajikan..."
    bening[8] = "RINGKASAN\nPenelitian ini membahas ..."
    bening[9] = "SUMMARY\nThis study examines ..."
    bening[10] = "DAFTAR RIWAYAT HIDUP\nNama : Bening"
    bening[11] = (
        "                                                        DAFTAR ISI\n\n\n"
        "LEMBAR PERSETUJUAN ............................................................................................ i\n"
        "SKRIPSI .............................................................................Error! Bookmark not defined.\n"
        "KATA PENGANTAR ................................................................................................... xiv\n"
    )
    bening[12] = (
        "   2.3 Sedimentasi .......................................................................................................... 17\n"
        "BAB III METODOLOGI PENELITIAN ................................................................... 40\n"
        "BAB IV HASIL DAN PEMBAHASAN....................................................................... 47\n"
        "BAB V SARAN DAN KESIMPULAN ....................................................................... 72\n"
    )
    bening[13] = (
        "                                            DAFTAR GAMBAR\n"
        "Gambar 1. 1 Skema saluran irigasi penelitian .................................................................. 3\n"
    )
    bening[14] = (
        "                                                 DAFTAR TABEL\n"
        "Tabel 2. 1 penelitian terdahulu dan penelitian sekarang sebagai berikut :........................ 6\n"
    )
    bening[15] = "DAFTAR LAMPIRAN\nLampiran 1 Dokumentasi\nLampiran 2 Peta"
    bening[16] = "BAB I\nPENDAHULUAN\n1.1 Latar Belakang"
    bening[19] = "BAB II\nKAJIAN PUSTAKA"
    bening[24] = "BAB V\nSARAN DAN KESIMPULAN"
    bening[26] = "DAFTAR PUSTAKA"
    bening[28] = "LAMPIRAN"
    r_bening, _ = propose_ranges(bening, find_headings(bening))
    assert r_bening["front_matter"] == [(1, 11)], r_bening["front_matter"]
    assert r_bening["first_chapter"] == [(17, 19)], r_bening["first_chapter"]
    assert r_bening["last_chapter"] == [(25, 26)], r_bening["last_chapter"]
    assert r_bening["bibliography"] == [(27, 28)], r_bening["bibliography"]

    split_front = [""] * 20
    split_front[0] = "COVER PAGE"
    split_front[1] = "PREFACE"
    split_front[2] = "TABLE OF CONTENTS\nChapter I .......... 1"
    split_front[3] = "LIST OF TABLES\nTable 1 .......... 2"
    split_front[4] = "LIST OF FIGURES\nFigure 1 .......... 3"
    split_front[5] = "LIST OF APPENDICES\nAppendix 1 .......... 15"
    split_front[6] = "ABSTRACT\nThis study examines ..."
    split_front[7] = "ABSTRAK\nPenelitian ini membahas ..."
    split_front[8] = "BAB I\nPENDAHULUAN"
    split_front[12] = "BAB V\nPENUTUP"
    split_front[15] = "REFERENCES"
    r_split, _ = propose_ranges(split_front, find_headings(split_front))
    assert r_split["front_matter"] == [(1, 2), (7, 8)], r_split["front_matter"]
    assert r_split["first_chapter"] == [(9, 12)], r_split["first_chapter"]
    assert r_split["last_chapter"] == [(13, 15)], r_split["last_chapter"]
    assert r_split["bibliography"] == [(16, 20)], r_split["bibliography"]

    moment = datetime(2026, 12, 6, 10, 30, 5, tzinfo=timezone(timedelta(hours=7)))
    assert pdf_date(moment) == "D:20261206103005+07'00'", pdf_date(moment)

    source_info = {"/Title": "u:Judul Skripsi", "/Producer": "u:Microsoft Word"}
    info = public_info(source_info, "1-1,5-6", 60, "", moment)
    assert info["/Title"] == "u:Judul Skripsi", info
    assert info["/Producer"] == f"u:{PRODUCER}", info
    assert REPOSITORY_URL in info["/Producer"], info
    assert info["/Subject"] == (
        "u:Public non-fulltext version: "
        "Front Matter, First Chapter, Last Chapter, Bibliography"
    ), info
    assert info["/NonFulltextPages"] == "u:1-1,5-6", info
    assert info["/NonFulltextSourcePages"] == "u:60", info
    assert info["/ModDate"] == "u:D:20261206103005+07'00'", info
    assert "/Institution" not in info, info
    assert source_info["/Producer"] == "u:Microsoft Word", "source dict mutated"

    assert institution_name(' "Universitas Contoh" ') == "Universitas Contoh"
    assert institution_name("'Universitas Contoh'") == "Universitas Contoh"
    assert institution_name("Universitas Contoh") == "Universitas Contoh"
    assert institution_name('"Universitas') == '"Universitas'
    assert institution_name("") == ""

    named = public_info({}, "1-1", 60, "Universitas Contoh", moment)
    assert named["/Institution"] == "u:Universitas Contoh", named
    assert named["/Subject"].startswith(
        "u:Public non-fulltext version from Universitas Contoh: "
    ), named

    print("selftest ok")


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0

    emit = "--emit" in argv
    paths = [Path(a) for a in argv if not a.startswith("--")]
    if not paths:
        print(__doc__)
        return 2

    if not shutil.which("pdftotext"):
        print("pdftotext not found. Install poppler-utils.")
        return 1
    if emit and not (shutil.which("qpdf") or shutil.which("pdfunite")):
        print("--emit requires qpdf, or pdfunite from poppler-utils.")
        return 1
    clean = sum(report(p, emit) for p in paths)
    print(f"\n{clean}/{len(paths)} files fully detected")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
