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
KEEP_RESULTS = 40  # bounds disk use on a long-running server

# Read off LABELS rather than typed out again. The section list has changed
# three times, and every time the lede was the piece left saying the old thing.
SECTIONS = ", ".join(LABELS.values())

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Thesis Non-Fulltext Splitter</title>
<style>
  :root {{ color-scheme: light dark; --brand: #238066; --bg: #fff; --fg: #17211d;
           --line: #d7e0dc; --soft: #f4f7f6; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --brand: #34c79a; --bg: #121615; --fg: #e8efec;
             --line: #2b3733; --soft: #1a201e; }}
  }}
  body {{ margin: 0; padding: 2rem 1rem; background: var(--bg); color: var(--fg);
          font: 16px/1.6 system-ui, sans-serif; }}
  main {{ max-width: 46rem; margin: 0 auto; }}
  h1 {{ font-size: 1.4rem; margin: 0 0 .25rem; }}
  p.lede {{ margin: 0 0 2rem; opacity: .8; }}
  form, section {{ border: 1px solid var(--line); border-radius: .5rem;
                   padding: 1.25rem; background: var(--soft); }}
  label {{ display: block; font-weight: 600; margin-bottom: .5rem; }}
  input[type=file] {{ width: 100%; margin-bottom: 1rem; }}
  button, a.btn {{ display: inline-block; background: var(--brand); color: #fff;
                   border: 0; border-radius: .375rem; padding: .6rem 1.1rem;
                   font: inherit; font-weight: 600; cursor: pointer;
                   text-decoration: none; }}
  @media (prefers-color-scheme: dark) {{ button, a.btn {{ color: #0b0f0e; }} }}
  button:hover, a.btn:hover {{ background: #1b6650; }}
  @media (prefers-color-scheme: dark) {{
    button:hover, a.btn:hover {{ background: #238066; color: #fff; }}
  }}
  :focus-visible {{ outline: 3px solid var(--brand); outline-offset: 2px; }}
  table {{ border-collapse: collapse; width: 100%; margin: 1rem 0; }}
  th, td {{ text-align: left; padding: .5rem .6rem;
            border-bottom: 1px solid var(--line); }}
  td.num {{ font-variant-numeric: tabular-nums; }}
  .warn {{ color: #a13c2f; font-weight: 600; }}
  @media (prefers-color-scheme: dark) {{ .warn {{ color: #f0a08f; }} }}
  .status {{ display: flex; align-items: center; gap: .6rem;
             margin: 1rem 0 0; opacity: .85; }}
  .status[hidden] {{ display: none; }}
  .spinner {{ flex: none; width: 1.1rem; height: 1.1rem; border-radius: 50%;
              border: 3px solid var(--line); border-top-color: var(--brand);
              animation: spin .8s linear infinite; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  @media (prefers-reduced-motion: reduce) {{ .spinner {{ animation: none; }} }}
  button[disabled] {{ opacity: .6; cursor: progress; }}
</style>
</head>
<body>
<main>
<h1>Thesis Non-Fulltext Splitter</h1>
<p class="lede">Scans for {sections}, then combines them into a single non-fulltext PDF.</p>
{body}
</main>
</body>
</html>
"""

# Without JavaScript the form still posts exactly as before. The script only adds
# the busy state and blocks a second submit while the first is running.
FORM = """<form method="post" action="/inspect" enctype="multipart/form-data">
  <label for="file">Full-text PDF file</label>
  <input id="file" name="file" type="file" accept="application/pdf" required>
  <button type="submit">Inspect</button>
  <p id="status" class="status" hidden aria-live="polite">
    <span class="spinner" aria-hidden="true"></span>
    Inspecting file. Large theses may take up to a minute.
  </p>
</form>
<script>
  var form = document.querySelector("form");
  form.addEventListener("submit", function () {
    var button = form.querySelector("button");
    button.disabled = true;
    button.textContent = "Inspecting\\u2026";
    form.querySelector("#status").hidden = false;
  });
</script>
"""


def render(body):
    return PAGE.format(body=body, sections=SECTIONS).encode()


def form_page(message=""):
    extra = (
        f'<p class="warn" role="alert">{html.escape(message)}</p>' if message else ""
    )
    return render(FORM + extra)


def result_page(name, total, ranges, guessed, token, blank):
    rows = []
    for key, label in LABELS.items():
        span = ranges[key]
        if span:
            note = " (estimated, no section heading)" if key in guessed else ""
            cell = f"{span[0]}–{span[1]}{note}"
        else:
            cell = "not found, fill manually"
        rows.append(
            f"<tr><th scope='row'>{label}</th><td class='num'>{html.escape(cell)}</td></tr>"
        )

    warn = ""
    if blank:
        warn = (
            '<p class="warn" role="alert">'
            + html.escape(SCANNED_WARNING.format(n=blank))
            + "</p>"
        )

    public = ""
    if token:
        public = (
            f'<p><a class="btn" href="/download/{token}">Download non-fulltext PDF</a></p>'
            '<p class="warn" role="alert"><strong>Please verify!</strong><br>'
            "This detection is automatic and may be inaccurate.</p>"
        )

    spans = [span for span in ranges.values() if span]
    kept = sum(last - first + 1 for first, last in spans)
    counts = f"From <strong>{total}</strong> pages"
    if kept:
        counts += f" to <strong>{kept}</strong> pages."

    return render(
        f"<section>"
        f"<h2>{html.escape(name)}</h2>"
        f"<p>{counts}</p>"
        f"{warn}"
        f"<table><thead><tr><th scope='col'>Section</th>"
        f"<th scope='col'>PDF Pages</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
        f"{public}"
        f'<p><a href="/">Inspect another file</a></p>'
        f"</section>"
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "ThesisSplitter/1.0"
    results: OrderedDict[str, tuple[Path, str]] = OrderedDict()
    results_lock = threading.Lock()
    workdir: Path  # set by main() before the server starts

    def reply(self, status, payload, ctype="text/html; charset=utf-8", filename=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        if filename:
            # An Arabic-titled thesis arrives with an Arabic filename, and
            # http.server encodes headers as latin-1, so sending the name raw
            # raises mid-response and the download dies with no error page.
            # RFC 6266: filename* carries the real name, filename is the
            # fallback for anything that does not read it.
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

        # Never build a path from the browser-supplied name.
        upload = self.workdir / f"{uuid.uuid4().hex}.pdf"
        upload.write_bytes(blob)
        try:
            self.run_detection(name, upload)
        except Exception as exc:  # pdftotext or qpdf refused the file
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
            # A nested multipart returns a Message here, not bytes. Treating that
            # as "no file" lets do_POST answer 400 instead of failing on write.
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
            out, _ = emit_public_pdf(upload, ranges)
            keep = self.workdir / f"{uuid.uuid4().hex}.pdf"
            out.replace(keep)
            token = keep.stem
            with self.results_lock:
                self.results[token] = (keep, f"{Path(name).stem}_NONFULLTEXT.pdf")
                while len(self.results) > KEEP_RESULTS:
                    _, (old, _) = self.results.popitem(last=False)
                    old.unlink(missing_ok=True)

        self.reply(200, result_page(name, total, ranges, guessed, token, blank))

    def log_message(self, format, *args):  # noqa: A002 — name fixed by the base class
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
