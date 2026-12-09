"""Draft DSpace metadata from thesis front matter.

Front-matter layout parser over pdftotext bbox XML, title, author, and Indonesian
abstract extractors, the extract_metadata facade, and --selftest.
"""

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from statistics import median
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).parent))

from splitter import APPENDIX, ARABIC_CHAPTER, BIDI, CHAPTER, LIST_HEADING, TIMEOUT


@dataclass(frozen=True)
class WordBox:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


@dataclass(frozen=True)
class VisualLine:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    words: tuple[WordBox, ...]


@dataclass(frozen=True)
class PageLayout:
    number: int
    width: float
    height: float
    lines: tuple[VisualLine, ...]


@dataclass(frozen=True)
class MetadataResult:
    title: str
    author: str
    abstract_id: str
    warnings: tuple[str, ...]


XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
}
PAGE_NUMBER = re.compile(
    r"^([ivxlcdm]+|\d{1,4}|-\s*\d+\s*-|Halaman\s+\d+)$", re.IGNORECASE
)


def clean_text(text: str) -> str:
    text = BIDI.sub("", text).replace("\u200b", "").replace("\ufeff", "")
    text = text.replace("\u00a0", " ")
    return "".join(LIGATURES.get(c, c) for c in text)


def _box(words):
    return (
        min(w.x0 for w in words),
        min(w.y0 for w in words),
        max(w.x1 for w in words),
        max(w.y1 for w in words),
    )


def _joins(group, line) -> bool:
    a, b = _box(group), _box(line)
    ha, hb = a[3] - a[1], b[3] - b[1]
    if min(a[3], b[3]) - max(a[1], b[1]) < 0.45 * min(ha, hb):
        return False
    overlap = max(min(wa.x1, wb.x1) - max(wa.x0, wb.x0) for wa in group for wb in line)
    if overlap < 2.0:
        return True

    def small(words, h, other_h):
        return len(" ".join(w.text for w in words)) <= 4 and h < 0.8 * other_h

    return small(line, hb, ha) or small(group, ha, hb)


def _visual_lines(raw_lines) -> list[VisualLine]:
    groups: list[list[WordBox]] = []
    for line in sorted(raw_lines, key=lambda ws: (_box(ws)[1], _box(ws)[0])):
        for group in reversed(groups):
            if _joins(group, line):
                group.extend(line)
                break
        else:
            groups.append(list(line))
    out = []
    for group in groups:
        words = tuple(sorted(group, key=lambda w: w.x0))
        x0, y0, x1, y1 = _box(words)
        out.append(VisualLine(x0, y0, x1, y1, " ".join(w.text for w in words), words))
    return out


def _in_band(line: VisualLine, height: float) -> bool:
    return line.y1 < 0.10 * height or line.y0 > 0.85 * height


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


def parse_bbox_layout(xml_text: str, start_page: int = 1) -> list[PageLayout]:
    root = ET.fromstring(XML_ILLEGAL.sub("", xml_text))
    pages = []
    for page in (e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "page"):
        raw_lines = []
        for line in (e for e in page.iter() if e.tag.rsplit("}", 1)[-1] == "line"):
            words = []
            for w in line:
                text = clean_text(w.text or "").strip()
                if text:
                    words.append(
                        WordBox(
                            float(w.get("xMin")),
                            float(w.get("yMin")),
                            float(w.get("xMax")),
                            float(w.get("yMax")),
                            text,
                        )
                    )
            if words:
                raw_lines.append(words)
        width, height = float(page.get("width")), float(page.get("height"))
        lines = [
            l
            for l in _visual_lines(raw_lines)
            if not (_in_band(l, height) and PAGE_NUMBER.match(l.text))
        ]
        pages.append((width, height, lines))

    seen = defaultdict(set)
    for index, (_, height, lines) in enumerate(pages):
        for l in lines:
            if _in_band(l, height):
                seen[(_normalize(l.text), round(l.y0 / 5))].add(index)

    result = []
    for index, (width, height, lines) in enumerate(pages):
        number = start_page + index
        kept = tuple(
            l
            for l in lines
            if not (
                number > 3
                and _in_band(l, height)
                and len(seen[(_normalize(l.text), round(l.y0 / 5))]) >= 3
            )
        )
        result.append(PageLayout(number, width, height, kept))
    return result


def read_front_layout(pdf_path: Path, last_page: int) -> list[PageLayout]:
    proc = subprocess.run(
        [
            "pdftotext",
            "-bbox-layout",
            "-nodiag",
            "-f",
            "1",
            "-l",
            str(last_page),
            str(pdf_path),
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"pdftotext failed: {proc.stderr.strip()}")
    return parse_bbox_layout(proc.stdout)


DOC_TYPE = re.compile(
    r"SKRIPSI|TESIS|DISERTASI|TUGAS AKHIR|PROPOSAL SKRIPSI|THESIS|DISSERTATION",
    re.IGNORECASE,
)
SUBMISSION = re.compile(
    r"^(?:DIAJUKAN|DISUSUN\s+SEBAGAI|SUBMITTED|A\s+THESIS)\b", re.IGNORECASE
)
AUTHOR_ANCHOR = re.compile(
    r"^(?:DISUSUN\s+OLEH|DIAJUKAN\s+OLEH|OLEH|PENULIS|BY|\u0625\u0639\u062f\u0627\u062f)(?=\s*[:.]|\s*$)",
    re.IGNORECASE,
)
INSTITUTION_LINE = re.compile(
    r"^(?:UNIVERSITAS|INSTITUT|POLITEKNIK|SEKOLAH TINGGI|FAKULTAS|PROGRAM STUDI)\b",
    re.IGNORECASE,
)
COVER_CUE = re.compile(
    r"\b(?:SKRIPSI|TESIS|DISERTASI|TUGAS AKHIR|THESIS|DISSERTATION|UNIVERSITAS"
    r"|INSTITUT|POLITEKNIK|SEKOLAH TINGGI|OLEH)\b",
    re.IGNORECASE,
)
NON_COVER_HEAD = re.compile(
    r"(?:LEMBAR|HALAMAN)?\s*(?:PERSETUJUAN|PENGESAHAN|PERNYATAAN)", re.IGNORECASE
)
STANDALONE_HEAD = re.compile(
    r"(?:KATA\s+PENGANTAR|PRAKATA|ABSTRAK|ABSTRACT|RINGKASAN|INTISARI|SUMMARY|MOTTO"
    r"|PERSEMBAHAN|BIODATA(?:\s+\w+)?|(?:DAFTAR\s+)?RIWAYAT\s+HIDUP)\s*[:.]?",
    re.IGNORECASE,
)
APPROVAL_HEAD = re.compile(
    r"(?:LEMBAR|HALAMAN)?\s*(?:PERSETUJUAN|PENGESAHAN)", re.IGNORECASE
)
SUMMARY_HEAD = re.compile(r"(?:RINGKASAN|ABSTRAK|ABSTRACT)\b", re.IGNORECASE)
WRAP_DASH = re.compile(r"(?<![\s\-\u2013\u2010\u2011])[-\u2013\u2010\u2011]$")
SOFT_HYPHEN = chr(0xAD)
TOKEN = re.compile(r"[^\W_]{4,}")


def join_wrapped_lines(lines: list[str]) -> str:
    out, glue = "", False
    for raw in lines:
        line = raw.replace(SOFT_HYPHEN, "").strip()
        if not line:
            continue
        out = line if not out else out + ("" if glue else " ") + line
        glue = raw.rstrip().endswith(SOFT_HYPHEN) or bool(WRAP_DASH.search(line))
    return re.sub(r" {2,}", " ", out)


def _head_matches(page: PageLayout, pattern, count: int) -> bool:
    return any(pattern.match(l.text.strip()) for l in page.lines[:count])


def _cover_page(layout_pages: list[PageLayout]) -> PageLayout | None:
    for page in layout_pages[:3]:
        if _head_matches(page, NON_COVER_HEAD, 3) or any(
            STANDALONE_HEAD.fullmatch(l.text.strip())
            or LIST_HEADING.fullmatch(l.text.strip())
            for l in page.lines[:3]
        ):
            continue
        if sum(1 for l in page.lines if COVER_CUE.search(l.text)) < 3:
            continue
        if any(
            DOC_TYPE.fullmatch(l.text.strip())
            or SUBMISSION.match(l.text.strip())
            or AUTHOR_ANCHOR.match(l.text.strip())
            for l in page.lines
        ):
            return page
    return None


def _title_lines(page: PageLayout) -> list[str]:
    picked, prev = [], None
    for line in page.lines:
        text = line.text.strip()
        if prev is None:
            if SUBMISSION.match(text) or AUTHOR_ANCHOR.match(text):
                break
            if DOC_TYPE.fullmatch(text) or INSTITUTION_LINE.match(text):
                continue
        else:
            gap = line.y0 - prev.y1
            prev_h, h = prev.y1 - prev.y0, line.y1 - line.y0
            if (
                DOC_TYPE.fullmatch(text)
                or SUBMISSION.match(text)
                or AUTHOR_ANCHOR.match(text)
                or gap > max(55.0, 3.5 * prev_h)
            ):
                break
            if INSTITUTION_LINE.match(text) and (
                gap > 2.2 * prev_h
                or abs(h - prev_h) > 0.25 * prev_h
                or line.y0 > 0.60 * page.height
            ):
                break
        picked.append(text)
        prev = line
    return picked


def _recall(wanted_text: str, text: str) -> float:
    wanted = set(TOKEN.findall(wanted_text.lower()))
    have = set(TOKEN.findall(text.lower()))
    return len(wanted & have) / len(wanted) if wanted else 0.0


def extract_title(layout_pages: list[PageLayout]) -> tuple[str, list[str]]:
    cover = _cover_page(layout_pages)
    title = join_wrapped_lines(_title_lines(cover)) if cover else ""
    if not title:
        return "", ["title_not_found"]
    warnings = []
    if cover.number > 1:
        warnings.append("cover_scanned_fallback")
        sources = [
            p
            for p in layout_pages
            if p.number != cover.number
            and (
                _head_matches(p, APPROVAL_HEAD, 3) or _head_matches(p, SUMMARY_HEAD, 5)
            )
        ]
        if sources and TOKEN.search(title.lower()):
            if (
                max(_recall(title, " ".join(l.text for l in p.lines)) for p in sources)
                < 0.70
            ):
                warnings.append("cover_fallback_mismatch")
    return title, warnings


NAME_LABEL = re.compile(
    r"^\s*(?:Nama(?:\s+(?:Lengkap|Mahasiswa))?|Penulis|Oleh|Disusun\s+Oleh|By)\s*:\s*",
    re.IGNORECASE,
)
FIELD_LABEL = re.compile(
    r"[\s(]+(?:Dosen\s+Pembimbing|Pembimbing|NIM|NPM|NRP|No\.?\s*Pokok|Program\s+Studi"
    r"|Prodi|Jurusan|Fakultas|Mulai|Tanggal)\b.*$",
    re.IGNORECASE,
)
DIGIT_RUN = re.compile(r"\d[\d .-]*\d")
NAME_PREFIX = re.compile(
    r"^(?:Dr\.\s*\(H\.C\.\)|(?:Prof|Drs|Dra|Dr|Ir|drg|drh|dr|Apt|Ns|Bd|Hj|H|KH|K\.H"
    r"|Ust|Pdt|Rm)\.|Ustadzah?\b)\s*",
    re.IGNORECASE,
)
SEGMENT = r"[A-Z][A-Za-z]{0,3}\."
IPM_TAIL = re.compile(r"(?:,\s*|\s+)\(?(?:IPM|ASEAN\s+Eng\.?)\)?$")
DOTTED_TAIL = re.compile(
    rf"(?:,\s*(?:{SEGMENT}){{2,}}|\s+(?:S|M|Ph|Dr)[A-Za-z]{{0,3}}\.(?:{SEGMENT})+)$"
)
LONG_TAIL = re.compile(
    r"(?:,\s*|\s+)(?:SKOM|SPDI|MPDI|MKES|SKEP|SPSI|SHUM|MHUM|MSOS|MSI|SSI|MKN)$"
)
SHORT_TAIL = re.compile(r"(?:,\s*|\s+)(?:ST|SE|SH|MT|MM|MA|MS|MH|AK|CA|GR)$")
APOSTROPHE_CAP = re.compile(r"([A-Za-z]{2,}['\u2019])([A-Z])")
SURNAME_PREFIXES = (
    "al",
    "el",
    "as",
    "ash",
    "asy",
    "az",
    "ar",
    "an",
    "ad",
    "abdul",
    "abdur",
)
NIM_LINE = re.compile(r"(?:(?:NIM|NPM|NRP)\b\s*[:.]?\s*)?\d[\d .-]*\d", re.IGNORECASE)
LABEL_LINE = re.compile(
    r"(?:NIM|NPM|NRP|Dosen|Pembimbing|Program\s+Studi|Prodi|Jurusan)\b", re.IGNORECASE
)
NAME_FIELD = re.compile(r"Nama(?:\s+(?:Lengkap|Mahasiswa))?\s*:\s*\S", re.IGNORECASE)
IDENTITY_HEAD = re.compile(
    r"(?:LEMBAR|HALAMAN|SURAT)?\s*(?:PERNYATAAN|BIODATA|(?:DAFTAR\s+)?RIWAYAT\s+HIDUP)",
    re.IGNORECASE,
)
APPROVAL_STOP = re.compile(
    r"Telah\s+diperi|disetujui|disahkan|Menyetujui|Pembimbing", re.IGNORECASE
)
PREAMBLE = re.compile(r"([^,\d]+?)\s*,\s*\d[\d .-]{6,}\d")


def _smart_title(name: str) -> str:
    def word(token: str) -> str:
        if re.fullmatch(r"(?:[A-Z]\.)+|[A-Z]", token):
            return token
        return re.sub(r"[A-Za-z]+", lambda m: m.group().capitalize(), token)

    return " ".join(word(t) for t in name.split())


def _strip_degree(text: str) -> str:
    for pattern in (IPM_TAIL, DOTTED_TAIL, LONG_TAIL, SHORT_TAIL):
        m = pattern.search(text)
        if not m:
            continue
        head = text[: m.start()]
        if not head.strip(" ,"):
            continue
        if (
            pattern is SHORT_TAIL
            and "," not in m.group()
            and not any(c.islower() for c in head)
        ):
            continue
        return head
    return text


def clean_author_name(raw: str) -> str:
    text = NAME_LABEL.sub("", " ".join(raw.split()))
    text = FIELD_LABEL.sub("", text)
    text = DIGIT_RUN.sub(
        lambda m: " " if sum(c.isdigit() for c in m.group()) >= 8 else m.group(), text
    )
    text = re.sub(r"\(\s*\)", " ", text)
    text = " ".join(re.sub(r"\s+\.", ".", text).split())
    while True:
        m = NAME_PREFIX.match(text)
        if not (m and text[m.end() :].strip()):
            break
        text = text[m.end() :]
    while True:
        shorter = _strip_degree(text.rstrip(" ,;:/(-["))
        if shorter == text:
            break
        text = shorter
    return text.rstrip(" ,.;:-/")


def format_author_dspace(full_name: str) -> tuple[str, list[str]]:
    name = " ".join(full_name.split())
    if name.isupper():
        name = _smart_title(name)
    name = APOSTROPHE_CAP.sub(lambda m: m.group(1) + m.group(2).lower(), name)
    if "," in name:
        return name, []
    tokens = name.split()
    if not tokens:
        return "", []
    if len(tokens) == 1:
        return tokens[0], ["author_mononym"]
    if len(tokens) >= 3 and tokens[-2].lower() in SURNAME_PREFIXES:
        return f"{tokens[-2]} {tokens[-1]}, {' '.join(tokens[:-2])}", []
    warnings = []
    if any(t.lower() in ("bin", "binti", "bt") for t in tokens):
        warnings.append("author_review_particle")
    if len(re.sub(r"\W", "", tokens[-1])) == 1:
        warnings.append("author_review_initial")
    return f"{tokens[-1]}, {' '.join(tokens[:-1])}", warnings


def _is_nim_line(text: str) -> bool:
    m = NIM_LINE.fullmatch(text.strip())
    return bool(m) and sum(c.isdigit() for c in m.group()) >= 8


def _not_name(text: str) -> bool:
    return bool(
        _is_nim_line(text)
        or LABEL_LINE.match(text)
        or INSTITUTION_LINE.match(text)
        or SUBMISSION.match(text)
        or DOC_TYPE.fullmatch(text)
    )


def _cover_candidate(cover: PageLayout) -> str:
    lines = cover.lines
    start = next(
        (i for i, l in enumerate(lines) if AUTHOR_ANCHOR.match(l.text.strip())), None
    )
    if start is not None:
        text = lines[start].text.strip()
        inline = text[AUTHOR_ANCHOR.match(text).end() :].lstrip(" :.-")
        picked, prev = ([inline] if inline else []), lines[start]
        for line in lines[start + 1 :]:
            text = line.text.strip()
            if _not_name(text):
                break
            if picked and line.y0 - prev.y1 > 2.5 * (prev.y1 - prev.y0):
                break
            picked.append(text)
            prev = line
            if len(picked) == 2:
                break
        return " ".join(picked)
    for i, line in enumerate(lines):
        centered = abs((line.x0 + line.x1) / 2 - cover.width / 2) < 0.1 * cover.width
        if (
            _is_nim_line(line.text)
            and centered
            and 0.45 * cover.height <= line.y0
            and line.y1 <= 0.85 * cover.height
        ):
            picked, prev = [], line
            for above in reversed(lines[:i]):
                text = above.text.strip()
                if _not_name(text) or prev.y0 - above.y1 > 2.5 * (above.y1 - above.y0):
                    break
                picked.insert(0, text)
                prev = above
                if len(picked) == 2:
                    break
            return " ".join(picked)
    return ""


def _secondary_candidates(
    layout_pages: list[PageLayout], cover: PageLayout | None
) -> list[str]:
    out = []
    for page in layout_pages:
        if cover and page.number == cover.number:
            continue
        lines = page.lines
        if _head_matches(page, IDENTITY_HEAD, 3):
            out.extend(
                next(
                    (
                        [l.text.strip()]
                        for l in lines
                        if l.y0 < 0.6 * page.height and NAME_FIELD.match(l.text.strip())
                    ),
                    [],
                )
            )
        heading = next(
            (i for i, l in enumerate(lines[:5]) if SUMMARY_HEAD.match(l.text.strip())),
            None,
        )
        if heading is not None:
            joined = " ".join(l.text.strip() for l in lines[heading + 1 : heading + 3])
            m = PREAMBLE.match(joined)
            if m:
                out.append(m.group(1))
        if _head_matches(page, APPROVAL_HEAD, 3):
            stop = next(
                (
                    i
                    for i, l in enumerate(lines)
                    if i > 0 and APPROVAL_STOP.search(l.text)
                ),
                len(lines),
            )
            above = [l.text.strip() for l in lines[:stop]]
            named = next((t for t in above if NAME_FIELD.match(t)), None)
            if named:
                out.append(named)
            else:
                out.extend(
                    above[i - 1]
                    for i, t in enumerate(above)
                    if i > 0 and _is_nim_line(t)
                )
    return out


def _name_key(name: str) -> list[str]:
    return [re.sub(r"['\u2019]", "", t).lower() for t in name.split()]


def extract_author(layout_pages: list[PageLayout]) -> tuple[str, list[str]]:
    cover = _cover_page(layout_pages)
    primary = clean_author_name(_cover_candidate(cover)) if cover else ""
    secondary = [
        c
        for c in map(clean_author_name, _secondary_candidates(layout_pages, cover))
        if c
    ]
    mixed = [c for c in secondary if not c.isupper()]
    base = primary or next(iter(mixed or secondary), "")
    if not base:
        return "", ["author_not_found"]
    if base.isupper() or APOSTROPHE_CAP.search(base):
        key = _name_key(base)
        base = next((c for c in mixed if _name_key(c) == key), base)
    return format_author_dspace(base)


ID_ABSTRACT_HEAD = re.compile(
    r"(?:ABSTRAK(?:SI)?|RINGKASAN|INTISARI)(?:\s+(?:PENELITIAN|SKRIPSI|TESIS|DISERTASI"
    r"|EKSEKUTIF|BAHASA\s+INDONESIA))?\s*[:.]?",
    re.IGNORECASE,
)
EN_ABSTRACT_HEAD = re.compile(r"(?:ABSTRACT|ABSTRACK)\s*[:.]?", re.IGNORECASE)
KEYWORDS_LINE = re.compile(
    r"Kata[\s\-]*(?:kata[\s\-]*)?kunci\s*(?:[:;=.\-]|$)|Keywords?\s*(?:[:;=.\-]|$)"
    r"|\u0627\u0644\u0643\u0644\u0645\u0627\u062a\s+(?:\u0627\u0644\u0645\u0641\u062a\u0627\u062d\u064a\u0629|\u0627\u0644\u062f\u0627\u0644\u0629)",
    re.IGNORECASE,
)
INLINE_KEYWORDS = re.compile(r"\bKata\s+Kunci\s*:", re.IGNORECASE)
FOREIGN_ABSTRACT_HEAD = re.compile(
    r"(?:ABSTRACT|ABSTRACK|SUMMARY|SUMARRY|EXECUTIVE\s+SUMMARY)\s*[:.]?"
    r"|(?:\u0645\u0644\u062e\u0635|\u0645\u0633\u062a\u062e\u0644\u0635)(?:\s+\S+)?",
    re.IGNORECASE,
)
SECTION_HEAD = re.compile(
    r"KATA\s+PENGANTAR|PRAKATA|BIODATA|MOTTO|PERSEMBAHAN|(?:DAFTAR|LEMBAR|HALAMAN|BAB)\s+\S"
)
KEY_VALUE = re.compile(
    r"(?:Nama|NIM|NPM|NRP|Judul|(?:Dosen\s+)?Pembimbing)\b[^:]{0,20}:", re.IGNORECASE
)
SUPERVISOR = re.compile(
    r"\b(?:Pembimbing|Promotor|Supervisor|Advisor)\b", re.IGNORECASE
)
PROSE_MARKER = re.compile(
    r"penelitian ini|bertujuan|hasil penelitian|metode yang digunakan", re.IGNORECASE
)
NIM_LABEL = re.compile(r"\b(?:NIM|NPM)\b", re.IGNORECASE)
YEAR_RANGE = re.compile(r"\d{4}\s*-\s*\d{4}")
ID_WORDS = frozenset(
    "yang dan di ini itu dengan untuk dari dalam pada adalah tidak akan oleh sebagai"
    " atau bahwa juga dapat ke tersebut serta karena".split()
)
EN_WORDS = frozenset(
    "the of and to in is are was were for with that this by on as from be an which"
    " these using".split()
)


def _language_hits(text: str) -> tuple[int, int]:
    words = re.findall(r"[^\W\d_]+", text.lower())
    return sum(w in ID_WORDS for w in words), sum(w in EN_WORDS for w in words)


def _abstract_stop(text: str) -> bool:
    return bool(
        KEYWORDS_LINE.match(text)
        or FOREIGN_ABSTRACT_HEAD.fullmatch(text)
        or STANDALONE_HEAD.fullmatch(text)
        or LIST_HEADING.fullmatch(text)
        or SECTION_HEAD.match(text)
        or (
            not text[:1].islower()
            and (
                CHAPTER.match(text)
                or ARABIC_CHAPTER.match(text)
                or APPENDIX.match(text)
            )
        )
    )


def _abstract_rows(
    layout_pages: list[PageLayout], index: int, start: int, list_pages: set[int]
) -> list[tuple[int, VisualLine]]:
    rows = []
    for page in layout_pages[index : index + 3]:
        if page is not layout_pages[index] and (
            page.number in list_pages or _head_matches(page, APPROVAL_HEAD, 3)
        ):
            break
        for line in page.lines[start:]:
            text = line.text.strip()
            if _abstract_stop(text):
                return rows
            cut = INLINE_KEYWORDS.search(text)
            if cut:
                head = text[: cut.start()].rstrip()
                if head:
                    rows.append((page.number, replace(line, text=head)))
                return rows
            rows.append((page.number, line))
        start = 0
    return rows


def _has_nim(text: str) -> bool:
    return bool(NIM_LABEL.search(text)) or any(
        sum(c.isdigit() for c in m.group()) >= 8 and not YEAR_RANGE.fullmatch(m.group())
        for m in DIGIT_RUN.finditer(text)
    )


def _is_preamble(lines: list[VisualLine], cover_title: str, cover_author: str) -> bool:
    text = " ".join(l.text.strip() for l in lines)
    nim, supervisor = _has_nim(text), bool(SUPERVISOR.search(text))
    if len(text) > 650 or (PROSE_MARKER.search(text) and not (nim or supervisor)):
        return False
    cue = bool(COVER_CUE.search(text))
    return (
        supervisor
        or any(KEY_VALUE.match(l.text.strip()) for l in lines)
        or (nim and cue)
        or (
            _recall(cover_title, text) >= 0.75
            and (_recall(cover_author, text) >= 0.75 or cue)
        )
    )


def _gap_limit(gaps: list[float], heights: list[float]) -> float:
    return (median(gaps) if gaps else 0.0) + max(4.0, 0.35 * median(heights))


def _strip_preamble(
    rows: list[tuple[int, VisualLine]], cover_title: str, cover_author: str
) -> list[tuple[int, VisualLine]]:
    first = [line for number, line in rows if number == rows[0][0]] if rows else []
    if not first:
        return rows
    left, right = min(l.x0 for l in first), max(l.x1 for l in first)
    limit = _gap_limit(
        [b.y0 - a.y1 for a, b in pairwise(first)], [l.y1 - l.y0 for l in first]
    )
    blocks = [[first[0]]]
    for a, b in pairwise(first):
        opens = b.x0 - left >= 12.0 and a.x0 - left < 12.0 and right - b.x1 < 12.0
        if b.y0 - a.y1 > limit or opens:
            blocks.append([])
        blocks[-1].append(b)
    skip = 0
    for block in blocks:
        if not _is_preamble(block, cover_title, cover_author):
            break
        skip += len(block)
    return rows[skip:]


def _paragraphs(rows: list[tuple[int, VisualLine]]) -> list[str]:
    by_page = defaultdict(list)
    for number, line in rows:
        by_page[number].append(line)
    lefts = {n: sorted(l.x0 for l in ls)[len(ls) // 4] for n, ls in by_page.items()}
    rights = {n: max(l.x1 for l in ls) for n, ls in by_page.items()}
    limit = _gap_limit(
        [b.y0 - a.y1 for (m, a), (n, b) in pairwise(rows) if m == n],
        [l.y1 - l.y0 for _, l in rows],
    )
    groups = [[rows[0][1].text]]
    for (m, prev), (n, cur) in pairwise(rows):
        indented = cur.x0 - lefts[n] >= 12.0
        fits = rights[m] - prev.x1 <= cur.words[0].x1 - cur.words[0].x0 + 5.0
        if m != n:
            split = indented or not fits
        else:
            split = (
                indented
                or cur.y0 - prev.y1 > limit
                or (prev.text.endswith((".", "!", "?")) and not fits)
            )
        if split:
            groups.append([])
        groups[-1].append(cur.text)
    return [join_wrapped_lines(g) for g in groups]


def _abstract_text(
    layout_pages: list[PageLayout],
    index: int,
    start: int,
    list_pages: set[int],
    cover_title: str,
    cover_author: str,
) -> str:
    rows = _strip_preamble(
        _abstract_rows(layout_pages, index, start, list_pages),
        cover_title,
        cover_author,
    )
    if not rows:
        return ""
    kept = []
    for paragraph in _paragraphs(rows):
        id_hits, en_hits = _language_hits(paragraph)
        if en_hits >= 4 and en_hits > id_hits * 2:
            break
        kept.append(paragraph)
    text = "\n\n".join(kept)
    id_hits, en_hits = _language_hits(text)
    return text if text and id_hits >= en_hits else ""


def extract_abstract_id(
    layout_pages: list[PageLayout],
    list_pages: set[int],
    cover_title: str = "",
    cover_author: str = "",
) -> tuple[str, list[str]]:
    pages = [
        (i, p)
        for i, p in enumerate(layout_pages)
        if p.number not in list_pages and not _head_matches(p, APPROVAL_HEAD, 3)
    ]
    for heading, warnings in (
        (ID_ABSTRACT_HEAD, []),
        (EN_ABSTRACT_HEAD, ["abstract_heading_fallback"]),
    ):
        hits = [
            (i, j)
            for i, p in pages
            for j, l in enumerate(p.lines)
            if heading.fullmatch(l.text.strip())
        ]
        for i, j in hits:
            text = _abstract_text(
                layout_pages, i, j + 1, list_pages, cover_title, cover_author
            )
            id_hits, en_hits = _language_hits(text)
            if text and (not warnings or (id_hits >= 5 and id_hits > en_hits * 2)):
                return text, warnings
        if hits:
            break
    return "", ["abstract_not_found"]


def front_end_page(ranges: dict[str, list[tuple[int, int]]], total_pages: int) -> int:
    first = ranges.get("first_chapter")
    end = min(first[0][0] - 1, 40) if first else min(total_pages, 25)
    return max(end, 1)


def extract_metadata(
    pdf_path: Path,
    ranges: dict[str, list[tuple[int, int]]],
    headings: list[tuple[int, str, int]],
    total_pages: int,
) -> MetadataResult:
    layout_pages = read_front_layout(pdf_path, front_end_page(ranges, total_pages))
    list_pages = {p for p, k, _ in headings if k == "list"}
    title, title_warnings = extract_title(layout_pages)
    author, author_warnings = extract_author(layout_pages)
    abstract, abstract_warnings = extract_abstract_id(
        layout_pages, list_pages, title, author
    )
    warnings = dict.fromkeys(title_warnings + author_warnings + abstract_warnings)
    return MetadataResult(title, author, abstract, tuple(warnings))


def _fixture_xml(pages) -> str:
    """Build bbox-layout XML from [(width, height, [(x0, y0, x1, y1, text), ...]), ...].

    A row's text is either a string, whose words are spread proportionally
    across the row, or a list of explicit (x0, x1, word) boxes.
    """
    out = ["<html><body><doc>"]
    for width, height, rows in pages:
        out.append(f'<page width="{width}" height="{height}"><flow>')
        for x0, y0, x1, y1, text in rows:
            boxes = text
            if isinstance(text, str):
                words = text.split(" ")
                total = sum(len(w) for w in words) + len(words) - 1
                boxes, pos = [], 0
                for word in words:
                    boxes.append(
                        (
                            x0 + (x1 - x0) * pos / total,
                            x0 + (x1 - x0) * (pos + len(word)) / total,
                            word,
                        )
                    )
                    pos += len(word) + 1
            attrs = f'xMin="{x0}" yMin="{y0}" xMax="{x1}" yMax="{y1}"'
            out.append(f"<block {attrs}><line {attrs}>")
            for wx0, wx1, word in boxes:
                out.append(
                    f'<word xMin="{wx0}" yMin="{y0}" xMax="{wx1}" yMax="{y1}">'
                    f"{escape(word)}</word>"
                )
            out.append("</line></block>")
        out.append("</flow></page>")
    out.append("</doc></body></html>")
    return "".join(out)


def selftest() -> None:
    def test_parse_bbox_layout():
        raw_xml = (
            "<html><body><doc>\n"
            '<page width="595.32" height="841.92">\n'
            '<flow><block xMin="100" yMin="20" xMax="120" yMax="34">'
            '<line xMin="100" yMin="20" xMax="120" yMax="34">'
            '<word xMin="100" yMin="20" xMax="120" yMax="34">i</word>'
            "</line></block>"
            '<block xMin="80" yMin="100" xMax="500" yMax="136">'
            '<line xMin="80" yMin="100" xMax="500" yMax="119.4">'
            '<word xMin="80" yMin="100" xMax="200" yMax="119.4">ANALISIS\x0b</word>'
            '<word xMin="210" yMin="100" xMax="310" yMax="119.4">\ufb01lter</word>'
            "</line>"
            '<line xMin="80" yMin="116.1" xMax="500" yMax="135.5">'
            '<word xMin="80" yMin="116.1" xMax="200" yMax="135.5">m\u00b3</word>'
            "</line></block>"
            '<block xMin="64" yMin="200" xMax="100" yMax="212">'
            '<line xMin="64" yMin="200" xMax="100" yMax="212">'
            '<word xMin="64" yMin="200" xMax="100" yMax="212">Nama</word>'
            "</line></block>"
            '<block xMin="142" yMin="200.5" xMax="260" yMax="212.5">'
            '<line xMin="142" yMin="200.5" xMax="260" yMax="212.5">'
            '<word xMin="142" yMin="200.5" xMax="260" yMax="212.5">: Budi</word>'
            "</line></block>"
            '<block xMin="290" yMin="790" xMax="310" yMax="802">'
            '<line xMin="290" yMin="790" xMax="310" yMax="802">'
            '<word xMin="290" yMin="790" xMax="310" yMax="802">xv</word>'
            "</line></block>"
            "</flow></page></doc></body></html>"
        )
        pages = parse_bbox_layout(raw_xml)
        assert len(pages) == 1
        texts = [line.text for line in pages[0].lines]
        assert texts == ["ANALISIS filter", "m\u00b3", "Nama : Budi"], texts

    def test_namespace_and_start_page():
        xml = _fixture_xml([(600, 800, [(50, 300, 150, 312, "Hello world")])])
        xml = xml.replace("<html>", '<html xmlns="http://www.w3.org/1999/xhtml">')
        pages = parse_bbox_layout(xml, start_page=7)
        assert pages[0].number == 7
        assert pages[0].lines[0].text == "Hello world"
        assert [w.text for w in pages[0].lines[0].words] == ["Hello", "world"]

    def test_running_footer_exempts_first_pages():
        footer = (100, 780, 300, 792, "UNIVERSITAS CONTOH & FAKULTAS")
        body = [(100, 300, 300, 312, f"Body page {n}") for n in range(1, 6)]
        pages = parse_bbox_layout(
            _fixture_xml([(600, 800, [body[n], footer]) for n in range(5)])
        )
        kept = [any(l.text.startswith("UNIVERSITAS") for l in p.lines) for p in pages]
        assert kept == [True, True, True, False, False], kept
        assert all(p.lines[0].text.startswith("Body") for p in pages)

    def test_footer_on_two_pages_is_kept():
        footer = (100, 780, 300, 792, "ONLY TWICE")
        rows = [(100, 300, 300, 312, "Body")]
        pages = parse_bbox_layout(
            _fixture_xml([(600, 800, rows)] * 3 + [(600, 800, rows + [footer])] * 2)
        )
        assert [len(p.lines) for p in pages] == [1, 1, 1, 2, 2]

    def test_clean_text():
        assert clean_text("a\u200bb\ufeff c\u00a0d") == "ab c d"
        assert clean_text("\ufb03x\u00b3") == "ffix\u00b3"
        assert clean_text("\u200fabc\u202c") == "abc"

    def test_noncharacters_do_not_break_parsing():
        xml = _fixture_xml([(600, 800, [(50, 300, 150, 312, "Ab\ufffe\uffffc d")])])
        assert parse_bbox_layout(xml)[0].lines[0].text == "Abc d"

    def cover_pages(pages):
        return parse_bbox_layout(
            _fixture_xml(
                [
                    (
                        595.32,
                        841.92,
                        [(x0, y, x1, y + h, t) for x0, y, x1, h, t in rows],
                    )
                    for rows in pages
                ]
            )
        )

    def row(y, text, h=19.4):
        return (60, y, 535, h, text)

    def test_title_standard_cover():
        pages = cover_pages(
            [
                [
                    (280, 20, 290, 14, "i"),
                    row(100, "ANALISIS KAPASITAS SALURAN DENGAN HEC-"),
                    row(123, "RAS DAN EPA SWMM\u2013"),
                    row(146, "Based UNTUK KAWASAN KEDUNGLURAH \u2013"),
                    row(169, "GANDUSARI"),
                    row(400, "SKRIPSI"),
                    row(500, "Oleh:"),
                    row(540, "Fulan bin Fulan"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ]
            ]
        )
        title, warnings = extract_title(pages)
        expected = (
            "ANALISIS KAPASITAS SALURAN DENGAN HEC-RAS DAN EPA SWMM\u2013Based "
            "UNTUK KAWASAN KEDUNGLURAH \u2013 GANDUSARI"
        )
        assert title == expected, title
        assert warnings == [], warnings

    def test_title_keeps_institution_phrase():
        pages = cover_pages(
            [
                [
                    row(150, "EVALUASI LAYANAN PERPUSTAKAAN"),
                    row(173, "UNIVERSITAS ISLAM MALANG"),
                    row(400, "SKRIPSI"),
                    row(500, "Oleh:"),
                ]
            ]
        )
        title, warnings = extract_title(pages)
        expected = "EVALUASI LAYANAN PERPUSTAKAAN UNIVERSITAS ISLAM MALANG"
        assert (title, warnings) == (expected, []), (title, warnings)

    def test_title_after_leading_doc_type():
        pages = cover_pages(
            [
                [
                    row(100, "SKRIPSI"),
                    row(200, "PENGARUH SUHU TERHADAP LAJU KOROSI"),
                    row(223, "BAJA KARBON"),
                    row(330, "Diajukan sebagai salah satu syarat"),
                    row(500, "Oleh:"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ]
            ]
        )
        title, warnings = extract_title(pages)
        expected = "PENGARUH SUHU TERHADAP LAJU KOROSI BAJA KARBON"
        assert (title, warnings) == (expected, []), (title, warnings)

    def stale_cover_pages(summary):
        return cover_pages(
            [
                [],
                [
                    row(100, "SKRIPSI"),
                    row(200, "SIMULASI JARINGAN DISTRIBUSI AIR BERSIH"),
                    row(223, "MENGGUNAKAN EPANET 2.2 DI DESA CONTOH"),
                    row(400, "Oleh:"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ],
                [row(100, "KATA PENGANTAR")],
                [row(100, "RINGKASAN"), row(150, summary)],
            ]
        )

    def test_title_stale_cover_mismatch():
        pages = stale_cover_pages("Penelitian memodelkan banjir sungai dengan HEC-RAS.")
        title, warnings = extract_title(pages)
        expected = "SIMULASI JARINGAN DISTRIBUSI AIR BERSIH MENGGUNAKAN EPANET 2.2 DI DESA CONTOH"
        assert title == expected, title
        assert warnings == [
            "cover_scanned_fallback",
            "cover_fallback_mismatch",
        ], warnings

    def test_title_stale_cover_match():
        pages = stale_cover_pages(
            "Simulasi jaringan distribusi air bersih menggunakan EPANET di desa contoh."
        )
        warnings = extract_title(pages)[1]
        assert warnings == ["cover_scanned_fallback"], warnings

    def test_title_preface_is_not_cover():
        pages = cover_pages(
            [
                [],
                [row(100, "LEMBAR PERSETUJUAN"), row(150, "Skripsi ini disetujui")],
                [
                    row(100, "KATA PENGANTAR"),
                    row(150, "Puji syukur atas selesainya skripsi ini."),
                    row(173, "Terima kasih kepada Rektor Universitas Contoh."),
                    row(196, "Penulis menyadari skripsi ini belum sempurna."),
                ],
            ]
        )
        assert extract_title(pages) == ("", ["title_not_found"])

    def test_title_starting_with_heading_word():
        pages = cover_pages(
            [
                [
                    row(100, "RINGKASAN KINERJA DOSEN BERBASIS"),
                    row(123, "DAFTAR HARGA SISTEM INFORMASI"),
                    row(400, "SKRIPSI"),
                    row(500, "Oleh:"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ]
            ]
        )
        title, warnings = extract_title(pages)
        expected = "RINGKASAN KINERJA DOSEN BERBASIS DAFTAR HARGA SISTEM INFORMASI"
        assert (title, warnings) == (expected, []), (title, warnings)

    def test_wrapped_title_line_starting_with_oleh():
        pages = cover_pages(
            [
                [
                    row(60, "SKRIPSI"),
                    row(100, "ANALISIS KERUSAKAN JALAN YANG DISEBABKAN"),
                    row(123, "OLEH BEBAN KENDARAAN BERLEBIH"),
                    row(400, "Oleh:"),
                    row(440, "Budi Santoso"),
                    row(465, "NIM. 12345678901"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ]
            ]
        )
        expected_title = (
            "ANALISIS KERUSAKAN JALAN YANG DISEBABKAN OLEH BEBAN KENDARAAN BERLEBIH"
        )
        assert extract_title(pages) == (expected_title, []), extract_title(pages)
        assert extract_author(pages) == ("Santoso, Budi", []), extract_author(pages)

    def test_title_not_found():
        pages = cover_pages([[], [], []])
        assert extract_title(pages) == ("", ["title_not_found"])

    def test_join_soft_hyphen():
        assert (
            join_wrapped_lines(["peng" + SOFT_HYPHEN, "airan  baru"])
            == "pengairan baru"
        )

    def test_author_cover_cross_checked():
        pages = cover_pages(
            [
                [
                    row(100, "JUDUL CONTOH PENELITIAN"),
                    row(400, "SKRIPSI"),
                    row(480, "DISUSUN OLEH:"),
                    row(520, "RINA AYU KARTIKA SARI"),
                    row(545, "12345678901"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ],
                [
                    row(100, "RINGKASAN"),
                    row(
                        130,
                        "Rina Ayu Kartika Sari, 12.345.678.901, Program Studi Teknik Sipil.",
                    ),
                ],
            ]
        )
        assert extract_author(pages) == ("Sari, Rina Ayu Kartika", []), extract_author(
            pages
        )

    def test_author_adopts_secondary_spelling():
        pages = cover_pages(
            [
                [
                    row(400, "SKRIPSI"),
                    row(480, "DISUSUN OLEH:"),
                    row(520, "AHMAD NURI SAPUTRA"),
                    row(545, "12345678901"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ],
                [
                    row(100, "SURAT PERNYATAAN"),
                    row(200, "Nama : Ahmad Nur\u2019I Saputra"),
                ],
            ]
        )
        expected = ("Saputra, Ahmad Nur\u2019i", [])
        assert extract_author(pages) == expected, extract_author(pages)

    def test_author_centered_nim_fallback():
        pages = cover_pages(
            [
                [
                    row(100, "JUDUL CONTOH PENELITIAN"),
                    row(330, "Diajukan sebagai syarat tugas akhir"),
                    row(400, "SKRIPSI"),
                    row(500, "Budi Santoso"),
                    row(525, "NIM. 12345678901"),
                    row(700, "UNIVERSITAS ISLAM MALANG"),
                ]
            ]
        )
        assert extract_author(pages) == ("Santoso, Budi", []), extract_author(pages)

    def test_author_identity_page_ignores_supervisor():
        pages = cover_pages(
            [
                [],
                [
                    row(100, "SURAT PERNYATAAN"),
                    row(
                        200,
                        "Nama : Fajar Rizki Hamdani Dosen Pembimbing I : Dr. Ani Wulandari, S.T., M.T.",
                    ),
                ],
            ]
        )
        assert extract_author(pages) == ("Hamdani, Fajar Rizki", []), extract_author(
            pages
        )

    def test_author_approval_page_stops_at_typo():
        pages = cover_pages(
            [
                [],
                [
                    row(100, "LEMBAR PERSETUJUAN"),
                    row(150, "Siti Aminah"),
                    row(175, "NIM : 12345678901"),
                    row(250, "Telah diperika oleh:"),
                    row(300, "Pembimbing I"),
                    row(325, "Nama : Dr. Ani Wulandari, M.T."),
                ],
            ]
        )
        assert extract_author(pages) == ("Aminah, Siti", []), extract_author(pages)

    def test_author_not_found():
        assert extract_author(cover_pages([[], [], []])) == ("", ["author_not_found"])

    def test_clean_author_name():
        cases = {
            "Prof. Dr . Ir . Hj. Siti Aminah, S.Pd.I., M.Pd., (IPM)": "Siti Aminah",
            "M. Rizki Pratama, S.Tr.Kom., 123 4567 8 901 Program Studi Teknik Sipil": "M. Rizki Pratama",
            "apt. Dewi Lestari, S.Farm.": "Dewi Lestari",
            "BUDI SANTOSO SKOM": "BUDI SANTOSO",
            "CHEN MA": "CHEN MA",
            "Nama Lengkap : Budi Santoso": "Budi Santoso",
            "Nama Mahasiswa: Budi Santoso": "Budi Santoso",
            "Budi Santoso, S.T.": "Budi Santoso",
            "Budi Santoso ST": "Budi Santoso",
            "Budi Santoso (NIM 12345678901)": "Budi Santoso",
            "BUDI SANTOSO, ST": "BUDI SANTOSO",
            "Nama : Fajar Rizki Hamdani Dosen Pembimbing I : Dr. Ani": "Fajar Rizki Hamdani",
        }
        for raw, expected in cases.items():
            assert clean_author_name(raw) == expected, (raw, clean_author_name(raw))

    def test_format_author_dspace():
        cases = {
            "John O\u2019Connor": ("O\u2019Connor, John", []),
            "Ahmad Nur\u2019I Saputra": ("Saputra, Ahmad Nur\u2019i", []),
            "BUDI SANTOSO": ("Santoso, Budi", []),
            "CHEN MA": ("Ma, Chen", []),
            "M. RIZKI PRATAMA": ("Pratama, M. Rizki", []),
            "MOH. SAIFUL ANAM": ("Anam, Moh. Saiful", []),
            "R.A. KARTINI PUTRI": ("Putri, R.A. Kartini", []),
            "Supriyadi": ("Supriyadi", ["author_mononym"]),
            "Ahmad Al-Mansur": ("Al-Mansur, Ahmad", []),
            "Muhammad As Shiddiq": ("As Shiddiq, Muhammad", []),
            "Rizki Abdul Rahman": ("Abdul Rahman, Rizki", []),
            "Ahmad bin Ali": ("Ali, Ahmad bin", ["author_review_particle"]),
            "Santoso, Budi": ("Santoso, Budi", []),
            "Budi S.": ("S., Budi", ["author_review_initial"]),
        }
        for raw, expected in cases.items():
            assert format_author_dspace(raw) == expected, (
                raw,
                format_author_dspace(raw),
            )

    def abstract_pages(pages, width=600, height=800, start_page=1):
        return parse_bbox_layout(
            _fixture_xml([(width, height, rows) for rows in pages]), start_page
        )

    def para(x0, y, x1, text, h=12.0):
        return (x0, y, x1, y + h, text)

    def first_word(x0, width, x1, text):
        head, *rest = text.split(" ")
        step = (x1 - x0 - width) / len(rest)
        return [(x0, x0 + width, head)] + [
            (x0 + width + step * i + 3, x0 + width + step * (i + 1), word)
            for i, word in enumerate(rest)
        ]

    def test_abstract_strips_preamble_without_supervisor_label():
        body = [
            "Pertumbuhan lalu lintas kendaraan berat pada ruas jalan kabupaten terus meningkat",
            "setiap tahun dan mempercepat kerusakan perkerasan lentur yang telah dibangun.",
            "Kerusakan tersebut berupa retak, lubang, dan alur yang mengganggu kenyamanan serta",
            "keselamatan pengguna jalan. Penelitian ini bertujuan menilai kondisi perkerasan",
            "dengan metode Pavement Condition Index dan menentukan jenis penanganan yang tepat.",
            "Hasil penelitian menunjukkan bahwa kondisi jalan termasuk kategori sedang dengan",
            "nilai rata-rata 58 sehingga diperlukan pemeliharaan berkala.",
        ]
        rows = [
            (284.5, 45.0, 353.3, 57.5, "RINGKASAN"),
            para(
                119.2,
                64.2,
                518.7,
                "Ahmad Nur\u2019i Saputra, 123 4567 8 901, Program Studi Teknik Sipil, Fakultas Teknik",
                12.5,
            ),
            para(
                119.2,
                77.2,
                518.6,
                "Universitas Contoh, Evaluasi Kondisi Perkerasan Jalan Menggunakan Metode",
                12.5,
            ),
            para(
                119.2,
                90.2,
                518.9,
                "Pavement Condition Index Pada Ruas Jalan Contoh Kabupaten Contoh: Ir. H.",
                12.5,
            ),
            para(119.2, 103.1, 190.0, "Sutrisno, M.T.", 12.5),
        ]
        x1s = [518.7, 518.5, 518.8, 518.5, 518.6, 518.6, 330.0]
        rows += [
            para(119.2, 154.1 + 19.4 * i, x1, text, 12.5)
            for i, (x1, text) in enumerate(zip(x1s, body))
        ]
        rows += [
            para(
                119.2,
                154.1 + 19.4 * 7,
                438.5,
                "Kata kunci : Perkerasan Lentur, Pavement Condition Index, Pemeliharaan Jalan",
                12.5,
            ),
            para(300.0, 760.0, 312.0, "xii", 12.5),
        ]
        pages = abstract_pages([rows], 612, 792)
        assert extract_abstract_id(pages, set()) == (" ".join(body), [])

    def test_abstract_stacked_with_english():
        indonesian = [
            "Penelitian ini mengkaji pengaruh kadar air terhadap kuat tekan beton",
            "yang dibuat dengan agregat daur ulang dari limbah konstruksi di kota.",
        ]
        english = [
            "This research studies the effect of water content on the compressive",
            "strength of concrete made with recycled aggregate from the city.",
        ]
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRAK"),
                    para(100, 100, 500, indonesian[0]),
                    para(100, 118, 420, indonesian[1]),
                    para(270, 300, 330, "ABSTRACT"),
                    para(100, 340, 500, english[0]),
                    para(100, 358, 420, english[1]),
                ]
            ]
        )
        assert extract_abstract_id(pages, set()) == (" ".join(indonesian), [])

    def test_abstract_knuth_plass_paragraphs():
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRAK"),
                    para(
                        100,
                        100,
                        500,
                        "Kajian ini membahas sistem drainase di kawasan permukiman",
                    ),
                    para(
                        100, 118, 420, "padat yang sering tergenang setiap musim hujan."
                    ),
                    para(
                        100,
                        136,
                        200,
                        first_word(100, 82, 200, "Penelitian dilakukan."),
                    ),
                    para(
                        100,
                        154,
                        500,
                        first_word(
                            100,
                            45,
                            500,
                            "Metode survei lapangan digunakan untuk mengukur dimensi saluran",
                        ),
                    ),
                    para(100, 172, 300, "dan kapasitas debit di lokasi studi."),
                ]
            ]
        )
        expected = (
            "Kajian ini membahas sistem drainase di kawasan permukiman padat yang "
            "sering tergenang setiap musim hujan. Penelitian dilakukan.\n\n"
            "Metode survei lapangan digunakan untuk mengukur dimensi saluran dan "
            "kapasitas debit di lokasi studi."
        )
        result = extract_abstract_id(pages, set())
        assert result == (expected, []), result

    def test_abstract_skips_approval_page():
        body = "Penelitian ini menilai kinerja saluran drainase di kawasan kampus."
        pages = abstract_pages(
            [
                [
                    para(240, 70, 380, "HALAMAN PENGESAHAN"),
                    para(270, 92, 345, "ABSTRAK"),
                    para(90, 126, 540, "EVALUASI SISTEM DRAINASE DI KAWASAN KAMPUS"),
                    para(270, 334, 350, "Disusun Oleh :"),
                    para(260, 354, 360, "Budi Santoso"),
                ],
                [para(270, 60, 330, "ABSTRAK"), para(100, 100, 480, body)],
            ]
        )
        assert extract_abstract_id(pages, set()) == (body, [])

    def test_abstract_spans_two_pages():
        first = [
            "Banjir tahunan di daerah aliran sungai kecil menimbulkan kerugian yang",
            "besar bagi warga sehingga diperlukan kajian kapasitas tampungan dengan",
        ]
        second = [
            "menggunakan data curah hujan harian selama sepuluh tahun terakhir.",
        ]
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRAK"),
                    para(100, 600, 500, first[0]),
                    para(100, 618, 499, first[1]),
                ],
                [
                    para(100, 80, 450, second[0]),
                    para(100, 120, 400, "Kata Kunci : Banjir, Tampungan, Curah Hujan"),
                ],
            ],
            start_page=10,
        )
        assert extract_abstract_id(pages, set()) == (" ".join(first + second), [])

    def test_abstract_keeps_line_end_dashes():
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRAK"),
                    para(
                        100,
                        100,
                        500,
                        "Penelitian ini memodelkan jaringan drainase dengan EPA SWMM\u2013",
                    ),
                    para(
                        100,
                        118,
                        500,
                        "Based dan analisis profil muka air sungai menggunakan HEC-",
                    ),
                    para(100, 136, 300, "RAS di kawasan hilir kota."),
                ]
            ]
        )
        expected = (
            "Penelitian ini memodelkan jaringan drainase dengan EPA SWMM\u2013Based dan "
            "analisis profil muka air sungai menggunakan HEC-RAS di kawasan hilir kota."
        )
        assert extract_abstract_id(pages, set()) == (expected, [])

    def test_abstract_keeps_prose_lead_paragraph():
        lead = [
            "Penelitian ini bertujuan menganalisis kinerja simpang bersinyal pada jalan",
            "contoh di sekitar kampus Universitas Contoh yang padat pada jam sibuk.",
        ]
        second = [
            "Hasil analisis menunjukkan derajat kejenuhan simpang telah melampaui",
            "batas sehingga diperlukan pengaturan ulang waktu siklus lampu lalu lintas.",
        ]
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRAK"),
                    para(100, 100, 500, lead[0]),
                    para(100, 118, 400, lead[1]),
                    para(130, 136, 500, second[0]),
                    para(100, 154, 380, second[1]),
                ]
            ]
        )
        result = extract_abstract_id(
            pages,
            set(),
            "Analisis Kinerja Simpang Bersinyal Jalan Contoh",
            "Budi Santoso",
        )
        expected = " ".join(lead) + "\n\n" + " ".join(second)
        assert result == (expected, []), result

    def test_abstract_english_heading_fallback():
        body = [
            "Penelitian ini menguji kekuatan sambungan baut pada rangka atap baja ringan",
            "yang dipasang di gedung sekolah dengan beban angin dari arah samping.",
        ]
        pages = abstract_pages(
            [
                [
                    para(270, 60, 330, "ABSTRACT"),
                    para(100, 100, 500, body[0]),
                    para(100, 118, 420, body[1]),
                ]
            ]
        )
        result = extract_abstract_id(pages, set())
        assert result == (" ".join(body), ["abstract_heading_fallback"]), result

    def test_abstract_not_found():
        pages = abstract_pages([[para(100, 100, 400, "KATA PENGANTAR")]])
        assert extract_abstract_id(pages, set()) == ("", ["abstract_not_found"])

    def test_front_end_page():
        assert front_end_page({"first_chapter": [(55, 60)]}, 200) == 40
        assert front_end_page({"first_chapter": [(22, 26)]}, 200) == 21
        assert front_end_page({"first_chapter": [(1, 5)]}, 200) == 1
        assert front_end_page({"first_chapter": []}, 200) == 25
        assert front_end_page({"first_chapter": []}, 12) == 12

    test_front_end_page()
    test_abstract_strips_preamble_without_supervisor_label()
    test_abstract_stacked_with_english()
    test_abstract_knuth_plass_paragraphs()
    test_abstract_skips_approval_page()
    test_abstract_spans_two_pages()
    test_abstract_keeps_line_end_dashes()
    test_abstract_keeps_prose_lead_paragraph()
    test_abstract_english_heading_fallback()
    test_abstract_not_found()
    test_author_cover_cross_checked()
    test_author_adopts_secondary_spelling()
    test_author_centered_nim_fallback()
    test_author_identity_page_ignores_supervisor()
    test_author_approval_page_stops_at_typo()
    test_author_not_found()
    test_clean_author_name()
    test_format_author_dspace()
    test_join_soft_hyphen()
    test_title_standard_cover()
    test_title_keeps_institution_phrase()
    test_title_after_leading_doc_type()
    test_title_stale_cover_mismatch()
    test_title_stale_cover_match()
    test_wrapped_title_line_starting_with_oleh()
    test_title_not_found()
    test_title_starting_with_heading_word()
    test_title_preface_is_not_cover()
    test_clean_text()
    test_noncharacters_do_not_break_parsing()
    test_parse_bbox_layout()
    test_namespace_and_start_page()
    test_running_footer_exempts_first_pages()
    test_footer_on_two_pages_is_kept()
    print("metadata selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
