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
import http.client
import json
import os
import re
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
from urllib.parse import parse_qs, quote, urlsplit

sys.path.insert(0, str(Path(__file__).parent))
from metadata import extract_metadata  # noqa: E402
from splitter import find_headings  # noqa: E402
from splitter import (
    LABELS,
    WATERMARK_ENV,
    WATERMARK_PATH_ENV,
    emit_fulltext_pdf,
    emit_public_pdf,
    emit_subset_pdf,
    page_sizes_from_json,
    preload_watermark,
    propose_ranges,
    read_objects,
    read_pages,
    resolve_watermark,
    run_qpdf,
    scanned_pages,
    subset_spec,
)

MAX_UPLOAD = 150 * 1024 * 1024
KEEP_RESULTS = 40
KEEP_BYTES = 256 * 1024 * 1024

UI_LABELS = {
    "front_matter": "Halaman Awal",
    "first_chapter": "Bab Pertama",
    "last_chapter": "Bab Terakhir",
    "bibliography": "Daftar Pustaka",
}

UI_SCANNED_WARNING = (
    "Ada {n} halaman yang mungkin hasil scan (gambar). "
    "Bagian di halaman tersebut tidak terdeteksi."
)

UI_META_NOTES = {
    "title_not_found": "Judul tidak ditemukan. Isi judul secara manual.",
    "cover_scanned_fallback": (
        "Sampul berupa gambar. Sistem mengambil judul dan nama penulis dari halaman lain. "
        "Periksa keduanya."
    ),
    "cover_fallback_mismatch": (
        "Judul di sampul berbeda dari judul di halaman lain. Periksa judul."
    ),
    "author_not_found": "Nama penulis tidak ditemukan. Isi nama penulis secara manual.",
    "author_mononym": "Nama penulis hanya satu kata. Periksa urutan namanya.",
    "author_review_particle": (
        "Nama penulis memuat bin atau binti. Periksa nama belakang dan nama depan."
    ),
    "author_review_initial": (
        "Nama penulis memuat inisial. Periksa nama belakang dan nama depan."
    ),
    "abstract_not_found": (
        "Abstrak bahasa Indonesia tidak ditemukan. Isi abstrak secara manual."
    ),
    "abstract_heading_fallback": (
        "Sistem mengambil abstrak dari bagian berjudul ABSTRACT. "
        "Periksa bahasa, awal, dan akhir abstrak."
    ),
}
UI_META_NOTE_DEFAULT = "Periksa kembali draf ini."

META_FIELDS = (
    ("meta-title", "Judul", "", "title", "textarea", 3, "Salin judul"),
    (
        "meta-author",
        "Penulis",
        "Nama belakang, Nama depan",
        "author",
        "input",
        0,
        "Salin penulis",
    ),
    (
        "meta-abstract",
        "Abstrak (ID)",
        "",
        "abstract_id",
        "textarea",
        9,
        "Salin abstrak",
    ),
)


def join_indonesian(items):
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    if len(items) == 2:
        return f"{items[0]} dan {items[1]}"
    return ", ".join(items[:-1]) + f", dan {items[-1]}"


SECTIONS = join_indonesian(UI_LABELS[key] for key in LABELS)

PAGE = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pemisah PDF Tugas Akhir</title>
<script>document.documentElement.className = "js";</script>
<style>
  :root {{
    color-scheme: light dark;
    --color-primary-50: #e6f4ed;
    --color-primary-100: #c2e3d0;
    --color-primary-200: #9ad1b1;
    --color-primary-300: #70be90;
    --color-primary-400: #4eae76;
    --color-primary-500: #2a9e5c;
    --color-primary-600: #1f8f51;
    --color-primary-700: #107c41;
    --color-primary-800: #0a6535;
    --color-primary-900: #054e28;
    --color-primary-950: #032d17;
    --color-primary: var(--color-primary-700);
    --font-sans: "Inter", ui-sans-serif, system-ui, -apple-system, sans-serif;

    --canvas: #f9fafb; --paper: #ffffff; --ink: #111827; --muted: #4b5563;
    --line: #e5e7eb; --drop-line: #6b7280;
    --keep: var(--color-primary); --keep-ink: #ffffff;
    --keep-hover: var(--color-primary-800); --keep-soft: var(--color-primary-50);
    --hatch: #9ca3af; --hatch-bg: #f3f4f6;
    --warn: #854d0e; --warn-bg: #fef9c3;
    --err: #b91c1c; --err-bg: #fef2f2;
  }}
  @media (prefers-color-scheme: dark) {{
    :root:not(.light) {{
      --canvas: #030712; --paper: #111827; --ink: #e5e7eb; --muted: #9ca3af;
      --line: #1f2937; --drop-line: #6b7280;
      --keep: var(--color-primary-400); --keep-ink: var(--color-primary-950);
      --keep-hover: var(--color-primary-300); --keep-soft: var(--color-primary-950);
      --hatch: #374151; --hatch-bg: #1f2937;
      --warn: #fde047; --warn-bg: #2a2008;
      --err: #fca5a5; --err-bg: #2d1215;
    }}
  }}
  html.dark {{
    color-scheme: dark;
    --canvas: #030712; --paper: #111827; --ink: #e5e7eb; --muted: #9ca3af;
    --line: #1f2937; --drop-line: #6b7280;
    --keep: var(--color-primary-400); --keep-ink: var(--color-primary-950);
    --keep-hover: var(--color-primary-300); --keep-soft: var(--color-primary-950);
    --hatch: #374151; --hatch-bg: #1f2937;
    --warn: #fde047; --warn-bg: #2a2008;
    --err: #fca5a5; --err-bg: #2d1215;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 2.25rem 1.25rem 3rem; background: var(--canvas);
          color: var(--ink); font: 1rem/1.5 var(--font-sans); }}
  main {{ max-width: 38rem; margin: 0 auto; }}
  h1, h2, h3 {{ font-family: var(--font-sans); font-weight: 700; line-height: 1.25;
                letter-spacing: -.015em; }}
  h1 {{ font-size: 1.65rem; margin: 0 0 .25rem; }}
  h2 {{ font-size: 1.25rem; margin: 0 0 .25rem; overflow-wrap: anywhere; }}
  h3 {{ font-size: 1.05rem; margin: 0 0 .25rem; }}
  .lede {{ margin: 0 0 1.25rem; color: var(--muted); }}
  a {{ color: inherit; text-underline-offset: .2em; }}
  :focus-visible {{ outline: 3px solid var(--keep); outline-offset: 3px; }}

  .sheet {{ padding: 1.5rem; border: 1px solid var(--line);
            border-top: 4px solid var(--keep); border-radius: .5rem;
            background: var(--paper); }}

  .drop {{ position: relative; display: flex; flex-direction: column;
           align-items: center; text-align: center; padding: 1.75rem 1.25rem;
           border: 2px dashed var(--drop-line); border-radius: .5rem;
           background: var(--paper); transition: border-color .15s, background .15s; }}
  .drop-icon {{ color: var(--muted); margin-bottom: .5rem; }}
  .drop strong {{ display: block; font-size: 1.05rem; }}
  .drop .hint {{ display: block; margin-top: .15rem; color: var(--muted);
                 font-size: .92rem; }}
  .drop .chosen {{ display: none; margin-top: .75rem; padding: .25rem .7rem;
                   border-radius: 999px; background: var(--canvas);
                   color: var(--muted); font-size: .9rem; overflow-wrap: anywhere; }}
  .drop.ready .drop-icon {{ color: var(--keep); }}
  .drop.ready .chosen {{ background: var(--paper); color: var(--ink);
                         font-weight: 600; border: 1px solid var(--line); }}
  .drop input {{ margin-top: 1rem; max-width: 100%; }}
  .js .drop {{ cursor: pointer; }}
  .js .drop input {{ position: absolute; inset: 0; width: 100%; height: 100%;
                     margin: 0; opacity: 0; cursor: pointer; }}
  .js .drop .chosen {{ display: inline-block; }}
  .drop:hover, .drop.over {{ border-color: var(--keep); }}
  .drop.ready {{ border-style: solid; border-color: var(--keep);
                 background: var(--keep-soft); }}
  .drop:focus-within {{ outline: 3px solid var(--keep); outline-offset: 3px; }}

  .actions {{ display: flex; flex-wrap: wrap; align-items: center;
              gap: .75rem 1.25rem; margin-top: 1.15rem; }}
  button, .btn {{ display: inline-block; padding: .75rem 1.4rem; border: 0;
                  border-radius: .45rem; background: var(--keep); color: var(--keep-ink);
                  font: inherit; font-weight: 600; text-decoration: none;
                  cursor: pointer; }}
  button:hover, .btn:hover {{ background: var(--keep-hover); }}
  button[disabled] {{ opacity: .65; cursor: progress; }}
  .alt {{ background: var(--paper); color: var(--keep); border: 1px solid var(--keep); }}
  .alt:hover {{ background: var(--keep-soft); }}
  .status {{ display: flex; align-items: center; gap: .6rem; margin: 0;
             color: var(--muted); font-size: .95rem; }}
  .status[hidden] {{ display: none; }}
  .spinner {{ flex: none; width: 1.1rem; height: 1.1rem; border-radius: 50%;
              border: 3px solid var(--line); border-top-color: var(--keep);
              animation: spin .8s linear infinite; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}

  .rules {{ display: grid; grid-template-columns: auto 1fr; gap: .4rem 1rem;
            margin: 1.25rem 0 0; padding: 1rem 0 0; border-top: 1px solid var(--line);
            font-size: .92rem; }}
  .rules dt {{ display: flex; align-items: center; gap: .45rem;
               font-weight: 600; white-space: nowrap; }}
  .rules dt::before {{ content: ""; width: .7rem; height: .7rem;
                       border-radius: 2px; flex: none; }}
  .rules dt.in::before {{ background: var(--keep); }}
  .rules dt.out::before {{ background: var(--hatch-bg) repeating-linear-gradient(
                            135deg, var(--hatch) 0 2px, transparent 2px 5px); }}
  .rules dd {{ margin: 0; color: var(--muted); }}

  .error {{ margin: 0 0 1rem; padding: .75rem 1rem; border-radius: .45rem;
            background: var(--err-bg); color: var(--err); font-weight: 600; }}
  .warn {{ margin: .9rem 0; padding: .75rem 1rem; border-left: 4px solid var(--warn);
           background: var(--warn-bg); color: var(--warn); font-size: .95rem; }}

  .pick {{ margin-top: 1.5rem; padding-top: 1.25rem; border-top: 1px solid var(--line); }}
  .pick fieldset {{ min-width: 0; margin: 1.15rem 0 0; padding: 0; border: 0; }}
  .pick legend {{ padding: 0; margin-bottom: .5rem; font-weight: 600; font-size: .95rem; }}
  .pick-range {{ margin-left: .45rem; color: var(--muted); font-size: .84rem;
                 font-weight: 400; font-variant-numeric: tabular-nums; }}
  .pick-pages {{ display: flex; flex-wrap: wrap; gap: .5rem .45rem; }}
  .pick-page {{ position: relative; display: block; cursor: pointer; }}
  .pick-page input {{ position: absolute; width: 1px; height: 1px; margin: 0; opacity: 0; }}
  .pick-sheet {{ display: flex; align-items: center; justify-content: center;
                 width: 2.3rem; height: 3.25rem; border-radius: 2px;
                 background: linear-gradient(45deg, var(--hatch) 50%, var(--paper) 50%)
                             top right / .75rem .75rem no-repeat,
                             var(--hatch-bg) repeating-linear-gradient(
                               135deg, var(--hatch) 0 2px, transparent 2px 7px);
                 color: var(--muted); font-size: .88rem; font-weight: 600;
                 font-variant-numeric: tabular-nums; text-decoration: line-through; }}
  .pick-num {{ padding: 0 .2rem; border-radius: 2px; background: var(--paper); }}
  .pick-page input:checked + .pick-sheet {{
    background: linear-gradient(45deg, var(--keep-hover) 50%, var(--paper) 50%)
                top right / .75rem .75rem no-repeat, var(--keep);
    color: var(--keep-ink); text-decoration: none; }}
  .pick-page input:checked + .pick-sheet .pick-num {{ background: none; }}
  .pick-page:hover .pick-sheet {{ box-shadow: 0 0 0 2px var(--keep-hover); }}
  .pick-page input:focus-visible + .pick-sheet {{ outline: 3px solid var(--keep);
                                                   outline-offset: 3px; }}
  .pick-hint, .pick-count {{ margin: .25rem 0 0; color: var(--muted); font-size: .92rem; }}
  .pick-count {{ margin-top: 1.15rem; }}
  .pick-count strong {{ color: var(--ink); }}
  .pick button[disabled] {{ cursor: not-allowed; }}
  .fulltext {{ margin-top: 1.5rem; padding-top: 1.25rem; border-top: 1px solid var(--line); }}

  .summary {{ margin: 0 0 1.15rem; color: var(--muted); }}
  .summary strong {{ color: var(--ink); }}

  .map {{ display: flex; gap: 2px; height: 2.5rem; }}
  .seg {{ flex-basis: 0; min-width: 4px; border-radius: 3px; }}
  .seg.kept {{ background: var(--keep); }}
  .seg.private {{ background: var(--hatch-bg) repeating-linear-gradient(
                    135deg, var(--hatch) 0 2px, transparent 2px 7px); }}
  .seg.middle {{ display: flex; align-items: center; justify-content: center;
                 overflow: hidden; padding: 0 .5rem; color: var(--muted);
                 font-size: .82rem; white-space: nowrap; }}
  .seg.middle span {{ padding: .1rem .45rem; border-radius: .25rem;
                      background: var(--paper); overflow: hidden;
                      text-overflow: ellipsis; }}
  .axis {{ display: flex; justify-content: space-between; margin-top: .3rem;
           color: var(--muted); font-size: .82rem; font-variant-numeric: tabular-nums; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: .4rem 1.25rem; margin: .65rem 0 0;
             padding: 0; list-style: none; font-size: .88rem; }}
  .legend li {{ display: flex; align-items: center; gap: .45rem; }}
  .legend .seg {{ flex: none; width: 1.3rem; height: .85rem; }}

  table {{ width: 100%; margin: 1.25rem 0 0; border-collapse: collapse; }}
  th, td {{ padding: .55rem .4rem; border-bottom: 1px solid var(--line);
            text-align: left; vertical-align: top; }}
  thead th {{ padding-top: 0; color: var(--muted); font-size: .88rem; font-weight: 500; }}
  td {{ font-variant-numeric: tabular-nums; }}
  td.count {{ color: var(--muted); text-align: right; white-space: nowrap; }}
  thead th.count {{ text-align: right; }}
  .missing {{ color: var(--err); font-weight: 600; }}
  .estimated {{ display: inline-block; margin-left: .5rem; color: var(--warn);
                font-size: .84rem; }}

  .check {{ margin: 1.15rem 0 0; padding: .75rem 1rem; border-left: 4px solid var(--warn);
            background: var(--warn-bg); color: var(--warn); font-size: .95rem; }}
  .check strong {{ display: inline; }}

  .sr-only {{ position: absolute; width: 1px; height: 1px; margin: -1px;
              padding: 0; overflow: hidden; clip-path: inset(50%);
              white-space: nowrap; border: 0; }}
  .meta {{ margin-top: 1.25rem; border-top-color: var(--line); }}
  .meta summary {{ display: flex; align-items: center; justify-content: space-between;
                   gap: .75rem; list-style: none; cursor: pointer;
                   font-family: var(--font-sans); font-size: 1.05rem; font-weight: 700; }}
  .meta summary::-webkit-details-marker {{ display: none; }}
  .meta summary::after {{ content: "▾"; margin-left: auto; color: var(--muted);
                          font-size: 1rem; transition: transform .15s; }}
  .meta:not([open]) summary::after {{ transform: rotate(-90deg); }}
  .meta-title-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }}
  .meta-badge {{ padding: .15rem .55rem; border-radius: 999px;
                 background: var(--warn-bg); color: var(--warn);
                 font-size: .8rem; font-weight: 600; }}
  .meta-notice {{ margin: 1rem 0 0; padding: .75rem 1rem;
                  border-left: 4px solid var(--warn); background: var(--warn-bg);
                  color: var(--warn); font-size: .95rem; }}
  .meta-notice strong {{ display: inline; }}
  .meta-warn {{ margin: .75rem 0 0; padding: .7rem 1rem .7rem 2rem; font-size: .92rem; }}
  .meta-warn li + li {{ margin-top: .25rem; }}
  .field {{ margin-top: 1.15rem; }}
  .field-head {{ display: flex; align-items: center; justify-content: space-between;
                 gap: .75rem; margin-bottom: .4rem; }}
  .field-title {{ display: flex; flex-wrap: wrap; align-items: baseline; gap: .2rem .5rem; }}
  .field label {{ font-weight: 600; font-size: .95rem; }}
  .field-sub {{ color: var(--muted); font-size: .84rem; font-weight: 400; }}
  .field input, .field textarea {{ display: block; width: 100%; min-width: 0;
                                   padding: .65rem .8rem; border: 1px solid var(--drop-line);
                                   border-radius: .45rem; background: var(--canvas);
                                   color: var(--ink); font: .95rem/1.55 var(--font-sans); }}
  .field input::placeholder,
  .field textarea::placeholder {{ color: var(--muted); opacity: 1; }}
  .field input:focus,
  .field textarea:focus {{ border-color: var(--keep); }}
  .field textarea {{ resize: vertical; line-height: 1.65; }}
  #meta-title {{ line-height: 1.45; }}
  .copy-btn {{ flex: none; padding: .35rem .85rem; border: 1px solid var(--keep);
               border-radius: .4rem; background: var(--paper); color: var(--keep);
               font-size: .88rem; font-weight: 600; line-height: 1.3;
               transition: background .15s, color .15s; }}
  .copy-btn:hover {{ background: var(--keep-soft); color: var(--keep-hover); }}
  .copy-btn.copied {{ background: var(--keep); color: var(--keep-ink); }}

  @media (max-width: 30rem) {{
    body {{ padding-top: 1.5rem; }}
    .sheet {{ padding: 1.15rem; }}
    .seg.middle span {{ display: none; }}
    .rules {{ grid-template-columns: 1fr; gap: .25rem; }}
    .rules dd {{ margin-bottom: .4rem; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    .spinner {{ animation: none; }}
    .drop, .copy-btn, .meta summary::after {{ transition: none; }}
  }}
</style>
</head>
<body>
<main>
<h1>Pemisah PDF Tugas Akhir</h1>
<p class="lede">Ambil halaman publik dari PDF tugas akhir.</p>
{body}
</main>
</body>
</html>
"""

FORM = (
    f"""<section class="sheet">
<form method="post" action="/inspect" enctype="multipart/form-data">
  <label class="drop" for="file">
    <svg class="drop-icon" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
      <polyline points="14 2 14 8 20 8"/>
      <line x1="12" y1="18" x2="12" y2="12"/>
      <polyline points="9 15 12 12 15 15"/>
    </svg>
    <strong>Pilih berkas PDF</strong>
    <span class="hint">atau seret ke sini (maks. {MAX_UPLOAD // (1024 * 1024)} MB)</span>
    <span class="chosen" id="chosen">Belum ada berkas dipilih</span>
    <input id="file" name="file" type="file" accept="application/pdf" required>
  </label>
  <div class="actions">
    <button type="submit">Proses PDF</button>
    <p id="status" class="status" hidden aria-live="polite">
      <span class="spinner" aria-hidden="true"></span>
      Sedang memproses. Berkas tebal butuh hingga satu menit.
    </p>
  </div>
</form>
<dl class="rules">
  <dt class="in">Masuk</dt>
  <dd>{SECTIONS}</dd>
  <dt class="out">Tidak masuk</dt>
  <dd>Daftar isi, daftar tabel/gambar/lampiran, bab tengah, lampiran</dd>
</dl>
</section>
"""
    """<script>
  var form = document.querySelector("form");
  var input = form.querySelector("#file");
  var drop = form.querySelector(".drop");
  function formatSize(bytes) {
    if (bytes < 1024 * 1024) {
      return Math.max(1, Math.round(bytes / 1024)) + " KB";
    }
    return (bytes / (1024 * 1024)).toFixed(1).replace(".", ",") + " MB";
  }
  input.addEventListener("change", function () {
    var file = input.files[0];
    form.querySelector("#chosen").textContent = file
      ? file.name + " (" + formatSize(file.size) + ")"
      : "Belum ada berkas dipilih";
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
    button.textContent = "Memproses\\u2026";
    form.querySelector("#status").hidden = false;
  });
</script>
"""
)


def render(body):
    return PAGE.format(body=body).encode()


def form_page(message=""):
    extra = (
        f'<p class="error" role="alert">{html.escape(message)}</p>' if message else ""
    )
    return render(extra + FORM)


def page_map(ranges, total):
    spans = sorted((span, UI_LABELS[key]) for key in LABELS for span in ranges[key])
    first_chapter = ranges["first_chapter"][0] if ranges["first_chapter"] else None
    last_chapter = ranges["last_chapter"][0] if ranges["last_chapter"] else None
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
            title = f"{label}: hal. {first}–{last}"
            inner, extra = "", ""
        elif (first, last) == middle:
            title = f"Bab tengah: hal. {first}–{last} (tidak masuk)"
            inner, extra = "<span>Bab tengah tidak masuk</span>", " middle"
        else:
            title = f"Hal. {first}–{last} (tidak masuk)"
            inner, extra = "", ""
        parts.append(
            f'<span class="seg {kind}{extra}" style="flex-grow:{pages}" '
            f'title="{title}">{inner}</span>'
        )

    described = ", ".join(f"{label} {a}–{b}" for (a, b), label in spans)
    return (
        f'<div class="map" role="img" aria-label="Halaman publik: {described}. '
        f'Halaman lain tidak masuk.">{"".join(parts)}</div>'
        f'<div class="axis" aria-hidden="true"><span>Hal. 1</span>'
        f"<span>Hal. {total}</span></div>"
        f'<ul class="legend" aria-hidden="true">'
        f'<li><span class="seg kept"></span>Masuk PDF publik</li>'
        f'<li><span class="seg private"></span>Tidak masuk</li></ul>'
    )


META_SCRIPT = """<script>
  (function () {
    var status = document.getElementById("copy-status");
    document.querySelectorAll(".copy-btn").forEach(function (button) {
      var label = button.querySelector(".copy-label");
      button.addEventListener("click", function () {
        var field = document.getElementById(button.dataset.copy);
        function done() {
          clearTimeout(button._t);
          button.classList.add("copied");
          label.textContent = "Tersalin";
          status.textContent = "Tersalin";
          button._t = setTimeout(function () {
            button.classList.remove("copied");
            label.textContent = "Salin";
            status.textContent = "";
          }, 1500);
        }
        function legacy() {
          field.select();
          if (field.setSelectionRange) {
            field.setSelectionRange(0, field.value.length);
          }
          if (document.execCommand("copy")) { done(); }
        }
        if (navigator.clipboard && window.isSecureContext) {
          navigator.clipboard.writeText(field.value).then(done, legacy);
        } else {
          legacy();
        }
      });
    });
  })();
</script>"""


def meta_panel(meta):
    fields = []
    for field_id, label, sub, attr, kind, rows, button_label in META_FIELDS:
        value = html.escape(getattr(meta, attr), quote=True)
        placeholder = "Belum terdeteksi. Isi secara manual."
        if kind == "textarea":
            control = (
                f'<textarea id="{field_id}" rows="{rows}" dir="auto" '
                f'placeholder="{placeholder}">{value}</textarea>'
            )
        else:
            control = (
                f'<input id="{field_id}" type="text" dir="auto" '
                f'value="{value}" placeholder="{placeholder}">'
            )
        sub_html = f'<span class="field-sub">{sub}</span>' if sub else ""
        hidden = button_label.removeprefix("Salin")
        fields.append(
            f'<div class="field"><div class="field-head">'
            f'<div class="field-title"><label for="{field_id}">{label}</label>{sub_html}</div>'
            f'<button type="button" class="copy-btn" data-copy="{field_id}">'
            f'<span class="copy-label">Salin</span>'
            f'<span class="sr-only">{hidden}</span></button></div>'
            f"{control}</div>"
        )

    codes = list(dict.fromkeys(meta.warnings))
    badge = f'<span class="meta-badge">{len(codes)} perlu dicek</span>' if codes else ""
    notes = "".join(
        f"<li>{html.escape(UI_META_NOTES.get(code, UI_META_NOTE_DEFAULT))}</li>"
        for code in codes
    )
    warn = f'<ul class="warn meta-warn">{notes}</ul>' if notes else ""

    return (
        '<details class="sheet meta" open>'
        '<summary><span class="meta-title-row">Draf Metadata untuk DSpace'
        f"{badge}</span></summary>"
        '<p class="meta-notice"><strong>Hasil pembacaan otomatis tidak 100% akurat.</strong> '
        "Periksa kembali setiap kolom sebelum Anda menyalinnya ke DSpace.</p>"
        f"{warn}{''.join(fields)}"
        '<span id="copy-status" class="sr-only" aria-live="polite"></span>'
        f"{META_SCRIPT}</details>"
    )


PICK_SCRIPT = """<script>
  (function () {
    var form = document.querySelector("form.pick");
    var count = document.getElementById("pick-count");
    var total = form.querySelectorAll("input[name=page]").length;
    form.addEventListener("change", function () {
      var checked = form.querySelectorAll("input[name=page]:checked").length;
      count.innerHTML = "<strong>" + checked + "</strong> dari " + total +
        " halaman masuk PDF publik";
      form.querySelectorAll('button[type="submit"]').forEach(function (button) {
        button.disabled = checked === 0;
      });
    });
  })();
</script>"""


def pick_form(ranges, token, file_name):
    tail = quote(file_name, safe="")
    groups, position = [], 0
    for key in LABELS:
        labels = []
        for first, last in ranges[key]:
            for page in range(first, last + 1):
                position += 1
                labels.append(
                    f'<label class="pick-page" title="Hal. {page} di PDF asli">'
                    f'<input type="checkbox" name="page" value="{page}" checked '
                    f'aria-label="Halaman {position}, hal. {page} di PDF asli">'
                    f'<span class="pick-sheet" aria-hidden="true">'
                    f'<span class="pick-num">{position}</span></span></label>'
                )
        if labels:
            spans = ", ".join(f"{a}–{b}" if a != b else f"{a}" for a, b in ranges[key])
            groups.append(
                f"<fieldset><legend>{UI_LABELS[key]}"
                f'<span class="pick-range">hal. {spans}</span></legend>'
                f'<div class="pick-pages">{"".join(labels)}</div></fieldset>'
            )
    return (
        f'<form class="pick" method="get" action="/view/{token}/{tail}" target="_blank">'
        "<h3>Halaman PDF Publik</h3>"
        '<p class="pick-hint">Klik halaman yang tidak perlu. '
        "Halaman bergaris tidak masuk PDF publik. "
        "Nomor halaman sesuai urutan di PDF publik awal.</p>"
        '<input type="hidden" name="select" value="1">'
        f"{''.join(groups)}"
        f'<p id="pick-count" class="pick-count" aria-live="polite">'
        f"<strong>{position}</strong> dari {position} halaman masuk PDF publik</p>"
        '<div class="actions">'
        '<button type="submit">Lihat PDF Publik'
        '<span class="sr-only"> (tab baru)</span></button>'
        f'<button type="submit" class="alt" formaction="/download/{token}/{tail}" '
        'formtarget="_self">Unduh PDF Publik</button>'
        '<a href="/">Proses berkas lain</a>'
        "</div></form>"
    )


def fulltext_panel(token, file_name):
    tail = quote(file_name, safe="")
    return (
        '<div class="fulltext">'
        "<h3>PDF Fulltext dengan Watermark</h3>"
        '<p class="warn">PDF ini berisi semua halaman. '
        "Jangan unggah PDF ini sebagai PDF publik.</p>"
        '<div class="actions">'
        f'<a class="btn alt" href="/view/{token}/{tail}" target="_blank" rel="noopener">'
        'Lihat PDF Fulltext<span class="sr-only"> (tab baru)</span></a>'
        f'<a class="btn alt" href="/download/{token}/{tail}">Unduh PDF Fulltext</a>'
        "</div></div>"
    )


def trim_results(results, fresh):
    """Pop the oldest entries past KEEP_RESULTS or KEEP_BYTES, sparing the `fresh` newest.

    Return the popped paths so the caller can delete the files.
    """
    popped = []
    while len(results) > fresh and (
        len(results) > KEEP_RESULTS
        or sum(entry["size"] for entry in results.values()) > KEEP_BYTES
    ):
        _, old = results.popitem(last=False)
        popped.append(old["path"])
    return popped


def result_page(name, total, ranges, guessed, token, blank, meta=None, full_token=None):
    rows = []
    for key in LABELS:
        label = UI_LABELS[key]
        spans = ranges[key]
        if spans:
            pages = sum(last - first + 1 for first, last in spans)
            formatted = ", ".join(f"{first}–{last}" for first, last in spans)
            note = (
                '<span class="estimated">Perkiraan (tanpa judul)</span>'
                if key in guessed
                else ""
            )
            cells = f"<td>{formatted}{note}</td>" f"<td class='count'>{pages} hal.</td>"
        else:
            cells = (
                "<td class='missing'>Tidak ditemukan</td>"
                "<td class='count'>Isi manual</td>"
            )
        rows.append(f"<tr><th scope='row'>{label}</th>{cells}</tr>")

    warn = ""
    if blank:
        warn = (
            '<p class="warn" role="alert">'
            + html.escape(UI_SCANNED_WARNING.format(n=blank))
            + "</p>"
        )

    spans = [span for key_spans in ranges.values() for span in key_spans]
    kept = sum(last - first + 1 for first, last in spans)
    if kept:
        summary = f"<strong>{kept}</strong> dari {total} halaman masuk PDF publik"
    else:
        summary = f"Tidak ada bagian yang terdeteksi dari {total} halaman."

    actions = '<div class="actions"><a href="/">Proses berkas lain</a></div>'
    if token:
        actions = (
            pick_form(ranges, token, f"{Path(name).stem}_NONFULLTEXT.pdf") + PICK_SCRIPT
        )

    check = ""
    if kept:
        check = (
            '<p class="check"><strong>Cek halaman sebelum unggah.</strong> '
            "Pastikan bab terakhir tidak memuat pembahasan.</p>"
        )

    return render(
        f'<section class="sheet">'
        f'<h2 dir="auto">{html.escape(name)}</h2>'
        f'<p class="summary">{summary}</p>'
        f"{warn}"
        f"{page_map(ranges, total) if kept else ''}"
        f"<table><thead><tr><th scope='col'>Bagian</th>"
        f"<th scope='col'>Halaman</th><th scope='col' class='count'>Jumlah</th>"
        f"</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
        f"{check}"
        f"{actions}"
        f"{fulltext_panel(full_token, f'{Path(name).stem}_FULLTEXT_WATERMARK.pdf') if full_token else ''}"
        f"</section>"
        f"{meta_panel(meta) if meta else ''}"
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "ThesisSplitter/1.0"
    results: OrderedDict[str, dict] = OrderedDict()
    results_lock = threading.Lock()
    workdir: Path

    def reply(self, status, payload, ctype="text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def send_pdf(self, path, name, inline):
        with path.open("rb") as f:
            plain = "".join(
                c for c in name if " " <= c <= "~" and c not in '"\\'
            ).strip()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
            self.send_header(
                "Content-Disposition",
                f'{"inline" if inline else "attachment"}; '
                f'filename="{plain or "output.pdf"}"; '
                f"filename*=UTF-8''{quote(name)}",
            )
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            shutil.copyfileobj(f, self.wfile)

    def serve_result(self, url, inline):
        parts = url.path.split("/")
        token = parts[2] if len(parts) > 2 else ""
        with self.results_lock:
            entry = self.results.get(token)
        query = parse_qs(url.query, keep_blank_values=True)
        out = None
        try:
            if not entry:
                raise FileNotFoundError(token)
            path = entry["path"]
            if "kept" in entry and "select" in query:
                kept = entry["kept"]
                try:
                    selected = {int(page) for page in query.get("page", [])}
                    subset_spec(kept, selected)
                except ValueError:
                    self.reply(
                        400,
                        form_page(
                            "Pilihan halaman tidak valid. "
                            "Pilih minimal satu halaman dari daftar."
                        ),
                    )
                    return
                if selected != set(kept):
                    if not path.exists():
                        raise FileNotFoundError(path)
                    out = self.workdir / f"{uuid.uuid4().hex}.pdf"
                    emit_subset_pdf(path, kept, selected, entry["total"], out)
                    path = out
            self.send_pdf(path, entry["name"], inline)
        except FileNotFoundError:
            self.reply(
                404,
                form_page("Berkas hasil sudah kedaluwarsa. Unggah ulang berkas Anda."),
            )
        except RuntimeError as exc:
            self.log_message("page selection failed: %s", exc)
            if entry["path"].exists():
                self.reply(
                    500,
                    form_page(
                        "PDF tidak dapat dibuat. Coba lagi, atau unggah ulang berkas Anda."
                    ),
                )
            else:
                self.reply(
                    404,
                    form_page(
                        "Berkas hasil sudah kedaluwarsa. Unggah ulang berkas Anda."
                    ),
                )
        finally:
            if out:
                out.unlink(missing_ok=True)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            self.reply(200, form_page())
        elif url.path.startswith("/view/"):
            self.serve_result(url, inline=True)
        elif url.path.startswith("/download/"):
            self.serve_result(url, inline=False)
        else:
            self.reply(404, form_page("Halaman tidak ditemukan."))

    def do_POST(self):
        if self.path != "/inspect":
            self.reply(404, form_page("Halaman tidak ditemukan."))
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self.reply(
                400, form_page("Belum ada berkas dipilih. Pilih satu berkas PDF.")
            )
            return
        if length > MAX_UPLOAD:
            self.reply(
                413,
                form_page(
                    f"Ukuran berkas melebihi {MAX_UPLOAD // (1024 * 1024)} MB. "
                    "Perkecil ukurannya, lalu unggah ulang."
                ),
            )
            return

        name, blob = self.read_upload(length)
        if not blob:
            self.reply(
                400, form_page("Belum ada berkas dipilih. Pilih satu berkas PDF.")
            )
            return

        upload = self.workdir / f"{uuid.uuid4().hex}.pdf"
        upload.write_bytes(blob)
        del blob
        try:
            self.run_detection(name, upload)
        except Exception as exc:
            self.log_message("detection failed: %s", exc)
            self.reply(
                400,
                form_page(
                    "Berkas tidak dapat dibaca. Pastikan berkas PDF valid dan tidak dikunci kata sandi."
                ),
            )
        finally:
            upload.unlink(missing_ok=True)
            upload.with_name(upload.stem + "_NONFULLTEXT.pdf").unlink(missing_ok=True)
            upload.with_name(upload.stem + "_FULLTEXT_WATERMARK.pdf").unlink(
                missing_ok=True
            )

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

    def keep_results(self, outputs):
        tokens, popped = [], []
        with self.results_lock:
            for path, name, extra in outputs:
                keep = self.workdir / f"{uuid.uuid4().hex}.pdf"
                path.replace(keep)
                self.results[keep.stem] = {
                    "path": keep,
                    "name": name,
                    "size": keep.stat().st_size,
                    **extra,
                }
                tokens.append(keep.stem)
            popped = trim_results(self.results, len(outputs))
        for old in popped:
            old.unlink(missing_ok=True)
        return tokens

    def run_detection(self, name, upload):
        pages = read_pages(upload)
        total = len(pages)
        blank = scanned_pages(pages)
        wm = resolve_watermark()
        stem = Path(name).stem
        outputs = []

        if sum(len(p.strip()) for p in pages) == 0:
            ranges, guessed, meta, blank = {k: [] for k in LABELS}, set(), None, total
        else:
            headings = find_headings(pages)
            ranges, guessed = propose_ranges(pages, headings)
            try:
                meta = extract_metadata(upload, ranges, headings, total)
            except Exception as exc:
                self.log_message("metadata extraction failed: %s", exc)
                meta = None
            if any(ranges.values()):
                out, _ = emit_public_pdf(upload, ranges, total, wm)
                kept = tuple(
                    p
                    for spans in ranges.values()
                    for a, b in spans
                    for p in range(a, b + 1)
                )
                outputs.append(
                    (out, f"{stem}_NONFULLTEXT.pdf", {"kept": kept, "total": total})
                )

        if wm:
            outputs.append(
                (emit_fulltext_pdf(upload, wm), f"{stem}_FULLTEXT_WATERMARK.pdf", {})
            )
        tokens = self.keep_results(outputs)
        token = tokens[0] if any(ranges.values()) else None
        full_token = tokens[-1] if wm else None

        self.reply(
            200,
            result_page(name, total, ranges, guessed, token, blank, meta, full_token),
        )

    def log_message(self, format, *args):  # noqa: A002
        sys.stderr.write(f"{self.address_string()} {format % args}\n")


def selftest():
    """Run HTTP round trips against a local server and print "server selftest ok"."""
    ranges = {
        "front_matter": [(1, 2)],
        "first_chapter": [(5, 6)],
        "last_chapter": [(9, 9)],
        "bibliography": [(10, 10)],
    }
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        Handler.workdir = tmp
        Handler.log_message = lambda *args: None
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def get(path):
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=60
            )
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            return resp.status, resp, body

        def make_test_pdf(widths):
            objects = [b"<< /Type /Catalog /Pages 2 0 R >>"]
            kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(widths)))
            objects.append(
                f"<< /Type /Pages /Kids [{kids}] /Count {len(widths)} >>".encode()
            )
            content = b"0 0 m 10 10 l S\n"
            for i, width in enumerate(widths):
                objects.append(
                    (
                        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} 842] "
                        f"/Resources << >> /Contents {4 + 2 * i} 0 R >>"
                    ).encode()
                )
                objects.append(
                    f"<< /Length {len(content)} >>\nstream\n".encode()
                    + content
                    + b"endstream"
                )
            buf = bytearray(b"%PDF-1.4\n")
            offsets = []
            for num, body in enumerate(objects, start=1):
                offsets.append(len(buf))
                buf.extend(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")
            xref_pos = len(buf)
            buf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
            for offset in offsets:
                buf.extend(f"{offset:010d} 00000 n \n".encode())
            buf.extend(
                (
                    f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                    f"startxref\n{xref_pos}\n%%EOF\n"
                ).encode()
            )
            return bytes(buf)

        def post_pdf(file_name, data):
            boundary = uuid.uuid4().hex
            body = (
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
                    "Content-Type: application/pdf\r\n\r\n"
                ).encode()
                + data
                + f"\r\n--{boundary}--\r\n".encode()
            )
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=120
            )
            conn.request(
                "POST",
                "/inspect",
                body,
                {"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            resp = conn.getresponse()
            page = resp.read().decode()
            conn.close()
            return resp.status, page

        def info_of(path):
            trailer = read_objects(path, "trailer")[1]["trailer"]["value"]
            ref = trailer.get("/Info")
            if not ref:
                return {}
            return read_objects(path, ref)[1][f"obj:{ref}"]["value"]

        stored = tmp / "stored.pdf"
        stored.write_bytes(b"%PDF-1.4\n%selftest\n")
        file_name = 'Skripsi "Ahmad" ب_NONFULLTEXT.pdf'
        token = "a" * 32
        Handler.results[token] = {"path": stored, "name": file_name, "size": 0}
        tail = quote(file_name, safe="")

        status, resp, body = get(f"/view/{token}/{tail}")
        assert status == 200 and body == stored.read_bytes(), status
        assert resp.getheader("Content-Type") == "application/pdf"
        disposition = resp.getheader("Content-Disposition")
        assert disposition.startswith(
            'inline; filename="Skripsi Ahmad _NONFULLTEXT.pdf"'
        ), disposition
        assert f"filename*=UTF-8''{quote(file_name)}" in disposition, disposition
        assert resp.getheader("Cache-Control") == "no-store"
        assert resp.getheader("X-Content-Type-Options") == "nosniff"

        status, resp, _ = get(f"/download/{token}/{tail}")
        assert status == 200
        assert resp.getheader("Content-Disposition").startswith("attachment;")

        status, _, body = get(f"/view/{'b' * 32}/x.pdf")
        assert status == 404 and b"kedaluwarsa" in body, status

        page = result_page("Skripsi A.pdf", 20, ranges, set(), token, 0).decode()
        assert f"/view/{token}/Skripsi%20A_NONFULLTEXT.pdf" in page
        assert f"/download/{token}/Skripsi%20A_NONFULLTEXT.pdf" in page
        assert 'target="_blank"' in page

        stored.unlink()
        status, _, _ = get(f"/download/{token}/{tail}")
        assert status == 404, status

        def entries(sizes):
            return OrderedDict(
                (f"t{i}", {"path": Path(f"p{i}"), "name": "x.pdf", "size": size})
                for i, size in enumerate(sizes)
            )

        results = entries([KEEP_BYTES // 2] * 3)
        assert trim_results(results, 1) == [Path("p0")] and list(results) == [
            "t1",
            "t2",
        ]
        results = entries([1, KEEP_BYTES * 2])
        assert trim_results(results, 1) == [Path("p0")] and list(results) == ["t1"]
        results = entries([1] * (KEEP_RESULTS + 1))
        assert trim_results(results, 2) == [Path("p0")]

        if shutil.which("qpdf") and shutil.which("pdftotext"):
            blank = make_test_pdf([595, 595, 595])
            watermark = tmp / "wm.pdf"
            watermark.write_bytes(make_test_pdf([595]))
            saved = {
                key: os.environ.get(key) for key in (WATERMARK_ENV, WATERMARK_PATH_ENV)
            }
            try:
                os.environ[WATERMARK_ENV] = "true"
                os.environ[WATERMARK_PATH_ENV] = str(watermark)
                status, page = post_pdf("Skripsi A.pdf", blank)
                assert status == 200, status
                assert "Jangan unggah PDF ini sebagai PDF publik." in page
                assert "Unduh PDF Publik" not in page
                link = re.search(
                    r"/view/[0-9a-f]{32}/Skripsi%20A_FULLTEXT_WATERMARK\.pdf", page
                )
                assert link, page
                status, _, body = get(link.group(0))
                full = tmp / "full.pdf"
                full.write_bytes(body)
                assert status == 200, status
                assert run_qpdf("--show-npages", str(full)).strip() == "3"
                assert b"/XObject" in body and b"/XObject" not in blank
                assert "/NonFulltextPages" not in info_of(full)

                os.environ.pop(WATERMARK_ENV)
                status, page = post_pdf("Skripsi B.pdf", blank)
                assert status == 200 and "PDF Fulltext" not in page
            finally:
                for key, value in saved.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

        page = result_page("Skripsi A.pdf", 20, ranges, set(), token, 0).decode()
        assert page.count('name="page"') == 6
        assert (
            '<label class="pick-page" title="Hal. 9 di PDF asli">'
            '<input type="checkbox" name="page" value="9" checked '
            'aria-label="Halaman 5, hal. 9 di PDF asli">'
            '<span class="pick-sheet" aria-hidden="true">'
            '<span class="pick-num">5</span></span></label>'
        ) in page
        assert 'Halaman Awal<span class="pick-range">hal. 1–2</span>' in page
        assert 'Bab Terakhir<span class="pick-range">hal. 9</span>' in page
        assert "Nomor halaman sesuai urutan di PDF publik awal." in page
        assert '<input type="hidden" name="select" value="1">' in page
        assert f'action="/view/{token}/Skripsi%20A_NONFULLTEXT.pdf"' in page
        assert (
            f'formaction="/download/{token}/Skripsi%20A_NONFULLTEXT.pdf" '
            'formtarget="_self"'
        ) in page
        assert "<strong>6</strong> dari 6 halaman masuk PDF publik" in page

        public = tmp / "public.pdf"
        public.write_bytes(make_test_pdf([101, 102, 103, 104]))
        pick = "c" * 32
        Handler.results[pick] = {
            "path": public,
            "name": "Skripsi A_NONFULLTEXT.pdf",
            "size": public.stat().st_size,
            "kept": (1, 2, 7, 8),
            "total": 20,
        }
        base = f"/view/{pick}/Skripsi%20A_NONFULLTEXT.pdf"
        for query in ("", "?select=1&page=1&page=2&page=7&page=8"):
            status, _, body = get(base + query)
            assert status == 200 and body == public.read_bytes(), query
        for query in (
            "?select=1",
            "?select=1&page=",
            "?select=1&page=3",
            "?select=1&page=abc",
        ):
            status, resp, _ = get(base + query)
            assert status == 400, query
            assert resp.getheader("Content-Type").startswith("text/html"), query

        gone = "d" * 32
        Handler.results[gone] = {**Handler.results[pick], "path": tmp / "gone.pdf"}
        status, _, body = get(f"/view/{gone}/x.pdf?select=1&page=1")
        assert status == 404 and b"kedaluwarsa" in body, status

        if shutil.which("qpdf"):
            broken = tmp / "broken.pdf"
            broken.write_bytes(b"not a pdf")
            bad = "e" * 32
            Handler.results[bad] = {**Handler.results[pick], "path": broken}
            status, resp, body = get(f"/view/{bad}/x.pdf?select=1&page=1")
            assert status == 500 and b"PDF tidak dapat dibuat" in body, status
            assert resp.getheader("Content-Type").startswith("text/html")

            def widths(data):
                out = tmp / "widths.pdf"
                out.write_bytes(data)
                dump = json.loads(
                    run_qpdf(
                        "--json=2", "--json-key=pages", "--json-key=qpdf", str(out)
                    )
                )
                return [w for w, _ in page_sizes_from_json(dump)], out

            status, _, body = get(base + "?select=1&page=1&page=8")
            found, out = widths(body)
            assert status == 200 and found == [101.0, 104.0], found
            info = info_of(out)
            assert info["/NonFulltextPages"] == "u:1-1,8-8", info
            assert info["/NonFulltextSourcePages"] == "u:20", info
            status, resp, body = get(f"/download/{pick}/x.pdf?select=1&page=7")
            assert status == 200 and resp.getheader("Content-Disposition").startswith(
                "attachment;"
            )
            assert widths(body)[0] == [103.0]

        server.shutdown()
        server.server_close()
    print("server selftest ok")


def load_dotenv(path):
    """Load KEY=VALUE pairs from path into os.environ without overwriting existing keys."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def main(argv):
    if "--selftest" in argv:
        selftest()
        return 0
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

    load_dotenv(Path.cwd() / ".env")
    load_dotenv(Path(__file__).resolve().parent / ".env")

    with tempfile.TemporaryDirectory(prefix="thesis-splitter-") as tmp:
        Handler.workdir = Path(tmp)
        wm = resolve_watermark()
        if wm and wm.suffix.lower() == ".png" and wm.is_file():
            threading.Thread(target=preload_watermark, args=(wm,), daemon=True).start()
        server = ThreadingHTTPServer((args.host, args.port), Handler)
        print(f"http://{args.host}:{args.port}  (Ctrl-C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
