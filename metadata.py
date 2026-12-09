"""Front-matter geometry parser: pdftotext bbox-layout XML to visual rows."""

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).parent))

from splitter import BIDI, TIMEOUT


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


def _fixture_xml(pages) -> str:
    """Build bbox-layout XML from [(width, height, [(x0, y0, x1, y1, text), ...]), ...]."""
    out = ["<html><body><doc>"]
    for width, height, rows in pages:
        out.append(f'<page width="{width}" height="{height}"><flow>')
        for x0, y0, x1, y1, text in rows:
            words = text.split(" ")
            total = sum(len(w) for w in words) + len(words) - 1
            attrs = f'xMin="{x0}" yMin="{y0}" xMax="{x1}" yMax="{y1}"'
            out.append(f"<block {attrs}><line {attrs}>")
            pos = 0
            for word in words:
                wx0 = x0 + (x1 - x0) * pos / total
                wx1 = x0 + (x1 - x0) * (pos + len(word)) / total
                out.append(
                    f'<word xMin="{wx0}" yMin="{y0}" xMax="{wx1}" yMax="{y1}">'
                    f"{escape(word)}</word>"
                )
                pos += len(word) + 1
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
