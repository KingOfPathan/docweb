"""The live trial of the test report: five small made-up documents, read with the normal engines."""

import re
import time
import zipfile
from pathlib import Path

from . import extract
from .common import SUPPORTED

_TEXT = "Lift cleaning contract renewal"
_WORDS = _TEXT.lower().split()
_CASES = (("PDF with text", ".pdf"), ("Scanned page", ".png"),
          ("Word", ".docx"), ("Excel", ".xlsx"), ("Web page", ".html"))


def _pdf(path):
    stream = (f"BT /F1 24 Tf 50 190 Td ({_TEXT}) Tj "
              "0 -42 Td (Office building maintenance) Tj ET").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 480 300] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    start = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    for offset in offsets:
        data += b"%010d 00000 n \n" % offset
    data += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start
    path.write_bytes(data)


def _word(path):
    ns = "http://schemas.openxmlformats.org"
    with zipfile.ZipFile(path, "w") as doc:
        doc.writestr("[Content_Types].xml",
                     f'<Types xmlns="{ns}/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        doc.writestr("_rels/.rels",
                     f'<Relationships xmlns="{ns}/package/2006/relationships">'
                     f'<Relationship Id="rId1" Type="{ns}/officeDocument/2006/relationships/officeDocument" '
                     'Target="word/document.xml"/></Relationships>')
        doc.writestr("word/document.xml",
                     f'<w:document xmlns:w="{ns}/wordprocessingml/2006/main"><w:body>'
                     f'<w:p><w:r><w:t>{_TEXT}</w:t></w:r></w:p></w:body></w:document>')


def _make(path, cfg):
    if path.suffix == ".pdf":
        _pdf(path)
    elif path.suffix == ".png":
        extract.run(["pdftoppm", "-singlefile", "-png", "-r", "200",
                     str(path.with_suffix(".pdf")), str(path.with_suffix(""))],
                    cfg["per_file_timeout"])
    elif path.suffix == ".docx":
        _word(path)
    elif path.suffix == ".xlsx":
        from openpyxl import Workbook

        book = Workbook()
        book.active.append(_TEXT.split())
        book.save(path)
    else:
        path.write_text(f"<!doctype html><p>{_TEXT}</p>", encoding="utf-8")


def _check(path, cfg):
    _make(path, cfg)
    result = extract.extract(path, SUPPORTED[path.suffix], cfg, ocr_allowed=True)
    text = " ".join(page["plain"] for page in result["pages"]).lower()
    if path.suffix == ".png":
        compact = "".join(text.split())
        found = sum(word in compact for word in _WORDS)
        needed = 3
    else:
        words = set(re.findall(r"\w+", text))
        found = sum(word in words for word in _WORDS)
        needed = 4
    if found < needed:
        return f"Expected {needed} of the four sample words and found {found}."
    return ""


def run(cfg, folder) -> list[dict]:
    settings = dict(cfg)
    settings.pop("_remaining", None)          # what is left of the pages for the day belongs to real documents
    rows = []
    extract.start_deadline(120)
    try:
        for name, suffix in _CASES:
            start = time.monotonic()
            try:
                problem = _check(Path(folder) / ("lift" + suffix), settings)
            except Exception as exc:      # noqa: BLE001 - the others are still tried
                message = " ".join(str(exc).split())[:150].rstrip(".")
                problem = f"{type(exc).__name__}: {message}." if message else f"{type(exc).__name__}."
            rows.append({"name": name, "ok": not problem,
                         "seconds": round(time.monotonic() - start, 1), "problem": problem})
    finally:
        extract.start_deadline(None)
    return rows
