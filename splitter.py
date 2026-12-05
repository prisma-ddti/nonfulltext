#!/usr/bin/env python3
"""Detect thesis sections and build the public non-fulltext PDF.

Runs `pdftotext -layout` on each PDF, applies heading heuristics to locate
the five public sections (cover, abstract, first chapter, last chapter, and
bibliography), and prints the detected page ranges. Pass --emit to write
`<stem>_NONFULLTEXT.pdf`.

    python3 splitter.py examples/*.pdf
    python3 splitter.py --emit examples/thesis.pdf
    python3 splitter.py --selftest

Requires poppler-utils (pdftotext) and, for --emit, qpdf (or pdfunite).
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}

# poppler and qpdf parse untrusted files. A malformed PDF must fail, not hang.
TIMEOUT = 120

# Shared with server.py so the two front ends cannot drift apart.
LABELS = {
    "cover": "Cover",
    "abstract": "Abstract",
    "first_chapter": "First Chapter",
    "last_chapter": "Last Chapter",
    "bibliography": "Bibliography",
}

# A handful of blank separator pages is normal. A scanned section is a large
# share of the document, so the signal is the proportion, not the count.
SCANNED_SHARE = 0.05
SCANNED_WARNING = (
    "{n} pages have no text layer and may be scanned. "
    "Sections on those pages will not be detected."
)

CHAPTER = re.compile(r"^\s*(?i:BAB)\s+([IVX]+|[ivx]+|l|\d+)\b")

# Arabic-language theses number their chapters with a word, not a numeral, and
# that word is the part pdftotext mangles (see BIDI below). Matching the marker
# alone and numbering the hits by the order they appear sidesteps reading it.
# A following word is required so a bare mention cannot match, but only its
# first letter is tested: every ordinal carries the definite article, and in
# "الفصل الأول" the article's own lam-alif is one of the pairs that gets
# transposed, leaving "األ" where "ال" was written.
ARABIC_CHAPTER = re.compile(r"^\s*الفصل\s+[اأإآ]")

# The Arabic branch matches the stem, because the definite article is one of the
# things the broken ligature mapping reorders: ملاحق arrives as مالحق on its own
# and as املالحق once الـ is prefixed. Singular ملحق heads each numbered appendix.
APPENDIX = re.compile(r"^\s*(LAMPIRAN|(?:ال|ا)?م[لا]+حق)\b", re.IGNORECASE)

# pdftotext writes right-to-left runs wrapped in bidi control characters. They
# are invisible, but they sit before the first letter, so every anchored pattern
# fails until they are removed.
BIDI = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")

# These two are matched against the whole line, not its start. "ringkasan materi
# pembelajaran" is body text; a line reading only "RINGKASAN" is a heading.
#
# The qualifier list is deliberately closed rather than "one or two more words".
# An open suffix would let the body-text sentence back in, since it is also the
# keyword followed by two words.
ABSTRACT = re.compile(
    r"("
    r"EXECUTIVE\s+SUMMARY"
    r"|(ABSTRAK|ABSTRACT|RINGKASAN|INTISARI|SUMMARY)"
    r"(\s+(PENELITIAN|SKRIPSI|TESIS|DISERTASI|EKSEKUTIF|EXECUTIVE))?"
    r"|(ملخص|مستخلص)(\s+البحث)?"
    r")\s*[:.]?",
    re.IGNORECASE,
)

# Faculties spell the bibliography differently. DAFTAR RUJUKAN is as common as
# DAFTAR PUSTAKA and was missed until a real thesis used it.
#
# The Arabic branch matches the stem راجع rather than the whole word, because
# the definite article is exactly what the broken ligature mapping reorders:
# "المراجع" comes out of pdftotext as "املراجع". The stem survives either way,
# and it covers "قائمة المصادر والمراجع" as well.
BIBLIOGRAPHY = re.compile(
    r"(DAFTAR\s+(PUSTAKA|RUJUKAN|REFERENSI|ACUAN)"
    r"|REFERENSI|REFERENCES|KEPUSTAKAAN|BIBLIOGRAFI"
    r"|قائمة\s+.*راجع\S*)\s*[:.]?",
    re.IGNORECASE,
)

# A reference list is recognisable without its heading: years in brackets, DOIs,
# URLs. Used only as a fallback when no heading is found.
CITATION = re.compile(r"\(\d{4}[a-z]?\)|https?://|doi\.org", re.IGNORECASE)

# Front matter that is never public, used only to bound the sections that are.
FRONTMATTER = re.compile(
    r"^\s*(" r"MOTT?O" r"|PERNYATAAN" r"|KATA\s+PENGANTAR"
    # SAMPUL and JUDUL are deliberately absent: "HALAMAN SAMPUL" labels the
    # inner title page, which belongs to the cover rather than bounding it.
    r"|(HALAMAN|LEMBAR)\s+(PERSETUJUAN|PENGESAHAN|PERSEMBAHAN)"
    r"|DAFTAR\s+(ISI|TABEL|GAMBAR|LAMPIRAN|SINGKATAN|RIWAYAT\s+HIDUP)"
    # Arabic front matter, needed only to close the abstract. Both spellings of
    # istihlal are listed because pdftotext transposes the trailing lam-alif in
    # some fonts and not others; guessing which one a thesis will use is what
    # this list avoids.
    r"|إستهلال|إستهالل|استهلال|استهالل|االستهلال|االستهالل"
    r"|إهداء|اهداء|اإلهداء|االهداء"
    r")\b",
    re.IGNORECASE,
)

# The same heading text appears in the table of contents and on the real page,
# so TOC entries have to be dropped. Matching dot leaders alone is what works:
# an earlier version also required a trailing arabic number and missed every
# front-matter entry, which is numbered in roman.
#
# Word turns a run of full stops into U+2026 as you type, so a contents list can
# be led by ellipses, by full stops, or by both on alternating lines of the same
# list. Two ellipses is already a leader; one is ordinary punctuation.
TOC_LINE = re.compile(r"\.{6,}|…{2,}")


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
    """Page text, one entry per page, 0-indexed."""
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
    """(page_number, kind, numeral) for every heading that is not a TOC entry."""
    found = []
    for index, text in enumerate(pages, start=1):
        page_chapters, others = [], []
        lines = [BIDI.sub("", line) for line in text.splitlines()]

        # A page carrying dot leaders anywhere is part of the table of contents,
        # so no chapter announced on it is real. Dropping TOC entries line by
        # line is not enough: a contents page long enough to run over two or
        # three sheets can put a chapter on a line whose leaders were lost in
        # extraction, and the three-chapter guard below never sees three.
        contents = any(TOC_LINE.search(line) for line in lines)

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
            if ABSTRACT.fullmatch(stripped):
                others.append((index, "abstract", 0))
            elif BIBLIOGRAPHY.fullmatch(stripped):
                others.append((index, "bibliography", 0))
            elif APPENDIX.match(line):
                others.append((index, "appendix", 0))
            elif FRONTMATTER.match(line):
                others.append((index, "frontmatter", 0))

        # A contents sheet is front matter in its own right, so it bounds the
        # abstract. Marking it here means the front-matter list never has to
        # carry a template's wording for Daftar Isi, Daftar Tabel and Daftar
        # Gambar — which in an Arabic thesis are three more phrases whose
        # ligatures come out transposed.
        if contents:
            others.append((index, "frontmatter", 0))

        # A page announcing three or more chapters is a contents page too. This
        # catches templates that right-align page numbers with tabs instead of
        # dot leaders, where TOC_LINE finds nothing at all. Only CHAPTER needs the
        # guard: ABSTRACT and BIBLIOGRAPHY are matched against the whole line, so a
        # contents entry carrying a page number never matches them.
        if contents or len(page_chapters) >= 3:
            for _, num in page_chapters:
                found.append((index, "toc_chapter", num))
        else:
            for cur_pos, num in page_chapters:
                if cur_pos < 3:
                    found.append((index, "chapter", num))
        found.extend(others)

    # Word-numbered chapters were parked at 0 above. Pages are walked in order,
    # so the order they were appended in is the order they appear in the thesis.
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
    """Pages with no usable text layer, or 0 when too few to mean anything."""
    blank = sum(1 for page in pages if len(page.strip()) < 50)
    return blank if blank > len(pages) * SCANNED_SHARE else 0


def guess_bibliography_start(pages, first, last):
    """First page in the window that reads like a reference list."""
    for page in range(first, last + 1):
        hits = sum(1 for line in pages[page - 1].splitlines() if CITATION.search(line))
        if hits >= 3:
            return page
    return None


def propose_ranges(pages, headings):
    """Page ranges for the five public sections, plus the keys that were guessed.

    None where detection failed, so the staff member fills that one row in by hand.
    """
    total = len(pages)
    # A chapter cannot start before its predecessor. Walking the numbers in
    # order and taking the first occurrence past the previous chapter's page
    # discards cross-references in body text ("...diuraikan pada BAB V") without
    # needing a threshold, and tolerates a missing chapter whose heading page
    # was scanned.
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

    # The public body chapter is the last one. Every faculty writes its own
    # template, so it is headed PENUTUP, KESIMPULAN DAN SARAN, RINGKASAN or
    # something else again, and in an Arabic-language thesis it is headed in
    # Arabic. Taking it by position means the title is never read, and no list
    # of accepted titles has to be kept complete.
    last_chapter_page = chapters[ordered[-1]] if ordered else None

    max_toc_chapter = max((n for _, k, n in headings if k == "toc_chapter"), default=0)
    if len(ordered) < 2:
        first_chapter = None
        last_chapter = None
    else:
        first_chapter = first_chapter_page
        last_chapter = None if max_toc_chapter > ordered[-1] else last_chapter_page

    # The abstract is front matter, so a match after the first chapter is body
    # text or an appendix reprint, never the abstract itself.
    abstract_pages = sorted(
        p
        for p, k, _ in headings
        if k == "abstract" and (first_chapter_page is None or p < first_chapter_page)
    )
    # The appendix follows the body. A "DAFTAR LAMPIRAN" listing in the front
    # matter is not it, and taking that one as the boundary leaves the real
    # appendix sitting inside the bibliography range.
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

    # Fallback: no heading found, so look for the reference list by shape in the
    # gap between the last chapter and the appendices.
    if bibliography_page is None and last_chapter:
        window_end = (appendix_page - 1) if appendix_page else total
        if window_end > last_chapter:
            bibliography_page = guess_bibliography_start(
                pages, last_chapter + 1, window_end
            )
            if bibliography_page:
                guessed.add("bibliography")

    # Every heading is a boundary, including the front matter that stays
    # private. Bounding on those keeps Lembar Pengesahan, Kata Pengantar and
    # Daftar Riwayat Hidup out of the public file without detecting them as
    # sections in their own right.
    bounds = sorted({p for p, _, _ in headings})

    # Cover is the first page, by decision. An inner title page repeats the
    # outer one and adds nothing to the public file.
    ranges["cover"] = (1, 1)

    if abstract_pages:
        # With nothing after it to bound against, stop at the last abstract
        # heading rather than running to the end of the document. A thesis whose
        # body is in another script matches no other keyword, and without this
        # the abstract swallows every remaining page.
        after = [p for p in bounds if p > abstract_pages[-1]]
        stop = min(after) if after else abstract_pages[-1] + 1
        ranges["abstract"] = (abstract_pages[0], stop - 1)
    else:
        ranges["abstract"] = None

    if first_chapter:
        stop = min([p for p in chapters.values() if p > first_chapter] + [total + 1])
        ranges["first_chapter"] = (first_chapter, stop - 1)
    else:
        ranges["first_chapter"] = None

    if last_chapter:
        if bibliography_page and bibliography_page > last_chapter:
            stop = bibliography_page
        elif appendix_page and appendix_page > last_chapter:
            stop = appendix_page
        else:
            stop = total + 1
        ranges["last_chapter"] = (last_chapter, stop - 1)
    else:
        ranges["last_chapter"] = None

    if bibliography_page:
        stop = next(
            (p for p, k, _ in headings if k == "appendix" and p > bibliography_page),
            total + 1,
        )
        ranges["bibliography"] = (bibliography_page, stop - 1)
    else:
        ranges["bibliography"] = None

    return ranges, guessed


def emit_public_pdf(pdf_path, ranges):
    """One PDF holding every public section, in document order."""
    spans = [span for span in ranges.values() if span]
    spec = ",".join(f"{a}-{b}" for a, b in spans)
    out = pdf_path.with_name(pdf_path.stem + "_NONFULLTEXT.pdf")

    if shutil.which("qpdf"):
        result = subprocess.run(
            ["qpdf", str(pdf_path), "--pages", str(pdf_path), spec, "--", str(out)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        if result.returncode not in (0, 3) or not out.exists():
            raise RuntimeError(f"qpdf failed: {result.stderr.strip()}")
        return out, spec

    # poppler fallback so the probe runs where qpdf is absent. Same pages, but
    # splitting and re-uniting drops resource sharing and inflates the file
    # several times over. Fine for checking content, wrong for production —
    # which stays on qpdf.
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
        span = ranges[key]
        if span:
            note = "  (estimated, no section heading)" if key in guessed else ""
            print(f"  {label:<{width}} {span[0]:>4} – {span[1]:<4}{note}")
        else:
            print(f"  {label:<{width}} not found")
            missed.append(label)

    if emit:
        out, spec = emit_public_pdf(pdf_path, ranges)
        print(f"  → {out.name}  ({spec})")

    return not missed


def selftest():
    pages = [""] * 60
    # Title text is arbitrary and is never matched. Only structural keywords are.
    pages[0] = "TOPIK PENELITIAN YANG BERBEDA TIAP MAHASISWA\nSKRIPSI"
    pages[1] = "TOPIK PENELITIAN YANG BERBEDA TIAP MAHASISWA\nHALAMAN SAMPUL"
    pages[2] = "MOTTO\nPergilah ke pangkuan Tuhan ..."
    pages[3] = "HALAMAN PENGESAHAN\niv"
    pages[4] = "ABSTRAK\nPenelitian ini membahas ..."
    pages[5] = "ABSTRACT\nThis study examines ..."
    pages[6] = (
        "DAFTAR ISI\n"
        "ABSTRAK ............................. vii\n"  # roman, the case that broke
        "BAB I PENDAHULUAN ................... 1\n"
        "DAFTAR PUSTAKA ..................... 120\n"
    )
    pages[7] = (  # contents page with tab alignment, no dot leaders
        "BAB I PENDAHULUAN\t1\n"
        "BAB II TINJAUAN PUSTAKA\t10\n"
        "BAB III METODE PENELITIAN\t30\n"
    )
    # A contents list running onto a second sheet, this one led by ellipses
    # only. Without them the entry counts as a chapter, and being the earlier
    # occurrence of BAB I it takes the chapter from the real page 10.
    pages[8] = "BAB I PENDAHULUAN……………………………………………… 1"
    pages[9] = "BAB I\nPENDAHULUAN\n1.1 Latar Belakang"
    pages[11] = "BAB V akan menguraikan simpulan dari penelitian ini."  # cross-ref
    pages[19] = "BAB II\nTINJAUAN PUSTAKA"
    pages[24] = "menyusun ringkasan materi pembelajaran untuk siswa"  # not a heading
    pages[39] = "BAB V\nPENUTUP"
    pages[49] = "DAFTAR RUJUKAN"  # the spelling that broke detection
    pages[54] = "LAMPIRAN"

    headings = find_headings(pages)
    assert (7, "chapter", 1) not in headings, "TOC entry leaked into detection"
    assert (7, "abstract", 0) not in headings, "roman-numbered TOC entry leaked"
    assert (25, "abstract", 0) not in headings, "body text matched the abstract"
    assert (8, "chapter", 1) not in headings, "dot-less contents page leaked"
    assert (9, "chapter", 1) not in headings, "ellipsis-led contents entry leaked"
    assert (10, "chapter", 1) in headings
    assert (50, "bibliography", 0) in headings, "DAFTAR RUJUKAN not recognised"

    ranges, guessed = propose_ranges(pages, headings)
    assert ranges["cover"] == (1, 1), ranges["cover"]
    assert ranges["abstract"] == (5, 6), ranges["abstract"]
    assert ranges["first_chapter"] == (10, 19), ranges["first_chapter"]
    assert ranges["last_chapter"] == (40, 49), ranges["last_chapter"]
    assert ranges["bibliography"] == (50, 54), ranges[
        "bibliography"
    ]  # stops before LAMPIRAN
    assert not guessed, guessed

    # Fallback: strip the heading and the reference list must still be found by
    # its shape.
    headless = list(pages)
    headless[49] = (
        "Beghetto, R. A. (2007). Toward a broader conception.\n"
        "Lin, C.-F. (2020). An adaptive scaffolding system.\n"
        "Osman, N. (2021). Students' digital readiness.\n"
        "https://doi.org/10.1234/abcd\n"
    )
    ranges2, guessed2 = propose_ranges(headless, find_headings(headless))
    assert ranges2["bibliography"] == (50, 54), ranges2["bibliography"]
    assert guessed2 == {"bibliography"}, guessed2

    # A "DAFTAR LAMPIRAN" listing in the front matter must not be taken for the
    # appendix, or the bibliography runs past it to the end of the document.
    early = list(pages)
    early[18] = "LAMPIRAN\nLampiran 1 Dokumentasi"
    ranges3, _ = propose_ranges(early, find_headings(early))
    assert ranges3["bibliography"] == (50, 54), ranges3["bibliography"]

    # Qualified headings count. A sentence opening with the same word does not.
    variants = [""] * 20
    variants[4] = "RINGKASAN PENELITIAN\nPenelitian ini membahas ..."
    variants[5] = "SUMMARY\nThis study examines ..."
    variants[6] = "KATA PENGANTAR\nPuji syukur ..."  # bounds the block
    variants[8] = "ringkasan hasil belajar siswa selama satu semester"
    variants[9] = "BAB I\nPENDAHULUAN"
    ranges5, _ = propose_ranges(variants, find_headings(variants))
    assert ranges5["abstract"] == (5, 6), ranges5["abstract"]

    # An abstract with nothing after it stops at its own heading, not at the end
    # of the document.
    lonely = [""] * 40
    lonely[6] = "ABSTRAK\nPenelitian ini membahas ..."
    lonely[7] = "ABSTRACT\nThis study examines ..."
    ranges4, _ = propose_ranges(lonely, find_headings(lonely))
    assert ranges4["abstract"] == (7, 8), ranges4["abstract"]

    # An Arabic-language thesis. Every heading here is spelled the way pdftotext
    # actually returned it from EXAMPLE_4, transposed ligatures and all, so the
    # test fails if the patterns are ever tightened back to correct Arabic:
    # "الأول" arrives as "األول", "المراجع" as "املراجع", "ملاحق" as "مالحق".
    # The bidi controls wrapping each run are copied verbatim for the same reason.
    arabic = [""] * 40
    arabic[5] = "‫ملخص البحث‬\nهتدف هذا البحث إىل وصف تطبيق"
    arabic[6] = "ABSTRAK\nPenelitian ini membahas ..."
    arabic[8] = "‫إستهالل‬\nبِس ِم هللا"
    arabic[11] = (  # contents page, dropped on its dot leaders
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
    assert ranges6["abstract"] == (6, 8), ranges6["abstract"]
    assert ranges6["first_chapter"] == (16, 26), ranges6["first_chapter"]
    assert ranges6["last_chapter"] == (31, 34), ranges6["last_chapter"]
    assert ranges6["bibliography"] == (35, 37), ranges6[
        "bibliography"
    ]  # stops before مالحق
    assert not guessed6, guessed6

    # A second Arabic thesis, EXAMPLE_7. Same language, different output, which
    # is why both fixtures are kept: مستخلص where the first wrote ملخص, the
    # definite article present where the first left it off, and a contents page
    # spread over several sheets. That last one is the trap — only two chapters
    # land on this sheet, under the three-chapter guard, and their dot leaders
    # were lost in extraction. The sheet has to be recognised by the leaders its
    # other lines still carry.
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
    assert ranges7["abstract"] == (6, 8), ranges7["abstract"]
    assert ranges7["first_chapter"] == (17, 27), ranges7["first_chapter"]
    assert ranges7["last_chapter"] == (34, 36), ranges7["last_chapter"]
    assert ranges7["bibliography"] == (37, 39), ranges7[
        "bibliography"
    ]  # stops before املالحق

    # EXAMPLE_8. Five contents sheets sit between the abstract and BAB I, headed
    # حمتوايت البحث and قائمة اجلداول — Daftar Isi and Daftar Tabel, transposed.
    # Nothing in the front-matter list matches them, so the abstract ran to the
    # first chapter. A sheet carrying dot leaders bounds it whatever it is
    # called. The English abstract here is headed "Abstrack", which matches no
    # pattern at all and does not need to: the range spans it either way.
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
    assert ranges8["abstract"] == (10, 12), ranges8["abstract"]
    assert ranges8["first_chapter"] == (18, 28), ranges8["first_chapter"]
    assert ranges8["last_chapter"] == (34, 36), ranges8["last_chapter"]
    assert ranges8["bibliography"] == (37, 38), ranges8["bibliography"]

    assert roman_to_int("IV") == 4 and roman_to_int("6") == 6

    four_dots = list(pages)
    four_dots[39] = "BAB V\nPENUTUP\nPenelitian ini membahas a, b, dst...."
    r_dots, _ = propose_ranges(four_dots, find_headings(four_dots))
    assert r_dots["last_chapter"] == (40, 49), r_dots["last_chapter"]

    stray_ref = list(pages)
    stray_ref[32] = "Tabel 4.1\nReferensi\nHasil olah data"
    r_ref, _ = propose_ranges(stray_ref, find_headings(stray_ref))
    assert r_ref["last_chapter"] == (40, 49), r_ref["last_chapter"]
    assert r_ref["bibliography"] == (50, 54), r_ref["bibliography"]

    body_appendix = list(pages)
    body_appendix[42] = "Lampiran 3 yang memuat angket."
    r_app, _ = propose_ranges(body_appendix, find_headings(body_appendix))
    assert r_app["last_chapter"] == (40, 49), r_app["last_chapter"]
    assert r_app["bibliography"] == (50, 54), r_app["bibliography"]

    arabic_prose = list(arabic)
    arabic_prose[28] = "يلحق بهذا الفصل بيان"
    h_ar_prose = find_headings(arabic_prose)
    assert (29, "appendix", 0) not in h_ar_prose, h_ar_prose

    only_one = list(pages)
    only_one[11] = ""
    only_one[19] = "B A B  I I"
    only_one[39] = "B A B  V"
    r_one, _ = propose_ranges(only_one, find_headings(only_one))
    assert r_one["first_chapter"] is None, r_one["first_chapter"]
    assert r_one["last_chapter"] is None, r_one["last_chapter"]
    assert r_one["abstract"] == (5, 6), r_one["abstract"]
    assert r_one["bibliography"] == (50, 54), r_one["bibliography"]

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
    assert r_mis["last_chapter"] is None, r_mis["last_chapter"]
    assert r_mis["bibliography"] == (50, 54), r_mis["bibliography"]
    assert "bibliography" not in g_mis, g_mis

    toc_mismatch_no_bib = list(toc_mismatch)
    toc_mismatch_no_bib[49] = "LAMPIRAN"
    r_mis2, g_mis2 = propose_ranges(
        toc_mismatch_no_bib, find_headings(toc_mismatch_no_bib)
    )
    assert r_mis2["last_chapter"] is None, r_mis2["last_chapter"]
    assert r_mis2["bibliography"] is None, r_mis2["bibliography"]
    assert "bibliography" not in g_mis2, g_mis2

    toc_match = list(pages)
    toc_match[6] = (
        "DAFTAR ISI\n"
        "BAB I PENDAHULUAN ................... 1\n"
        "BAB V PENUTUP ....................... 40\n"
    )
    r_match, _ = propose_ranges(toc_match, find_headings(toc_match))
    assert r_match["last_chapter"] == (40, 49), r_match["last_chapter"]

    arabic_toc_mis = list(arabic)
    arabic_toc_mis[11] = (
        "‫الفصل األول 1 ......................‬\n"
        "‫الفصل الثاين 10 ......................‬\n"
        "‫الفصل الثالث 20 ......................‬\n"
        "‫الفصل السادس 30 ......................‬\n"
    )
    r_ar_mis, _ = propose_ranges(arabic_toc_mis, find_headings(arabic_toc_mis))
    assert r_ar_mis["last_chapter"] is None, r_ar_mis["last_chapter"]

    chapter_l = [""] * 16
    chapter_l[1] = "ABSTRAK\nRingkasan"
    chapter_l[2] = "BAB l\nPENDAHULUAN"
    chapter_l[12] = "BAB VII\nPENUTUP"
    chapter_l[14] = "DAFTAR PUSTAKA"
    r_chap_l, _ = propose_ranges(chapter_l, find_headings(chapter_l))
    assert r_chap_l["first_chapter"] == (3, 12), r_chap_l["first_chapter"]
    assert r_chap_l["last_chapter"] == (13, 14), r_chap_l["last_chapter"]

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
    assert r_outline["abstract"] == (2, 3), r_outline["abstract"]
    assert r_outline["first_chapter"] == (4, 16), r_outline["first_chapter"]
    assert r_outline["last_chapter"] == (17, 20), r_outline["last_chapter"]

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
