#!/usr/bin/env python3
"""Local web front end for splitter, for library staff on the LAN.

    python3 server.py
    python3 server.py --host 192.168.1.10 --port 8787
    python3 server.py --host 0.0.0.0

Stdlib only. Requires poppler-utils and qpdf.

Not hardened for the public internet: there is no authentication, and pdftotext
and qpdf parse untrusted files. Keep it on the library network, behind whatever
reverse proxy already serves the intranet.
"""

import argparse
import html
import shutil
import sys
import tempfile
import threading
import uuid
from collections import OrderedDict
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent))
from splitter import SCANNED_WARNING  # noqa: E402
from splitter import (
    LABELS,
    emit_public_pdf,
    find_headings,
    propose_ranges,
    read_pages,
    scanned_pages,
)

MAX_UPLOAD = 150 * 1024 * 1024
KEEP_RESULTS = 40

SECTIONS = ", ".join(LABELS.values())

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Thesis Non-Fulltext Splitter</title>
<script>document.documentElement.className = "js";</script>
<style>
  :root {{
    color-scheme: light dark;
    --ink: #1b2333; --muted: #566074; --paper: #f3f5f7; --sheet: #fff;
    --rule: #d5dbe3; --kept: #1f7a5c; --kept-ink: #fff; --kept-hover: #17604a;
    --hatch: #c3cad5; --hatch-bg: #e9edf2; --foil: #8a6516; --foil-bg: #fbf3e0;
    --error: #a3282c; --error-bg: #fbeaea;
    --serif: Charter, "Bitstream Charter", "Sitka Text", Cambria, "Noto Serif", serif;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --ink: #e6eaf0; --muted: #a3acbb; --paper: #12161d; --sheet: #1a202a;
      --rule: #2e3644; --kept: #4cc59a; --kept-ink: #0c1a14; --kept-hover: #6fd6b0;
      --hatch: #4a5363; --hatch-bg: #232a35; --foil: #e0bd63; --foil-bg: #2a2416;
      --error: #f08a8d; --error-bg: #2d1b1d;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 3rem 1.25rem 4rem; background: var(--paper);
          color: var(--ink); font: 1rem/1.55 system-ui, sans-serif; }}
  main {{ max-width: 44rem; margin: 0 auto; }}
  h1, h2 {{ font-family: var(--serif); font-weight: 600; line-height: 1.2; }}
  h1 {{ font-size: 1.75rem; margin: 0 0 .5rem; }}
  h2 {{ font-size: 1.3rem; margin: 0 0 .35rem; overflow-wrap: anywhere; }}
  .lede {{ max-width: 36rem; margin: 0 0 2rem; color: var(--muted); }}
  a {{ color: inherit; text-underline-offset: .2em; }}
  :focus-visible {{ outline: 3px solid var(--kept); outline-offset: 3px; }}

  .drop {{ position: relative; display: block; padding: 2.25rem 1.5rem;
           border: 2px dashed var(--rule); border-radius: .75rem;
           background: var(--sheet); transition: border-color .15s, background .15s; }}
  .drop strong {{ display: block; font-size: 1.1rem; }}
  .drop .hint {{ display: block; color: var(--muted); }}
  .drop .chosen {{ display: none; margin-top: .75rem; color: var(--muted);
                   overflow-wrap: anywhere; }}
  .drop.ready .chosen {{ color: var(--ink); font-weight: 600; }}
  .drop input {{ margin-top: 1rem; max-width: 100%; }}
  .js .drop {{ cursor: pointer; }}
  .js .drop input {{ position: absolute; inset: 0; width: 100%; height: 100%;
                     margin: 0; opacity: 0; cursor: pointer; }}
  .js .drop .chosen {{ display: block; }}
  .drop:hover, .drop.over {{ border-color: var(--kept); }}
  .drop.ready {{ border-style: solid; border-color: var(--kept); }}
  .drop:focus-within {{ outline: 3px solid var(--kept); outline-offset: 3px; }}

  .actions {{ display: flex; flex-wrap: wrap; align-items: center;
              gap: .75rem 1.25rem; margin-top: 1.25rem; }}
  button, .btn {{ display: inline-block; padding: .7rem 1.3rem; border: 0;
                  border-radius: .5rem; background: var(--kept); color: var(--kept-ink);
                  font: inherit; font-weight: 600; text-decoration: none;
                  cursor: pointer; }}
  button:hover, .btn:hover {{ background: var(--kept-hover); }}
  button[disabled] {{ opacity: .65; cursor: progress; }}
  .status {{ display: flex; align-items: center; gap: .6rem; margin: 0;
             color: var(--muted); }}
  .status[hidden] {{ display: none; }}
  .spinner {{ flex: none; width: 1.1rem; height: 1.1rem; border-radius: 50%;
              border: 3px solid var(--rule); border-top-color: var(--kept);
              animation: spin .8s linear infinite; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}

  .error {{ margin: 0 0 1.25rem; padding: .85rem 1rem; border-radius: .5rem;
            background: var(--error-bg); color: var(--error); font-weight: 600; }}
  .warn {{ margin: 1rem 0; padding: .85rem 1rem; border-left: 4px solid var(--foil);
           background: var(--foil-bg); }}

  .sheet {{ padding: 1.75rem; border: 1px solid var(--rule); border-radius: .75rem;
            background: var(--sheet); }}
  .summary {{ margin: 0 0 1.5rem; color: var(--muted); }}
  .summary strong {{ color: var(--ink); }}

  .map {{ display: flex; gap: 2px; height: 3rem; }}
  .seg {{ flex-basis: 0; min-width: 4px; border-radius: 3px; }}
  .seg.kept {{ background: var(--kept); }}
  .seg.private {{ background: var(--hatch-bg) repeating-linear-gradient(
                    135deg, var(--hatch) 0 2px, transparent 2px 7px); }}
  .seg.middle {{ display: flex; align-items: center; justify-content: center;
                 overflow: hidden; padding: 0 .5rem; color: var(--muted);
                 font-size: .85rem; white-space: nowrap; }}
  .seg.middle span {{ padding: .1rem .45rem; border-radius: .25rem;
                      background: var(--sheet); overflow: hidden;
                      text-overflow: ellipsis; }}
  .axis {{ display: flex; justify-content: space-between; margin-top: .35rem;
           color: var(--muted); font-size: .85rem; font-variant-numeric: tabular-nums; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: .4rem 1.25rem; margin: .75rem 0 0;
             padding: 0; list-style: none; font-size: .9rem; }}
  .legend li {{ display: flex; align-items: center; gap: .45rem; }}
  .legend .seg {{ flex: none; width: 1.4rem; height: .9rem; }}

  table {{ width: 100%; margin: 1.75rem 0 0; border-collapse: collapse; }}
  th, td {{ padding: .65rem .5rem; border-bottom: 1px solid var(--rule);
            text-align: left; vertical-align: top; }}
  thead th {{ padding-top: 0; color: var(--muted); font-size: .9rem; font-weight: 500; }}
  td {{ font-variant-numeric: tabular-nums; }}
  td.count {{ color: var(--muted); text-align: right; }}
  thead th.count {{ text-align: right; }}
  .missing {{ color: var(--error); font-weight: 600; }}
  .estimated {{ display: inline-block; margin-left: .6rem; color: var(--foil);
                font-size: .85rem; }}

  .check {{ margin: 1.5rem 0 0; padding: .85rem 1rem; border-left: 4px solid var(--foil);
            background: var(--foil-bg); }}
  .check strong {{ display: block; }}

  @media (max-width: 30rem) {{
    body {{ padding-top: 2rem; }}
    .sheet {{ padding: 1.25rem; }}
    .seg.middle span {{ display: none; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    .spinner {{ animation: none; }}
    .drop {{ transition: none; }}
  }}
</style>
</head>
<body>
<main>
<h1>Thesis Non-Fulltext Splitter</h1>
<p class="lede">Upload a full-text thesis. The public PDF keeps five sections: {sections}. Every other page stays private.</p>
{body}
</main>
</body>
</html>
"""

FORM = (
    f"""<form method="post" action="/inspect" enctype="multipart/form-data">
  <label class="drop" for="file">
    <strong>Choose the full-text PDF</strong>
    <span class="hint">or drop it here. PDF only, up to {MAX_UPLOAD // (1024 * 1024)} MB.</span>
    <span class="chosen" id="chosen">No file chosen</span>
    <input id="file" name="file" type="file" accept="application/pdf" required>
  </label>
  <div class="actions">
    <button type="submit">Inspect file</button>
    <p id="status" class="status" hidden aria-live="polite">
      <span class="spinner" aria-hidden="true"></span>
      Inspecting. A long thesis can take up to a minute.
    </p>
  </div>
</form>
"""
    """<script>
  var form = document.querySelector("form");
  var input = form.querySelector("#file");
  var drop = form.querySelector(".drop");
  input.addEventListener("change", function () {
    var file = input.files[0];
    form.querySelector("#chosen").textContent = file ? file.name : "No file chosen";
    drop.classList.toggle("ready", Boolean(file));
  });
  ["dragenter", "dragover"].forEach(function (type) {
    input.addEventListener(type, function () { drop.classList.add("over"); });
  });
  ["dragleave", "drop"].forEach(function (type) {
    input.addEventListener(type, function () { drop.classList.remove("over"); });
  });
  form.addEventListener("submit", function () {
    var button = form.querySelector("button");
    button.disabled = true;
    button.textContent = "Inspecting\\u2026";
    form.querySelector("#status").hidden = false;
  });
</script>
"""
)


def render(body):
    return PAGE.format(body=body, sections=SECTIONS).encode()


def form_page(message=""):
    extra = (
        f'<p class="error" role="alert">{html.escape(message)}</p>' if message else ""
    )
    return render(extra + FORM)


def page_map(ranges, total):
    spans = sorted(
        (span, label) for key, label in LABELS.items() if (span := ranges[key])
    )
    first_chapter, last_chapter = ranges["first_chapter"], ranges["last_chapter"]
    middle = (
        (first_chapter[1] + 1, last_chapter[0] - 1)
        if first_chapter and last_chapter
        else None
    )

    segments, cursor = [], 1
    for (first, last), label in spans:
        if first > cursor:
            segments.append(("private", cursor, first - 1, None))
        segments.append(("kept", first, last, label))
        cursor = max(cursor, last + 1)
    if cursor <= total:
        segments.append(("private", cursor, total, None))

    parts = []
    for kind, first, last, label in segments:
        pages = last - first + 1
        if kind == "kept":
            title = f"{label}, pages {first}–{last}"
            inner, extra = "", ""
        elif (first, last) == middle:
            title = f"Middle chapters, pages {first}–{last}, private"
            inner, extra = "<span>Middle chapters, private</span>", " middle"
        else:
            title = f"Pages {first}–{last}, private"
            inner, extra = "", ""
        parts.append(
            f'<span class="seg {kind}{extra}" style="flex-grow:{pages}" '
            f'title="{title}">{inner}</span>'
        )

    described = ", ".join(f"{label} {a}–{b}" for (a, b), label in spans)
    return (
        f'<div class="map" role="img" aria-label="Public pages: {described}. '
        f'All other pages are private.">{"".join(parts)}</div>'
        f'<div class="axis" aria-hidden="true"><span>Page 1</span>'
        f"<span>Page {total}</span></div>"
        f'<ul class="legend" aria-hidden="true">'
        f'<li><span class="seg kept"></span>In the public PDF</li>'
        f'<li><span class="seg private"></span>Stays private</li></ul>'
    )


def result_page(name, total, ranges, guessed, token, blank):
    rows = []
    for key, label in LABELS.items():
        span = ranges[key]
        if span:
            pages = span[1] - span[0] + 1
            note = (
                '<span class="estimated">Estimated, no heading found</span>'
                if key in guessed
                else ""
            )
            cells = (
                f"<td>{span[0]}–{span[1]}{note}</td>"
                f"<td class='count'>{pages} {'page' if pages == 1 else 'pages'}</td>"
            )
        else:
            cells = (
                "<td class='missing'>Not found</td>"
                "<td class='count'>Set by hand</td>"
            )
        rows.append(f"<tr><th scope='row'>{label}</th>{cells}</tr>")

    warn = ""
    if blank:
        warn = (
            '<p class="warn" role="alert">'
            + html.escape(SCANNED_WARNING.format(n=blank))
            + "</p>"
        )

    spans = [span for span in ranges.values() if span]
    kept = sum(last - first + 1 for first, last in spans)
    if kept:
        summary = f"The public PDF keeps <strong>{kept}</strong> of {total} pages."
    else:
        summary = f"No public section was found in {total} pages."

    actions = '<a href="/">Inspect another file</a>'
    if token:
        actions = (
            f'<a class="btn" href="/download/{token}">Download public PDF</a>' + actions
        )

    check = ""
    if kept:
        check = (
            '<p class="check"><strong>Check every range before you upload.</strong> '
            "Compare each range with the full text. Take extra care when the "
            "last chapter also holds the discussion.</p>"
        )

    return render(
        f'<section class="sheet">'
        f'<h2 dir="auto">{html.escape(name)}</h2>'
        f'<p class="summary">{summary}</p>'
        f"{warn}"
        f"{page_map(ranges, total) if kept else ''}"
        f"<table><thead><tr><th scope='col'>Section</th>"
        f"<th scope='col'>PDF pages</th><th scope='col' class='count'>Length</th>"
        f"</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
        f"{check}"
        f'<div class="actions">{actions}</div>'
        f"</section>"
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "ThesisSplitter/1.0"
    results: OrderedDict[str, tuple[Path, str]] = OrderedDict()
    results_lock = threading.Lock()
    workdir: Path

    def reply(self, status, payload, ctype="text/html; charset=utf-8", filename=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        if filename:
            plain = "".join(
                c for c in filename if " " <= c <= "~" and c not in '"\\'
            ).strip()
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{plain or "output.pdf"}"; '
                f"filename*=UTF-8''{quote(filename)}",
            )
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, form_page())
        elif self.path.startswith("/download/"):
            with self.results_lock:
                entry = self.results.get(self.path[len("/download/") :])
            if not entry:
                self.reply(
                    404, form_page("Result file has expired. Please upload again.")
                )
                return
            path, name = entry
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                self.reply(
                    404, form_page("Result file has expired. Please upload again.")
                )
                return
            self.reply(200, data, "application/pdf", name)
        else:
            self.reply(404, form_page("Page not found."))

    def do_POST(self):
        if self.path != "/inspect":
            self.reply(404, form_page("Page not found."))
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self.reply(400, form_page("No file uploaded. Please choose a PDF file."))
            return
        if length > MAX_UPLOAD:
            self.reply(
                413,
                form_page(
                    f"File exceeds the {MAX_UPLOAD // (1024 * 1024)} MB limit. "
                    "Please compress it and upload again."
                ),
            )
            return

        name, blob = self.read_upload(length)
        if not blob:
            self.reply(400, form_page("No file uploaded. Please choose a PDF file."))
            return

        upload = self.workdir / f"{uuid.uuid4().hex}.pdf"
        upload.write_bytes(blob)
        try:
            self.run_detection(name, upload)
        except Exception as exc:
            self.log_message("detection failed: %s", exc)
            self.reply(
                400,
                form_page(
                    "Unable to read file. Make sure it is a valid, unlocked PDF."
                ),
            )
        finally:
            upload.unlink(missing_ok=True)
            upload.with_name(upload.stem + "_NONFULLTEXT.pdf").unlink(missing_ok=True)

    def read_upload(self, length):
        ctype = self.headers.get("Content-Type", "")
        raw = self.rfile.read(length)
        msg = BytesParser(policy=email_policy).parsebytes(
            b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw
        )
        for part in msg.iter_parts():
            filename = part.get_filename()
            payload = part.get_payload(decode=True)
            if filename and isinstance(payload, bytes):
                return filename, payload
        return None, None

    def run_detection(self, name, upload):
        pages = read_pages(upload)
        total = len(pages)
        blank = scanned_pages(pages)

        if sum(len(p.strip()) for p in pages) == 0:
            self.reply(
                200,
                result_page(name, total, {k: None for k in LABELS}, set(), None, total),
            )
            return

        ranges, guessed = propose_ranges(pages, find_headings(pages))
        token = None
        if any(ranges.values()):
            out, _ = emit_public_pdf(upload, ranges, total)
            keep = self.workdir / f"{uuid.uuid4().hex}.pdf"
            out.replace(keep)
            token = keep.stem
            with self.results_lock:
                self.results[token] = (keep, f"{Path(name).stem}_NONFULLTEXT.pdf")
                while len(self.results) > KEEP_RESULTS:
                    _, (old, _) = self.results.popitem(last=False)
                    old.unlink(missing_ok=True)

        self.reply(200, result_page(name, total, ranges, guessed, token, blank))

    def log_message(self, format, *args):  # noqa: A002
        sys.stderr.write(f"{self.address_string()} {format % args}\n")


def main(argv):
    parser = argparse.ArgumentParser(
        description="Web front end for thesis section detection.",
        epilog="Binding to a LAN address exposes the tool to that network. "
        "There is no authentication.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind. Use the server's LAN address (192.168.x.y) to "
        "reach it from other machines, or 0.0.0.0 for every interface. "
        "Default: %(default)s, reachable only from the server itself",
    )
    parser.add_argument(
        "--port", type=int, default=8787, help="TCP port. Default: %(default)s"
    )
    args = parser.parse_args(argv)

    for tool in ("pdftotext", "qpdf"):
        if not shutil.which(tool):
            print(f"{tool} not found. Please install it first.", file=sys.stderr)
            return 1

    with tempfile.TemporaryDirectory(prefix="thesis-splitter-") as tmp:
        Handler.workdir = Path(tmp)
        server = ThreadingHTTPServer((args.host, args.port), Handler)
        print(f"http://{args.host}:{args.port}  (Ctrl-C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
