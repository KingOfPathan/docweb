"""Text extraction engines. All local tools, no network, no generative AI.

PDF: Poppler (pdfinfo, pdftotext, pdftoppm) page by page, Tesseract for pages without text,
column splitting for bilingual pages, repair of broken Arabic text layers.
Other formats: pandoc, openpyxl, xlrd, the standard library. Tesseract also reads the pictures inside Office files.
"""
import email
import email.policy
import hashlib
import html
import math
import os
import posixpath
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
import zlib
from collections import namedtuple
from html.parser import HTMLParser
from pathlib import Path

from . import oldoffice, pdffonts
from .common import ARABIC_RE, count_arabic, count_latin, log


class ExtractionError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class OutOfTime(ExtractionError):
    def __init__(self):
        super().__init__("too_large", "took longer than per_document_timeout allows for one document")


ENV = dict(os.environ, OMP_THREAD_LIMIT="1")   # Tesseract stalls badly when OpenMP threads compete


OUTPUT_MAX = 256 * 1048576   # bytes one tool may print: more is an error, not memory pressure
GRACE = 300                  # seconds after the document limit for the quick steps that finish a partial copy
_LIMIT = threading.local()   # the deadline of the document this thread converts


def start_deadline(seconds, on_page=None):
    """All tool calls of one document together get this many seconds (per_document_timeout). None clears it.
    on_page(page, pages) is told where a PDF is, page None while its text layer is read."""
    _LIMIT.on_page = on_page
    _LIMIT.end = time.monotonic() + seconds if seconds else None


def tell_page(page, pages):
    if on_page := getattr(_LIMIT, "on_page", None):
        on_page(page, pages)


def time_left():
    end = getattr(_LIMIT, "end", None)
    return None if end is None else end - time.monotonic()


def run(cmd, timeout, input_bytes=None):
    rest, cut = time_left(), False
    if rest is not None and rest + GRACE < timeout:
        if rest + GRACE <= 0:
            raise OutOfTime()
        timeout, cut = rest + GRACE, True
    # own process group: a stop also ends anything the tool started, so no pipe stays open behind it
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, start_new_session=True)

    def kill():
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    err, timed = bytearray(), threading.Event()

    def drain():          # stderr is kept up to 64 KiB, the rest is read and dropped
        for chunk in iter(lambda: p.stderr.read(65536), b""):
            err.extend(chunk[:max(0, 65536 - len(err))])

    def feed():
        try:
            p.stdin.write(input_bytes)
        except BrokenPipeError:
            pass
        finally:
            p.stdin.close()

    def stop():
        timed.set()
        kill()

    helpers, killer = [], threading.Timer(timeout, stop)
    out, big, done = bytearray(), False, False
    try:
        for f in ([drain, feed] if input_bytes is not None else [drain]):
            helpers.append(threading.Thread(target=f, daemon=True))
            helpers[-1].start()
        killer.start()
        for chunk in iter(lambda: p.stdout.read(1 << 20), b""):
            if len(out) + len(chunk) > OUTPUT_MAX:
                big = True
                break
            out += chunk
        else:
            done = True
        if done:
            p.wait()          # output ended: the tool finishes with its own exit code, the timer still bounds it
    finally:
        killer.cancel()
        kill()                # anything still running, also what the tool started, ends now
        p.wait()
        for t in helpers:
            if t.ident is not None:
                t.join(5)
        p.stdout.close()
        if not any(t.is_alive() for t in helpers):
            p.stderr.close()      # a reader still inside read() holds its lock, closing would wait for it
    if big:
        raise ExtractionError("too_large", f"{Path(cmd[0]).name} printed more than {OUTPUT_MAX // 1048576} MB")
    if timed.is_set():
        if cut:
            raise OutOfTime()
        raise subprocess.TimeoutExpired(cmd, timeout, bytes(out), bytes(err))
    if p.returncode != 0:
        raise subprocess.CalledProcessError(p.returncode, cmd, bytes(out), bytes(err))
    return bytes(out)


def tool_versions():
    out = {}
    for name, cmd in (("pdftotext", ["pdftotext", "-v"]), ("tesseract", ["tesseract", "--version"]),
                      ("pandoc", ["pandoc", "--version"])):
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=10)
            text = (p.stdout + p.stderr).decode("utf-8", "replace")
            m = re.search(r"(\d+\.\d+(\.\d+)*)", text)
            out[name] = m.group(1) if m else "unknown"
        except Exception:
            out[name] = "missing"
    return out


# ---------------------------------------------------------------- PDF

def pdf_info(path, timeout):
    try:
        raw = run(["pdfinfo", "-l", "100000", str(path)], timeout).decode("utf-8", "replace")
    except subprocess.CalledProcessError as e:
        err = (e.stderr or b"").decode("utf-8", "replace")
        if "Incorrect password" in err or "password" in err.lower():
            raise ExtractionError("encrypted", "PDF is password protected")
        raise ExtractionError("corrupt", f"pdfinfo failed: {err.strip()[:300]}")
    m = re.search(r"^Pages:\s+(\d+)", raw, re.M)
    if not m:
        raise ExtractionError("corrupt", "pdfinfo reported no page count")
    pages = int(m.group(1))
    if re.search(r"^Encrypted:\s+yes", raw, re.M) and "print:no" in raw.replace(" ", ""):
        log.info("PDF %s is encrypted with restrictions, text extraction attempted", path)
    sizes = {}
    for pm in re.finditer(r"^Page\s+(\d+)\s+size:\s+([\d.]+)\s+x\s+([\d.]+)", raw, re.M):
        sizes[int(pm.group(1))] = (float(pm.group(2)), float(pm.group(3)))
    default = sizes.get(1, (595.0, 842.0))
    return pages, {n: sizes.get(n, default) for n in range(1, pages + 1)}


def pdftotext_page(path, n, timeout, layout=False, crop=None):
    cmd = ["pdftotext", "-f", str(n), "-l", str(n), "-enc", "UTF-8"]
    if layout:
        cmd.append("-layout")
    if crop:
        x, y, w, h = crop
        cmd += ["-x", str(int(x)), "-y", str(int(y)), "-W", str(int(w)), "-H", str(int(h))]
    cmd += [str(path), "-"]
    return run(cmd, timeout).decode("utf-8", "replace").replace("\f", "").replace(pdffonts.TATWEEL, "")


def letters(text):
    return len(re.sub(r"\s", "", text))


SCAN_AREA, SCAN_CHARS = 0.5, 600    # pictures over half the page, and less text than about 100 words: probably a scan


def picture_area(path, timeout):
    """Page number -> area covered by pictures, in square points."""
    area = {}
    try:
        listing = run(["pdfimages", "-list", str(path)], timeout).decode("utf-8", "replace")
    except subprocess.SubprocessError as e:
        log.warning("pictures of %s could not be listed: %s", path, e)
        return area
    for line in listing.splitlines()[2:]:
        f = line.split()
        try:
            if f[2] in ("image", "stencil"):
                n = int(f[0])
                area[n] = area.get(n, 0) + int(f[3]) / float(f[-4]) * int(f[4]) / float(f[-3]) * 72 * 72
        except (ValueError, IndexError, ZeroDivisionError):
            continue
    return area


def latin_garbled(text):
    """True when the letters of a text layer cannot be the words on the page (a font without a usable character map):
    almost no vowels, or many private and control characters. The idea comes from docling pull request 4654."""
    chars = letters(text)
    odd = sum(1 for c in text if unicodedata.category(c) in ("Co", "Cc") and not c.isspace())
    if chars >= 40 and odd / chars >= 0.03:
        return True
    latin = re.findall(r"[a-z]", unicodedata.normalize("NFD", " ".join(re.findall(r"\b[^\W\d_]{3,20}\b", text))).lower())
    return len(latin) >= 200 and sum(1 for c in latin if c in "aeiouy") / len(latin) < 0.25


def pages_for_ocr(path, raw_pages, sizes, min_chars, timeout):
    """Page number -> why it is read by OCR: empty (no text), scan (a picture with a little text), broken (wrong letters)."""
    why, area = {}, None
    for n, raw in raw_pages.items():
        chars = letters(raw)
        if chars < min_chars:
            why[n] = "empty"
        elif latin_garbled(raw):
            why[n] = "broken"
        elif chars < SCAN_CHARS:
            area = picture_area(path, timeout) if area is None else area
            if area.get(n, 0) >= SCAN_AREA * sizes[n][0] * sizes[n][1]:
                why[n] = "scan"
    return why


def estimate_ocr_pages(path, timeout, min_chars):
    """Number of pages that need OCR, used to defer big OCR jobs to the night window."""
    pages, sizes = pdf_info(path, timeout)
    raw = {}
    for n in range(1, pages + 1):
        try:
            raw[n] = pdftotext_page(path, n, timeout)
        except OutOfTime:
            raise
        except Exception:
            continue
    return len(pages_for_ocr(path, raw, sizes, min_chars, timeout))


TURN_BELOW = 70   # a page read worse than this is also tried upside down (wrongly turned pages score 27 to 49)


def reads_better(new, old):
    """True when (text, confidence) of a turned page clearly beats the page as it is, not by a lucky word or two."""
    return new[1] is not None and new[1] > old[1] + 10 and len(new[0]) * 3 > len(old[0])


Word = namedtuple("Word", "x0 y0 x1 y1 text conf line")
Reading = namedtuple("Reading", "text conf words")
SAUVOLA = ("-c", "thresholding_method=2")     # judges black and white locally: shadows, photos, stamps
TILES = ("-c", "thresholding_method=1")       # slow on noise, the only one that reads speckled copies
GAP_CONF = 80                                 # a word from another reading fills a gap only when this certain
INK = bytes(int(i < 128) for i in range(256))
REREAD_MAX = 10                               # unsure words read again on their own per page
SIDEWAYS_MAX = 8                              # strips read turned on one page, so a page full of stripes stays quick


def clean_ocr(text):
    """Mistakes Tesseract makes in Arabic every time: direction marks around Latin words (they split search words),
    an underline read as _ between words, and the Arabic comma read as a closing quote mark."""
    text = re.sub("[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    text = re.sub(r"(?<=[\u0600-\u06ff])_+ ?(?=[\u0600-\u06ff])", " ", text)
    return "\n".join(line if "«" in line else re.sub(r"(?<=[\u0600-\u06ff0-9])»(?=\s|$)", "،", line)
                     for line in text.split("\n"))


def ocr_image(image_path, langs, timeout, dpi, *options):
    """Run Tesseract once."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "out"
        run(["tesseract", str(image_path), str(base), "-l", langs, "--psm", "3", "--dpi", str(dpi), *options,
             "txt", "tsv"], timeout)
        text = base.with_suffix(".txt").read_text("utf-8", "replace")
        words = []
        for line in base.with_suffix(".tsv").read_text("utf-8", "replace").splitlines()[1:]:
            f = line.split("\t")
            if len(f) >= 12 and f[11].strip() and float(f[10]) >= 0:
                x, y, w, h = map(int, f[6:10])
                words.append(Word(x, y, x + w, y + h, f[11].strip(), float(f[10]), tuple(f[1:5])))
        return Reading(text, round(sum(w.conf for w in words) / len(words)) if words else None, words)


def more_read(old, new, margin=1.03):
    """The reading with more certain letters (words would favour broken words). Confidence alone does not show that half of the page is missing."""
    def score(r):
        return sum(w.conf * sum(c.isalnum() for c in w.text) for w in r.words if w.conf >= 60)
    return new if score(new) > score(old) * margin else old


def overlaps(a, b):
    """Two word boxes share more than a third of the smaller one: a touching neighbour does not count."""
    dx, dy = min(a.x1, b.x1) - max(a.x0, b.x0), min(a.y1, b.y1) - max(a.y0, b.y0)
    return dx > 0 and dy > 0 and dx * dy * 3 > min((a.x1 - a.x0) * (a.y1 - a.y0), (b.x1 - b.x0) * (b.y1 - b.y0))


def fill_gaps(best, others):
    """Add certain words that another reading found where the kept reading found nothing it was sure of. One threshold
    for the whole page loses light text on a coloured band (titles, table headers), and a local threshold keeps it.
    Junk the kept reading made of such text does not block the gap."""
    have, extra = [w for w in best.words if w.conf >= GAP_CONF and sum(c.isalnum() for c in w.text) >= 2], []
    for r in others:
        for w in r.words:
            if (w.conf >= GAP_CONF and sum(c.isalnum() for c in w.text) >= 2
                    and not any(overlaps(w, h) for h in have)):
                have.append(w)
                extra.append(w)
    if not extra:
        return best
    rows = [(w.y0, w.text) for w in extra if w.line[0] == "side"]        # a turned line is a row of its own
    for r in text_rows([w for w in extra if w.line[0] != "side"]):
        rtl = count_arabic(" ".join(w.text for w in r)) > count_latin(" ".join(w.text for w in r))
        rows.append((min(w.y0 for w in r), " ".join(w.text for w in sorted(r, key=lambda w: w.x0, reverse=rtl))))
    lines, tops = best.text.rstrip("\n").split("\n"), {}
    for w in best.words:
        tops[w.line] = min(tops.get(w.line, w.y0), w.y0)
    full = [i for i, line in enumerate(lines) if line.strip()]
    before = {}
    if len(full) == len(tops):                    # one text line for each line Tesseract found, so their places are known
        for y, row in rows:
            at = next((i for i, top in zip(full, tops.values()) if top > y), len(lines))
            before.setdefault(at, []).append(row)
    else:
        before[len(lines)] = [row for _, row in rows]
    out = []
    for i, line in enumerate(lines + [None]):
        out += before.get(i, [])
        if line is not None:
            out.append(line)
    return Reading("\n".join(out) + "\n", best.conf, best.words + extra)


def reread_unsure(page, best, langs, timeout, dpi, others=()):
    """Read an unsure word again on its own. In a page read as a whole a reference number next to wide gaps (letter
    headers) can come out as one wrong letter in a wide box, while the same box cut out and read as one line is certain."""
    data = page.read_bytes()
    w, h, start = pgm_parts(data)
    lines, keys = best.text.split("\n"), dict.fromkeys(v.line for v in best.words)
    full = [i for i, line in enumerate(lines) if line.strip()]
    if len(full) != len(keys):
        return best                               # ponytail: words cannot be found in the text, so leave the page
    at = dict(zip(keys, full))
    def unsure(v):                                # low confidence, or a box far wider than its letters
        letters, high = sum(c.isalnum() for c in v.text), v.y1 - v.y0
        return (dpi // 25 <= high <= dpi // 3 and v.x1 - v.x0 <= w // 2 and letters
                and (v.conf < 70 and letters >= 2 or v.x1 - v.x0 > high * (len(v.text) + 1)))
    sure = [k for r in others for k in r.words if k.conf >= GAP_CONF and sum(c.isalnum() for c in k.text) >= 2]
    unsure = sorted((v for v in best.words if unsure(v) and not any(overlaps(v, k) for k in sure)),   # gap filling has it
                    key=lambda v: v.conf)
    words, pad = list(best.words), dpi // 30
    with tempfile.TemporaryDirectory() as td:
        crop = Path(td) / "word.pgm"
        for v in unsure[:REREAD_MAX]:
            x0, y0, x1, y1 = max(0, v.x0 - pad), max(0, v.y0 - pad), min(w, v.x1 + pad), min(h, v.y1 + pad)
            crop.write_bytes(b"P5\n%d %d\n255\n" % (x1 - x0, y1 - y0)
                             + b"".join(data[start + y * w + x0:start + y * w + x1] for y in range(y0, y1)))
            r = ocr_image(crop, langs, timeout, dpi, "--psm", "7")
            new = " ".join(t.text for t in r.words)
            had = sum(c.isalnum() for c in v.text)
            if (not r.words or min(t.conf for t in r.words) < 85 or new == v.text
                    or sum(c.isalnum() for c in new) < min(had, max(2, had - 1))     # a lone digit for a word is a guess
                    or sum(c.isdigit() for c in new) < max(1, sum(c.isdigit() for c in v.text) - 1)
                    and any(c.isdigit() for c in v.text)):  # a number stays a number
                continue
            parts = lines[at[v.line]].split(" ")
            same = [i for i, t in enumerate(parts) if t == v.text]
            nth = sum(o.text.split(" ").count(v.text) for o in words[:words.index(v)] if o.line == v.line)   # after earlier fixes
            if len(same) <= nth:
                continue
            parts[same[nth]] = new                # the same word twice on a line: the one that was read again
            lines[at[v.line]] = " ".join(parts)
            words[words.index(v)] = v._replace(text=new, conf=min(t.conf for t in r.words))
    return Reading("\n".join(lines), best.conf, words)


def sideways_reading(page, words, langs, timeout, dpi):
    """Labels printed bottom to top in narrow table cells. Tesseract reads the upright text and leaves these as junk.
    The certain words are whited out, narrow strips that still hold ink are read turned a quarter, and every line read
    comes back as one word box in page coordinates, so the words of a label keep their order."""
    data = page.read_bytes()
    w, h, start = pgm_parts(data)
    px = bytearray(data[start:start + w * h])
    for m in words:
        if m.conf >= 85 and sum(c.isalnum() for c in m.text) >= 3:
            x0, x1 = max(0, m.x0 - 3), min(w, m.x1 + 3)
            for y in range(max(0, m.y0 - 3), min(h, m.y1 + 3)):
                px[y * w + x0:y * w + x1] = b"\xff" * (x1 - x0)
    ink = bytes(px).translate(INK)
    dark = [x for x in range(w) if ink[x::w].count(1) >= dpi // 4]
    runs, pad = [], dpi // 30
    for x in dark:                                 # columns of a label with thin letters in between belong together
        if runs and x - runs[-1][1] < dpi // 15:
            runs[-1][1] = x + 1
        else:
            runs.append([x, x + 1])
    strips = []
    for x0, x1 in runs:
        if dpi // 12 <= x1 - x0 <= dpi * 2 and len(strips) < SIDEWAYS_MAX:
            x0, x1 = max(0, x0 - pad), min(w, x1 + pad)
            rows = [y for y in range(h) if 1 in ink[y * w + x0:y * w + x1]]
            if rows[-1] - rows[0] >= dpi // 2:
                strips.append((x0, x1, max(0, rows[0] - pad), min(h, rows[-1] + 1 + pad)))
    found = []
    with tempfile.TemporaryDirectory() as td:
        for x0, x1, y0, y1 in strips:
            turned = Path(td) / "s.pgm"                        # turned a quarter clockwise: bottom to top reads left to right
            turned.write_bytes(b"P5\n%d %d\n255\n" % (y1 - y0, x1 - x0)
                               + b"".join(bytes(px[y0 * w + c:y1 * w + c:w])[::-1] for c in range(x0, x1)))
            lines = {}
            for v in ocr_image(turned, langs, timeout, dpi, "--psm", "6").words:
                if v.conf >= 50 and any(c.isalnum() for c in v.text):  # table rules read as | and unsure bits stay out
                    lines.setdefault(v.line, []).append(v)
            for line, vs in lines.items():
                a, b = min(v.x0 for v in vs), max(v.x1 for v in vs)
                top, bottom = min(v.y0 for v in vs), max(v.y1 for v in vs)
                found.append(Word(x0 + top, y1 - b, x0 + bottom, y1 - a, " ".join(v.text for v in vs),
                                  sum(v.conf for v in vs) / len(vs), ("side", x0) + line))
    return Reading("", None, found)


def skew(words):
    """Slope of the text lines in degrees, from the first and last word of every long line."""
    lines, slopes = {}, []
    for w in words:
        lines.setdefault(w.line, []).append(w)
    for ws in lines.values():
        a, b = ws[0], ws[-1]
        dx, dy = b.x0 + b.x1 - a.x0 - a.x1, b.y0 + b.y1 - a.y0 - a.y1
        if dx < 0:
            dx, dy = -dx, -dy
        if dx > 2 * 8 * max(a.y1 - a.y0, b.y1 - b.y0):
            slopes.append(math.degrees(math.atan2(dy, dx)))
    slope = sorted(slopes)[len(slopes) // 2] if len(slopes) >= 3 else 0
    return slope if abs(slope) <= 20 else 0


def pgm_parts(data):
    m = re.match(rb"P5\s+(\d+)\s+(\d+)\s+\d+\s", data)
    return int(m.group(1)), int(m.group(2)), m.end()


def rotate(pgm, degrees, dpi):
    """Turn a grey page by any angle. Poppler does the work: the page is put into a one page PDF, turned."""
    data = pgm.read_bytes()
    w, h, start = pgm_parts(data)
    W, H, c, s = w * 72 / dpi, h * 72 / dpi, math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    place = (f"1 g 0 0 {W:.3f} {H:.3f} re f {W * c:.4f} {W * s:.4f} {-H * s:.4f} {H * c:.4f} "
             f"{(W - W * c + H * s) / 2:.4f} {(H - W * s - H * c) / 2:.4f} cm /I Do").encode()
    pixels = zlib.compress(data[start:], 1)
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
             b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 %.3f %.3f]/Resources<</XObject<</I 5 0 R>>>>/Contents 4 0 R>>" % (W, H),
             b"<</Length %d>>\nstream\n%s\nendstream" % (len(place), place),
             b"<</Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceGray/BitsPerComponent 8/Interpolate true"
             b"/Filter/FlateDecode/Length %d>>\nstream\n%s\nendstream" % (w, h, len(pixels), pixels)]
    out, places = b"%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, part)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % p for p in places)
    out += b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref
    pdf = pgm.with_suffix(".pdf")
    pdf.write_bytes(out)
    run(["pdftoppm", "-r", str(dpi), "-gray", "-singlefile", str(pdf), str(pgm.with_suffix(""))], 120)


def table_text(words):
    """A page of short cells in three or more columns, row by row, or None. Tesseract reads a table without lines
    column by column, which loses the rows."""
    ws = [w for w in words if any(c.isalnum() for c in w.text)]
    if len(ws) < 15 or count_arabic(" ".join(w.text for w in ws)) > 20:
        return None
    if sum(1 for w in ws if len(w.text) > 2 and w.y1 - w.y0 > w.x1 - w.x0) > len(ws) / 4:
        return None                                              # a page on its side
    char = max(1, sorted((w.x1 - w.x0) / len(w.text) for w in ws)[len(ws) // 2])
    left, rows, cells = min(w.x0 for w in ws), [], 0
    for row in text_rows(ws):
        line, end = "", None
        for w in sorted(row, key=lambda w: w.x0):
            if end is not None and w.x0 - end < 2.5 * char:
                line += " " + w.text
            else:
                cells += 1
                line = line.ljust(max(int((w.x0 - left) / char), len(line) + 3 if line else 0)) + w.text
            end = w.x1
        rows.append(line)
    text = "\n".join(rows)
    return text if len(ws) / cells <= 4 and looks_tabular(text) else None


def ocr_pdf_page(path, n, langs, dpi, timeout, crop_pts=None):
    """Render one page (optionally a region given in PDF points) and OCR it. Returns text and confidence.

    Every page is read twice, with one threshold for the page and with local thresholds, and the reading with more
    certain letters is kept. Crooked lines are straightened. Tesseract reads upright pages and pages turned a quarter
    clockwise. Upside down and a quarter the other way are those two turned by 180 degrees, so one more try covers
    every direction.
    """
    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "p.pgm"
        cmd = ["pdftoppm", "-f", str(n), "-l", str(n), "-r", str(dpi), "-gray", "-singlefile"]
        if crop_pts:
            scale = dpi / 72.0
            x, y, w, h = crop_pts
            cmd += ["-x", str(int(x * scale)), "-y", str(int(y * scale)),
                    "-W", str(int(w * scale)), "-H", str(int(h * scale))]
        run(cmd + [str(path), str(page.with_suffix(""))], timeout)

        def read(*options):
            return ocr_image(page, langs, timeout, dpi, *options)

        best = read()
        if best.conf is not None and best.conf < TURN_BELOW:
            data = page.read_bytes()
            start = pgm_parts(data)[2]
            page.write_bytes(data[:start] + data[start:][::-1])    # last pixel first is the page turned by 180 degrees
            turned = read()
            if reads_better(turned, best):
                best = turned
            else:
                page.write_bytes(data)
        readings = [best, read(*SAUVOLA)]
        local = more_read(best, readings[1])
        options, best = (SAUVOLA if local is not best else ()), local
        if best.conf is None or best.conf < 80:
            readings.append(read(*TILES))
            best = more_read(best, readings[2])
        slope, read_words = skew(best.words), None
        if abs(slope) >= 1:
            rotate(page, slope, dpi)              # ponytail: the other readings are of the crooked page, so no gap filling
            new = read(*options)
            best = more_read(best, new, 0.98)
            if best is new:                       # the old reading has the boxes of the crooked page
                best = reread_unsure(page, best, langs, timeout, dpi)
        else:
            if len(readings) == 2:
                readings.append(read(*TILES))      # finds light text on colour that the other two miss
            others = [r for r in readings if r is not best]
            best = reread_unsure(page, best, langs, timeout, dpi, others)
            if sum(1 for v in best.words if len(v.text) > 2 and v.y1 - v.y0 > v.x1 - v.x0) * 4 <= len(best.words):
                # not for a page on its side, and first, so whole labels win over pieces of them
                others.insert(0, sideways_reading(page, best.words, langs, timeout, dpi))
            read_words, best = best.words, fill_gaps(best, others)
        table = table_text(best.words)
        if table is None and read_words and table_text(read_words):   # the added words must not undo a table
            def row(r):                           # right to left for Arabic, a turned label keeps its own order
                t = " ".join(w.text for w in r)
                return " ".join(w.text for w in sorted(r, key=lambda w: w.x0, reverse=count_arabic(t) > count_latin(t)))
            table = table_text(read_words) + "\n" + "\n".join(row(r) for r in text_rows(best.words[len(read_words):]))
        return (fence(table) if table else best.text), best.conf


# ---- ligatures (U+FFFD where "ti", "fi", "ft" and similar were lost)

LIGATURES = ["ti", "fi", "ft", "tti", "tf", "ffi", "fl", "ff", "ffl", "tt"]


def repair_ligatures(text, vocabulary):
    if "\ufffd" not in text:
        return text, 0
    repaired = 0

    def fix(m):
        nonlocal repaired
        word = m.group(0)
        for lig in LIGATURES:
            cand = word.replace("\ufffd", lig)
            if cand.lower() in vocabulary:
                repaired += 1
                return cand
        repaired += 1
        return word.replace("\ufffd", "ti")

    out = re.sub(r"[A-Za-z]*\ufffd[A-Za-z\ufffd]*", fix, text)
    return out, repaired


def vocabulary_from(texts):
    vocab = set()
    for t in texts:
        if "\ufffd" in t:
            t = t.replace("\ufffd", " ")
        vocab.update(w.lower() for w in re.findall(r"[A-Za-z]{3,}", t))
    return vocab


# ---- Arabic repair

ARABIC_COMMON = ["في", "من", "على", "إلى", "الى", "أن", "ان", "التي", "الذي", "هذا", "هذه", "عن", "مع",
                 "أو", "او", "ما", "لا", "كما", "بين", "قد", "تم", "كل", "بعد", "عند", "حيث", "ذلك",
                 "كان", "غير", "هو", "هي", "أي", "لم", "خلال", "يجب"]
ARABIC_COMMON_SET = set(ARABIC_COMMON)
ARABIC_REVERSED_SET = {w[::-1] for w in ARABIC_COMMON}


# The article al- before a hamza alef is often stored with lam and alef swapped (\u0627\u0625\u0644 for \u0627\u0644\u0625).
LAM_ALEF_RE = re.compile(r"(?<![\u0600-\u06FF])(\u0627)([\u0622\u0623\u0625\u0627])\u0644(?=[\u0600-\u06FF])")


def arabic_tokens(text):
    return re.findall(r"[\u0600-\u06FF]+", text)


def arabic_score(text):
    """Share of Arabic words that are very common words in normal reading order. Garbled text scores near 0."""
    toks = arabic_tokens(text)
    if not toks:
        return None, 0
    hits = sum(1 for t in toks if t in ARABIC_COMMON_SET)
    return hits / len(toks), len(toks)


def arabic_garbled(text):
    """True when an Arabic text layer is unusable: letters repeated 3+ times (broken justification)
    or almost none of the most common Arabic words present."""
    toks = arabic_tokens(text)
    if len(toks) < 30:
        return False
    runs = sum(1 for t in toks if re.search(r"([\u0621-\u064A])\1\1", t))
    common = sum(1 for t in toks if t in ARABIC_COMMON_SET)
    return runs / len(toks) > 0.04 or common / len(toks) < 0.03


def line_garbled(text):
    """arabic_garbled for a short line: too few words to count common ones, so only repeated letters tell."""
    return arabic_garbled(text) or bool(re.search(r"([\u0621-\u064A])\1\1", text))


def _reverse_line(line):
    # Reverse the characters, then put Latin words and digit runs back in their own order.
    rev = line[::-1]
    return re.sub(r"[A-Za-z0-9][A-Za-z0-9.,/:%\-]*[A-Za-z0-9]|[A-Za-z0-9]", lambda m: m.group(0)[::-1], rev)


def repair_arabic(text):
    """Normalise presentation forms and fix lines stored in visual (reversed) order."""
    notes = []
    t = unicodedata.normalize("NFKC", text)
    if t != text:
        notes.append("arabic presentation forms normalised")
    t2 = LAM_ALEF_RE.sub(lambda m: m.group(1) + "\u0644" + m.group(2), t)
    if t2 != t:
        notes.append("split lam-alef ligatures repaired")
        t = t2
    toks = arabic_tokens(t)
    fwd = sum(1 for x in toks if x in ARABIC_COMMON_SET)
    rev = sum(1 for x in toks if x in ARABIC_REVERSED_SET and x not in ARABIC_COMMON_SET)
    if rev > fwd and rev >= 2:
        lines = [(_reverse_line(l) if ARABIC_RE.search(l) else l) for l in t.split("\n")]
        t = "\n".join(lines)
        notes.append("arabic reversed lines put back in reading order")
    return t, notes


# ---- layout analysis

def gutter(layout_text):
    """Find a clean vertical gap in -layout text. Returns (column, line_width) or None."""
    lines = [l.rstrip() for l in layout_text.splitlines() if len(l.strip()) > 0]
    if len(lines) < 6:
        return None
    width = max(len(l) for l in lines)
    if width < 40:
        return None
    best = None
    for col in range(int(width * 0.3), int(width * 0.7)):
        clear = 0
        left_text = right_text = 0
        for l in lines:
            seg = l[col - 1:col + 2]
            if seg.strip() == "":
                clear += 1
            if l[:col].strip():
                left_text += 1
            if l[col:].strip():
                right_text += 1
        frac = clear / len(lines)
        if frac >= 0.8 and left_text >= 0.3 * len(lines) and right_text >= 0.3 * len(lines):
            score = frac + min(left_text, right_text) / len(lines)
            if best is None or score > best[0]:
                best = (score, col)
    return (best[1], width) if best else None


def looks_tabular(layout_text):
    lines = [l for l in layout_text.splitlines() if l.strip()]
    if len(lines) < 5:
        return False
    multi = sum(1 for l in lines if len(re.findall(r"\S\s{3,}\S", l.strip())) >= 2)
    return multi >= 5 and multi / len(lines) >= 0.25


def fence(text):
    return "```text\n" + text.replace("```", "` ` `").rstrip() + "\n```"


def tidy(text):
    text = "\n".join(l.rstrip() for l in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def not_in(raw, text):
    """Lines of the text layer that OCR did not read."""
    known = set(re.findall(r"\w+", text.lower()))
    return "\n".join(line.strip() for line in raw.splitlines()
                     if (w := re.findall(r"\w+", line.lower())) and sum(x in known for x in w) < len(w) / 2)


def extract_pdf(path, cfg, ocr_allowed=True):
    """Arabic fonts whose ToUnicode map is wrong get maps rebuilt from the font itself, in a temporary copy."""
    try:
        fixed = pdffonts.repaired(Path(path).read_bytes()) if os.path.getsize(path) <= pdffonts.REPAIR_MAX else None
    except OSError:
        fixed = None   # the normal path reports a file it cannot read
    except Exception as e:   # a font we cannot read must never stop the copy, the old way still works
        log.warning(f"font maps not rebuilt for {Path(path).name}: {e}")
        fixed = None
    if fixed is None:
        return _extract_pdf(path, cfg, ocr_allowed)
    try:
        with tempfile.TemporaryDirectory() as td:
            copy = Path(td) / "fonts-rebuilt.pdf"
            copy.write_bytes(fixed)
            res = _extract_pdf(copy, cfg, ocr_allowed)
    except (OSError, ExtractionError) as e:   # no room for the copy, or Poppler refuses it: read the original
        if isinstance(e, ExtractionError) and e.status != "corrupt":
            raise
        log.warning(f"font maps not used for {Path(path).name}: {e}")
        return _extract_pdf(path, cfg, ocr_allowed)
    for page in res["pages"]:
        page["flags"].insert(0, "arabic letters read from the embedded fonts")
    return res


def out_of_time_pictures(n, total):
    return f"pictures not read after {n} of {total}: the time for one document (per_document_timeout) ran out"


def out_of_time(n, n_pages):
    return (f"OCR stopped at page {n} of {n_pages}: the time for one document (per_document_timeout) ran out."
            " Later pages hold only their digital text")


def _extract_pdf(path, cfg, ocr_allowed=True):
    timeout = cfg["per_file_timeout"]
    ocfg = cfg["ocr"]
    langs, dpi, min_chars = ocfg["languages"], int(ocfg["dpi"]), int(ocfg["min_chars"])
    low_conf = int(ocfg.get("low_confidence", 70))
    n_pages, sizes = pdf_info(path, timeout)

    raw_pages = {}
    for n in range(1, n_pages + 1):
        tell_page(None, n_pages)
        raw_pages[n] = pdftotext_page(path, n, timeout)
    vocab = vocabulary_from(raw_pages.values())
    why = pages_for_ocr(path, raw_pages, sizes, min_chars, timeout)

    pages, warnings, ocr_pages = [], [], []
    langs_found = set()
    ligature_total = 0
    stopped = None       # page where OCR stopped because the document ran out of time
    for n in range(1, n_pages + 1):
        tell_page(n, n_pages)
        raw = raw_pages[n]
        w, h = sizes[n]
        flags = []
        text = None
        if stopped is None and ocr_allowed and (left := time_left()) is not None and left <= 0:
            stopped, ocr_allowed = n, False
            warnings.append(out_of_time(n, n_pages))
        try:
            if stopped is not None:          # out of time: the text layer read at the start, no more tools
                if n in why:
                    flags.append("not read by OCR, time ran out")
                body = plain = tidy(raw)
            else:
                if n in why:
                    if not ocr_allowed:
                        raise ExtractionError("deferred", "needs OCR outside the OCR window")
                    charge(cfg)
                    text, conf = ocr_pdf_page(path, n, langs, dpi, timeout)
                    text = tidy(text)
                    if why[n] == "scan" and len(text.split()) < 1.3 * len(raw.split()) + 5:
                        text = None                                  # the picture holds nothing new, the exact text is better
                    elif why[n] == "scan":
                        missing = not_in(raw, text)
                        text += "\n\n" + missing if missing else ""
                        flags.append("scan with some digital text")
                    elif why[n] == "broken" and (latin_garbled(text) or conf is None or conf < low_conf):
                        text = None
                        warnings.append(f"page {n} text layer looks wrong")
                    elif why[n] == "broken":
                        flags.append("text layer unusable")
                if text is not None:
                    ocr_pages.append(n)
                    flags.append(f"ocr confidence {conf}" if conf is not None else "ocr")
                    if conf is not None and conf < low_conf:
                        warnings.append(f"page {n} low ocr confidence {conf}")
                    if not text.strip():
                        warnings.append(f"page {n} empty after ocr")
                    body = text
                    plain = re.sub(r"^```\w*$", "", text, flags=re.M)
                else:
                    ar, la = count_arabic(raw), count_latin(raw)
                    if ar > 30 and la > 30:
                        body, plain, f2, w2 = bilingual_page(path, n, w, h, timeout, langs, dpi, ocr_allowed, cfg)
                        flags += f2
                        if any("ocr used" in f for f in f2):
                            ocr_pages.append(n)
                        warnings += [f"page {n} {x}" for x in w2]
                    elif ar > 30:
                        fixed, notes = repair_arabic(arabic_only_page(path, n, timeout))
                        flags += notes
                        if arabic_garbled(fixed) and ocr_allowed:
                            charge(cfg)
                            otext, conf = ocr_pdf_page(path, n, "ara", dpi, timeout)
                            if not arabic_garbled(otext) and arabic_tokens(otext):
                                fixed = tidy(otext)
                                ocr_pages.append(n)
                                flags.append(f"arabic text layer unusable, ocr used (confidence {conf})")
                            else:
                                warnings.append(f"page {n} arabic text quality low")
                        body = tidy(fixed)
                        plain = body
                    else:
                        layout = pdftotext_page(path, n, timeout, layout=True)
                        cols = prose_columns(path, n, timeout) if looks_tabular(layout) else None
                        if cols:
                            body = tidy(cols)
                            plain = body
                            flags.append("columns read in order")
                        elif looks_tabular(layout):
                            body = fence(tidy_layout(layout))
                            plain = layout
                            flags.append("layout (table or columns)")
                        else:
                            body = tidy(raw)
                            plain = body
        except OutOfTime:
            stopped, ocr_allowed = n, False
            warnings.append(out_of_time(n, n_pages))
            flags, body = ["not read by OCR, time ran out"] if n in why else [], tidy(raw)
            plain = body
        body, rep = repair_ligatures(body, vocab)
        plain, _ = repair_ligatures(plain, vocab)
        if rep:
            ligature_total += rep
            flags.append(f"{rep} ligatures repaired")
        if "\ufffd" in body:
            warnings.append(f"page {n} unreadable characters remain")
        if count_arabic(plain) > 20:
            langs_found.add("ara")
        if count_latin(plain) > 20:
            langs_found.add("eng")
        pages.append({"n": n, "body": body, "plain": plain, "flags": flags})

    return {
        "engine": "pdftotext" + (" + tesseract" if ocr_pages else ""),
        "page_count": n_pages,
        "pages": pages,
        "ocr_pages": ocr_pages,
        "languages": sorted(langs_found),
        "warnings": warnings,
    }


def tidy_layout(text):
    lines = [l.rstrip() for l in text.splitlines()]
    # drop common left indentation
    ind = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    cut = min(ind) if ind else 0
    out = "\n".join(l[cut:] for l in lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip("\n")


WORD_RE = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', re.S)


WORD_JOIN = 0.12   # of the line height: on 40 real pages pieces of one Arabic word were 0 to 0.11 apart, spaces 0.17 or more


def bbox_words(path, n, timeout):
    """Words with coordinates. Poppler gives Arabic words in visual order, so they are reversed here.

    Poppler also cuts Arabic words into boxes, at kashida (tatweel) and elsewhere. Boxes of Arabic letters on one
    line that touch, overlap a little or meet at a tatweel are one word again. Tatweel only stretches, it is removed."""
    xml = run(["pdftotext", "-f", str(n), "-l", str(n), "-bbox-layout", str(path), "-"], timeout).decode("utf-8", "replace")
    boxes = []
    for m in WORD_RE.finditer(xml):
        x0, y0, x1, y1 = (float(m.group(i)) for i in range(1, 5))
        t = html.unescape(m.group(5))
        p = boxes[-1] if boxes else None
        h = y1 - y0
        if (p and abs(p[1] - y0) < 0.5 * h and -0.1 * h <= x0 - p[2] < 0.15 * h and count_arabic(p[4]) and count_arabic(t)
                and not re.search(r"\d", p[4] + t)
                and (pdffonts.TATWEEL in p[4][-1:] + t[:1] or x0 - p[2] < WORD_JOIN * h)):
            p[2], p[3], p[4] = x1, max(p[3], y1), p[4] + t
        else:
            boxes.append([x0, y0, x1, y1, t])
    words = []
    for x0, y0, x1, y1, t in boxes:
        t = t.replace(pdffonts.TATWEEL, "")
        if not t:
            continue
        if count_arabic(re.sub(r"\d", "", t)) > len(re.findall(r"[A-Za-z]", t)):
            t = re.sub(r"\d+", lambda m: m.group()[::-1], t[::-1])
        words.append((x0, y0, x1, y1, t))
    return words


def long_rules(path, n, left, right, timeout):
    """Number of horizontal lines drawn on the page that are at least 40% as wide as the text."""
    data = run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", "72", "-gray", "-singlefile", str(path)], timeout)
    w, h, start = pgm_parts(data)
    need, count, prev = 0.4 * (right - left), 0, False
    for y in range(h):
        best = cur = 0
        for v in data[start + y * w:start + (y + 1) * w]:
            cur = cur + 1 if v < 200 else 0
            best = max(best, cur)
        count += best >= need and not prev
        prev = best >= need
    return count


def rows_line_up(cols):
    """Check for aligned paragraph breaks or dense rows of short cells across three or more columns."""
    breaks = []
    baselines = []
    for c in cols:
        rows = text_rows(c)
        ys = [(min(q[1] for q in r), max(q[3] for q in r)) for r in rows]
        h = sorted(b - a for a, b in ys)[len(ys) // 2]
        if len(rows) >= 8 and len(c) <= 6 * len(rows):
            baselines.append([b for a, b in ys])
        breaks.append(([ys[i + 1][0] for i in range(len(ys) - 1) if ys[i + 1][0] - ys[i][1] > 0.8 * h], h))
    if len(baselines) == len(cols) >= 3:
        tolerance = 0.2 * min(h for _, h in breaks)
        aligned = sum(max(row) - min(row) <= tolerance for row in zip(*baselines))
        if aligned >= 0.8 * max(map(len, baselines)):
            return True
    hit = total = 0
    for i, (ys, h) in enumerate(breaks):
        others = [y for j, (o, _) in enumerate(breaks) if j != i for y in o]
        total += len(ys)
        hit += sum(1 for y in ys if any(abs(y - z) <= h for z in others))
    return total >= 4 and hit >= 0.6 * total


def prose_columns(path, n, timeout):
    """Text of a page set in two or more columns of running text, column after column, or None.

    Columns are split at every vertical gap of 8 points or more that no word crosses. A table has short cells, so a
    page is taken as columns only when every column has at least 4 words per line on average, and a table with long
    cells has lines between its rows or rows that start at the same height in every column, so such a page is left
    as it is. Groups of under 3% of the words (page numbers, marks in the margin) are kept and put after the columns.
    """
    words = bbox_words(path, n, timeout)
    if len(words) < 80:
        return None
    left, right = int(min(w[0] for w in words)), int(max(w[2] for w in words)) + 1
    inked = bytearray(right - left + 2)
    for w in words:
        for x in range(int(w[0]) - left, int(w[2]) - left + 1):
            inked[x] = 1
    cuts, start = [], None
    for x in range(len(inked)):
        if not inked[x] and start is None:
            start = x
        elif inked[x] and start is not None:
            if x - start >= 8:
                cuts.append(left + (start + x) / 2)
            start = None
    edges = [left - 1] + cuts + [right + 1]
    groups = [[w for w in words if a <= (w[0] + w[2]) / 2 < b] for a, b in zip(edges, edges[1:])]
    cols = [g for g in groups if len(g) >= 0.03 * len(words)]
    rest = [w for g in groups if 0 < len(g) < 0.03 * len(words) for w in g]
    if len(cols) < 2 or any(len(c) / len(text_rows(c)) < 4 for c in cols) or rows_line_up(cols) \
            or long_rules(path, n, left, right, timeout) >= 2:
        return None
    parts = [" ".join(w[4] for w in c) for c in cols]
    return "\n\n".join(build_text(c, rtl=count_arabic(t) > count_latin(t)) for c, t in zip(cols + [rest], parts + [" ".join(w[4] for w in rest)]) if c)


def find_gutter(words, width):
    """x position of a clean vertical gap between 30% and 70% of the page width, or None."""
    if len(words) < 20:
        return None
    best, runs, cur = None, [], []
    for x in range(int(width * 0.3), int(width * 0.7)):
        cross = sum(1 for w in words if w[0] < x < w[2])
        if best is None or cross < best:
            best, runs, cur = cross, [], [x]
        elif cross == best:
            if cur and x == cur[-1] + 1:
                cur.append(x)
            else:
                if cur:
                    runs.append(cur)
                cur = [x]
    if cur:
        runs.append(cur)
    if best is None or best > max(1, 0.025 * len(words)):   # a 170-word letter has 4 words of signature and footer across
        return None
    run_ = max(runs, key=len)
    return (run_[0] + run_[-1]) / 2.0


def text_rows(words):
    """Word boxes (x0, y0, x1, y1, ...) grouped into lines by their height on the page."""
    rows = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        if rows:
            a = rows[-1][0]
            if abs((w[1] + w[3]) / 2 - (a[1] + a[3]) / 2) <= 0.55 * max(1.0, a[3] - a[1]):
                rows[-1].append(w)
                continue
        rows.append([w])
    return rows


def build_text(words, rtl):
    """Rebuild lines and paragraphs from word boxes."""
    if not words:
        return ""
    lines = [((r[0][1] + r[0][3]) / 2, max(1.0, r[0][3] - r[0][1]), r) for r in text_rows(words)]
    heights = sorted(l[1] for l in lines)
    med = heights[len(heights) // 2]
    out, prev_y = [], None
    for y, h, ws_ in lines:
        ws_ = sorted(ws_, key=(lambda w: -w[2]) if rtl else (lambda w: w[0]))
        if prev_y is not None and y - prev_y > 1.7 * med:
            out.append("")
        out.append(" ".join(w[4] for w in ws_))
        prev_y = y
    return "\n".join(out)


LINE_PAD, PART_GAP = 10, 25       # points around a line picture, and the gap that splits a row into parts


MASK_MARGIN = 9           # pixels around a painted out word, less leaves bits of its edge that OCR reads as marks
SECOND_DPI = 400          # every line is read again at this resolution and the surer reading is kept


def line_readings(path, n, boxes, dpi, timeout, langs, masks):
    """One OCR reading per box at one resolution: (text, mean word confidence)."""
    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "p"
        run(["pdftoppm", "-f", str(n), "-l", str(n), "-r", str(dpi), "-gray", "-singlefile", str(path), str(page)], timeout)
        data = page.with_suffix(".pgm").read_bytes()
        w, h, start = pgm_parts(data)
        scale, pad, names = dpi / 72.0, 20, []
        for i, (x0, y0, x1, y1) in enumerate(boxes):
            a, b = max(0, int((x0 - LINE_PAD) * scale)), min(w, int((x1 + LINE_PAD) * scale))
            c, d = max(0, int((y0 - 3) * scale)), min(h, int((y1 + 3) * scale))
            W, H = max(1, b - a) + 2 * pad, max(1, d - c) + 2 * pad
            out = bytearray(b"\xff" * (W * H))
            for y in range(c, d):
                out[(y - c + pad) * W + pad:(y - c + pad) * W + pad + b - a] = data[start + y * w + a:start + y * w + b]
            for mx0, my0, mx1, my1 in (masks[i] if masks else ()):
                m = MASK_MARGIN
                ma, mb = max(a, int(mx0 * scale) - m), min(b, int(mx1 * scale) + m)
                for y in range(max(c, int(my0 * scale) - m), min(d, int(my1 * scale) + m)):
                    if mb > ma:
                        out[(y - c + pad) * W + pad + ma - a:(y - c + pad) * W + pad + mb - a] = b"\xff" * (mb - ma)
            names.append(Path(td) / f"l{i:04d}.pgm")
            names[-1].write_bytes(b"P5\n%d %d\n255\n" % (W, H) + bytes(out))
        listing = Path(td) / "list.txt"
        listing.write_text("".join(f"{f}\n" for f in names))
        run(["tesseract", str(listing), str(Path(td) / "o"), "-l", langs, "--psm", "13", "--dpi", str(dpi), "txt", "tsv"],
            timeout)
        parts = (Path(td) / "o.txt").read_text("utf-8", "replace").split("\f")
        conf = {}
        for row in (Path(td) / "o.tsv").read_text("utf-8", "replace").splitlines()[1:]:
            f = row.split("\t")
            if len(f) >= 12 and f[11].strip() and float(f[10]) >= 0:
                conf.setdefault(int(f[1]), []).append(float(f[10]))
    texts = [clean_ocr(p).strip() for p in parts[:len(boxes)]] + [""] * max(0, len(boxes) - len(parts))
    return [(t, sum(conf.get(i + 1, [0])) / len(conf.get(i + 1, [0]))) for i, t in enumerate(texts)]


def read_lines(path, n, boxes, dpi, timeout, langs="eng+ara", masks=None):
    """OCR one picture per box (x0, y0, x1, y1 in points), all in one Tesseract call, one text per box.

    Raw line mode (--psm 13): the layout step of Tesseract skips whole lines of some letters, and single line mode
    (--psm 7) returns nothing for lines that are stretched to justify them. Each line is read at the page resolution
    and again at SECOND_DPI, and the reading with the higher mean word confidence is kept.
    masks[i] lists boxes painted white in picture i, words taken from the text layer, so OCR cannot read them twice."""
    if not boxes:
        return []
    first = line_readings(path, n, boxes, dpi, timeout, langs, masks)
    second = line_readings(path, n, boxes, SECOND_DPI, timeout, langs, masks) if dpi != SECOND_DPI else first
    return [(b if b[0] and (not a[0] or b[1] > a[1]) else a)[0] for a, b in zip(first, second)]


NUMBER_TOKEN = re.compile(r"^[0-9\u0660-\u0669\u06f0-\u06f9]+$")


def numbers_in_order(text):
    """On a right-to-left line, a reference such as 2026/4471 made of separate words comes out as 4471 / 2026.
    A run number / number (/ number ...) is put back in page order. Numbers next to it stay where they are."""
    toks, out, i = text.split(" "), [], 0
    while i < len(toks):
        j = i
        while j + 2 < len(toks) and NUMBER_TOKEN.match(toks[j]) and toks[j + 1] == "/" and NUMBER_TOKEN.match(toks[j + 2]):
            j += 2
        if j > i:
            out += toks[i:j + 1][::-1]
            i = j + 1
        else:
            out.append(toks[i])
            i += 1
    return " ".join(out)


def across_rows(words, x):
    """Lines centered over the gutter (a link, an e-mail address, the signature): a word over the gutter, or the same
    script close together on both sides of it. A row of the two columns has English on one side, Arabic on the other."""
    def script(ws):
        t = " ".join(q[4] for q in ws)
        return count_arabic(t) > count_latin(t)
    rows = []
    for r in text_rows(words):
        left = [q for q in r if (q[0] + q[2]) / 2 < x]
        right = [q for q in r if (q[0] + q[2]) / 2 >= x]
        if any(q[0] < x - 2 and q[2] > x + 2 for q in r) or (
                left and right and script(left) == script(right) and min(q[0] for q in right) - max(q[2] for q in left) < 20):
            rows.append(r)
    return rows


def rows_text(path, n, rows, dpi, timeout, ocr_rows):
    """Text of each row, right to left for Arabic rows. Parts with Arabic letters of the rows in ocr_rows are read by
    OCR at the place the text layer gives. Words with a digit or a Latin letter (dates, numbers, references) are never
    read by OCR, they are taken from the text layer and painted out of the OCR pictures."""
    plan, boxes, masks = [], [], []
    for i, r in enumerate(rows):
        t = " ".join(q[4] for q in r)
        rtl = count_arabic(t) > count_latin(t) or i in ocr_rows
        parts = []
        for q in sorted(r, key=lambda q: -q[2] if rtl else q[0]):
            gap = (parts[-1][-1][0] - q[2]) if rtl and parts else (q[0] - parts[-1][-1][2]) if parts else None
            latin = bool(re.search(r"[A-Za-z0-9\u0660-\u0669\u06f0-\u06f9]", q[4]))    # a number, reference or address
            if gap is None or gap >= PART_GAP or latin or parts[-1][-1][5]:
                parts.append([q + (latin,)])
            else:
                parts[-1].append(q + (latin,))
        line = []
        kept = [q for p in parts if p[0][5] for q in p]
        for p in parts:
            pt = build_text(p, rtl)
            if i in ocr_rows and count_arabic(pt) and not p[0][5]:
                boxes.append((min(q[0] for q in p), min(q[1] for q in p), max(q[2] for q in p), max(q[3] for q in p)))
                masks.append([q[:4] for q in kept])
                line.append((len(boxes) - 1, pt))
            else:
                line.append((None, repair_arabic(pt)[0] if count_arabic(pt) else pt))
        plan.append((rtl, line))
    texts = read_lines(path, n, boxes, dpi, timeout, masks=masks)
    joined = [(rtl, " ".join((texts[k] if k is not None and texts[k] else t) for k, t in line)) for rtl, line in plan]
    return [numbers_in_order(t) if rtl else t for rtl, t in joined], len(boxes)


def lines_with_gaps(rows, texts):
    """Join row texts, with an empty line where the page has a gap (a new paragraph)."""
    out, prev = [], None
    for r, t in zip(rows, texts):
        y, height = min(q[1] for q in r), max(q[3] for q in r) - min(q[1] for q in r)
        if prev is not None and y - prev > 2.2 * max(height, 1):
            out.append("")
        out.append(t)
        prev = y
    return "\n".join(out)


def bilingual_page(path, n, w, h, timeout, langs, dpi, ocr_allowed, cfg=None):
    """Split an English and Arabic two-column page using word positions. Never reorders text on a guess.

    Centered lines that run over the gutter stay whole in a third part. When the Arabic text layer is garbled, every
    Arabic line is read by OCR at the place the text layer gives for it, so no line is lost and the order stays."""
    flags, warns = [], []
    words = bbox_words(path, n, timeout)
    x = find_gutter(words, w)
    if x is not None:
        across = across_rows(words, x)
        inside = {id(q) for r in across for q in r}
        cols = [q for q in words if id(q) not in inside]
        left = [wd for wd in cols if (wd[0] + wd[2]) / 2 < x]
        right = [wd for wd in cols if (wd[0] + wd[2]) / 2 >= x]
        lt, rt = " ".join(wd[4] for wd in left), " ".join(wd[4] for wd in right)
        if count_latin(lt) > count_arabic(lt) and count_arabic(rt) > count_latin(rt):
            eng_w, ara_w = left, right
        elif count_latin(rt) > count_arabic(rt) and count_arabic(lt) > count_latin(lt):
            eng_w, ara_w = right, left
        else:
            eng_w = None
        if eng_w is not None:
            eng = build_text(eng_w, rtl=False)
            ara, notes = repair_arabic(build_text(ara_w, rtl=True))
            flags += notes
            ara_rows, across = text_rows(ara_w), sorted(across, key=lambda r: min(q[1] for q in r))
            garbled = arabic_garbled(ara)
            redo = {i for i, r in enumerate(across) if count_arabic(" ".join(q[4] for q in r)) and
                    (garbled or line_garbled(repair_arabic(build_text(r, rtl=True))[0]))}
            if (garbled or redo) and not ocr_allowed:
                warns.append("arabic text quality low")
            if (garbled or redo) and ocr_allowed:
                charge(cfg)
                rows = ara_rows + across
                texts, count = rows_text(path, n, rows, dpi, timeout,
                                         (set(range(len(ara_rows))) if garbled else set()) | {len(ara_rows) + i for i in redo})
                if garbled:
                    ara = lines_with_gaps(ara_rows, texts[:len(ara_rows)])
                if (garbled and arabic_garbled(ara)) or any(line_garbled(texts[len(ara_rows) + i]) for i in redo):
                    warns.append("arabic text quality low")
                if count:
                    flags.append(f"arabic text layer unusable, line ocr used ({count} parts)")
                across_text = lines_with_gaps(across, texts[len(ara_rows):])
            else:
                across_text = lines_with_gaps(across, rows_text(path, n, across, dpi, timeout, set())[0]) if across else ""
            flags.append("bilingual columns separated")
            body = "#### English\n\n" + tidy(eng) + "\n\n#### Arabic\n\n" + tidy(ara)
            if across_text.strip():
                body += "\n\n#### Across both columns\n\n" + tidy(across_text)
            return body, "\n".join((tidy(eng), tidy(ara), tidy(across_text))), flags, warns
    # No clean split. If the Arabic layer is garbled, OCR the page, otherwise keep the layout.
    ara_only = [wd for wd in words if count_arabic(wd[4])]
    if arabic_garbled(repair_arabic(" ".join(wd[4] for wd in ara_only))[0]) and ocr_allowed:
        charge(cfg)
        otext, conf = ocr_pdf_page(path, n, langs, dpi, timeout)
        flags.append(f"arabic text layer unusable, page ocr used (confidence {conf})")
        warns.append("mixed-columns, ocr text")
        return tidy(otext), otext, flags, warns
    layout = pdftotext_page(path, n, timeout, layout=True)
    fixed, notes = repair_arabic(layout)
    flags += notes + ["mixed-columns, kept in layout"]
    warns.append("mixed-columns")
    return fence(tidy_layout(fixed)), fixed, flags, warns


def arabic_only_page(path, n, timeout):
    return build_text(bbox_words(path, n, timeout), rtl=True)


# ---------------------------------------------------------------- other formats

def single(body, engine, warnings=None, ocr=False, langs_text=None):
    text = langs_text if langs_text is not None else body
    langs = []
    if count_arabic(text) > 20:
        langs.append("ara")
    if count_latin(text) > 20:
        langs.append("eng")
    return {"engine": engine, "page_count": None, "ocr_pages": [1] if ocr else [],
            "pages": [{"n": None, "body": body, "plain": text, "flags": []}],
            "languages": langs, "warnings": warnings or []}


PICTURE_RE = re.compile(r"(word|xl|ppt)/media/[^/]+|Pictures/[^/]+")
PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")
PICTURE_MIN, PICTURE_MAX, PICTURE_COUNT = 3000, 20 * 1024 * 1024, 50      # bytes, bytes, pictures in one file


def picture_list(z):
    """Names of the pictures in an open Office file that may hold text. Tiny ones are icons."""
    return [i.filename for i in z.infolist() if PICTURE_RE.fullmatch(i.filename)
            and i.filename.lower().endswith(PICTURE_TYPES) and PICTURE_MIN <= i.file_size <= PICTURE_MAX]


def picture_count(path):
    with zipfile.ZipFile(path) as z:
        return min(PICTURE_COUNT, len(picture_list(z)))


def picture_texts(path, cfg):
    """File name of a picture in an Office file -> the text in it, for pictures that hold readable text."""
    texts, seen, warns = {}, {}, []
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as td:
        names = picture_list(z)
        if len(names) > PICTURE_COUNT:
            warns.append(f"only the first {PICTURE_COUNT} of {len(names)} pictures were read")
        for done, name in enumerate(names[:PICTURE_COUNT]):
            data = z.read(name)
            key = hashlib.sha256(data).digest()
            if key not in seen:
                file = Path(td) / ("picture" + Path(name).suffix.lower())
                file.write_bytes(data)
                try:
                    read = image_pages(file, cfg)
                except OutOfTime:
                    warns.append(out_of_time_pictures(done, min(len(names), PICTURE_COUNT)))
                    break
                except (subprocess.SubprocessError, ExtractionError) as e:
                    if getattr(e, "status", None) == "deferred":
                        raise
                    log.warning("picture %s in %s could not be read: %s", name, path, e)
                    read = []
                text = " ".join(re.sub(r"^```\w*$", "", t, flags=re.M) for t, c in read if c is not None and c >= 60)
                seen[key] = " ".join(text.split()) if len(re.findall(r"\w{2,}", text)) >= 3 else ""
            if seen[key]:
                texts[Path(name).name] = seen[key]
    return texts, warns


def picture_note(text):
    return f"[image: {text}]" if text else "[image]"


def add_picture_flag(res, count):
    if count:
        res["engine"] += " + tesseract"
        res["pages"][0]["flags"].append(f"text read from {count} pictures" if count > 1 else "text read from 1 picture")
    return res


class TableText(HTMLParser):
    """Rows and cells of one HTML table. A table inside a cell becomes text of that cell."""

    def __init__(self):
        super().__init__()
        self.rows, self.cell, self.depth, self.span = [], None, 0, 1

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.depth += 1
        elif self.depth == 1 and tag == "tr":
            self.rows.append([])
        elif self.depth == 1 and tag in ("td", "th") and self.rows:
            span = dict(attrs).get("colspan") or ""
            self.cell, self.span = [], min(int(span), SHEET_COLUMNS) if span.isdigit() and int(span) else 1
        if self.cell is not None and tag in ("p", "br", "li", "td", "th", "tr"):
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag == "table":
            self.depth -= 1
        elif self.depth == 1 and tag in ("td", "th") and self.cell is not None:
            self.rows[-1] += [" ".join("".join(self.cell).split()).replace("|", "\\|")] + [""] * (self.span - 1)
            self.cell = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def html_tables(text):
    """pandoc writes a table with merged cells or several paragraphs in a cell as raw HTML. Make it a pipe table."""
    out, start, depth, pos = [], 0, 0, 0
    for m in re.finditer(r"<(/?)table\b[^>]*>", text):
        depth += -1 if m.group(1) else 1
        if m.group(1) and depth == 0:
            parser = TableText()
            parser.feed(text[start:m.end()])
            rows = [r for r in parser.rows if any(r)]
            out += [text[pos:start], oldoffice.table_lines(rows)]
            pos = m.end()
        elif not m.group(1) and depth == 1:
            start = m.start()
        depth = max(depth, 0)
    return "".join(out) + text[pos:]


OFFICE_XML_BYTES = 8 * 1024 * 1024        # for charts, headers and lists. A slide may be larger
SLIDE_XML_BYTES = 64 * 1024 * 1024
CHART_COUNT = 100
CHART_ROWS = 1000


def office_xml(z, name, warns, needed=False):
    """needed: without this part the text would be missing, so the document fails instead of losing it quietly."""
    limit = SLIDE_XML_BYTES if needed else OFFICE_XML_BYTES
    try:
        info = z.getinfo(name)
        if info.file_size > limit:
            raise ValueError("XML too large")
        with z.open(info) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("XML too large")
        # Also detect declarations in UTF-16 parts.
        check = data.replace(b"\0", b"")
        if b"<!DOCTYPE" in check or b"<!ENTITY" in check:
            raise ValueError("DOCTYPE or ENTITY refused")
        root = ET.fromstring(data)
        for node in root.iter():
            node.tag = node.tag.rsplit("}", 1)[-1]
        return root
    except Exception as e:
        if needed:
            raise ExtractionError("corrupt", f"could not read {name}: {e}")
        warns.append(f"could not read {name}: {e}")
        return ET.Element("unreadable")


def relationships(z, part, warns):
    folder, file = posixpath.split(part)
    name = f"{folder}/_rels/{file}.rels"
    if name not in z.NameToInfo:
        return {}
    links = {}
    for rel in office_xml(z, name, warns).findall("Relationship"):
        if rel.get("TargetMode") != "External" and rel.get("Target"):
            links[rel.get("Id", len(links))] = posixpath.normpath(
                posixpath.join("/", folder, rel.get("Target"))).lstrip("/")
    return links


def page_text(root):
    lines, fields = [], []
    hidden = 0

    def own(p):
        """What stands in this paragraph itself. A text box in it has paragraphs of its own, which come later."""
        for child in p:
            if child.tag not in ("p", "Fallback"):
                yield child
                yield from own(child)

    for alternative in root.iter("AlternateContent"):      # the same text box again, for old programs
        for old in alternative.findall("Fallback"):
            old.clear()
    for p in root.iter("p"):
        runs = []
        for node in own(p):
            if node.tag == "fldChar":
                kind = next((v for k, v in node.items() if k.split("}")[-1] == "fldCharType"), None)
                if kind == "begin":
                    fields.append([])
                elif kind == "separate" and fields and fields[-1] is not None:
                    if re.match(r"\s*(PAGE|NUMPAGES|SECTIONPAGES)\b", "".join(fields[-1]), re.I):
                        fields[-1] = None
                        hidden += 1
                elif kind == "end" and fields:
                    if fields.pop() is None:
                        hidden -= 1
            elif node.tag == "instrText" and fields and fields[-1] is not None:
                fields[-1].append(node.text or "")
            elif node.tag == "t" and not hidden:
                runs.append(node.text or "")
            elif node.tag in ("tab", "br", "cr", "ptab"):
                runs.append(" ")
        line = " ".join("".join(runs).split())
        if any(c.isalnum() for c in line):
            lines.append(line)
    return "\n".join(lines)


def page_parts(z, warns):
    texts = {}
    for name in dict.fromkeys(relationships(z, "word/document.xml", warns).values()):
        if re.fullmatch(r"word/(header|footer)[^/]*\.xml", name):
            root = office_xml(z, name, warns)
            for field in root.iter("fldSimple"):
                order = next((v for k, v in field.items() if k.split("}")[-1] == "instr"), "")
                if re.match(r"\s*(PAGE|NUMPAGES|SECTIONPAGES)\b", order, re.I):
                    field.clear()
            value = page_text(root)
            if value:
                texts[value] = None
    return "\n\n### Top and bottom of the pages\n\n" + "\n\n".join(texts) if texts else ""


def pipe_cell(value):
    return " ".join(value.split()).replace("|", "\\|")


def chart_text(root, name, warns):
    title = root.find(".//title")
    label = "".join(n.text or "" for n in title.iter() if n.tag in ("t", "v")) if title is not None else ""
    rows = [["Series", "Category", "Value"]]
    warning = f"{name} truncated at {CHART_ROWS} rows"
    for series in root.iter("ser"):
        if len(rows) > CHART_ROWS:
            if warning not in warns:
                warns.append(warning)
            break
        tx = series.find("tx")
        legend = "".join(n.text or "" for n in tx.iter() if n.tag in ("t", "v")) if tx is not None else ""
        points = {}
        for axis in series:
            if axis.tag not in ("cat", "val", "xVal", "yVal"):
                continue
            column = int(axis.tag in ("val", "yVal"))
            for i, pt in enumerate(axis.iter("pt")):
                key = pt.get("idx", str(i))
                if key not in points and len(rows) + len(points) > CHART_ROWS:
                    if warning not in warns:
                        warns.append(warning)
                    break
                pair, value = points.setdefault(key, ["", ""]), pipe_cell(pt.findtext("v", ""))
                # a category can have levels, such as month and year: the inner one comes first in the file
                pair[column] = f"{value}, {pair[column]}" if column == 0 and pair[0] else value
        if legend and not points and len(rows) <= CHART_ROWS:
            points["0"] = ["", ""]
        legend = pipe_cell(legend)
        for pair in points.values():
            rows.append([legend] + pair)
            legend = ""
    if len(rows) == 1 and not label:
        if root.tag != "unreadable":
            warns.append(f"no readable data in {name}")
        return ""
    return f"**Chart: {label.strip() or 'Untitled'}**\n\n" + oldoffice.table_lines(rows)


def charts(z, names, warns, seen):
    for name in names:
        if name in seen or not re.fullmatch(r"(ppt|word|xl)/charts/chart[^/]*\.xml", name):
            continue
        if len(seen) >= CHART_COUNT:
            warning = f"only the first {CHART_COUNT} charts were read"
            if warning not in warns:
                warns.append(warning)
            break
        seen.add(name)
        table = chart_text(office_xml(z, name, warns), name, warns)
        if table:
            yield table


def end_charts(z, folder, warns):
    prefix = "\n\n### Charts"
    for table in charts(z, (n for n in z.namelist() if n.startswith(folder)), warns, set()):
        yield prefix + "\n\n" + table
        prefix = ""


def extract_pandoc(path, cfg):
    ext = Path(path).suffix.lower()
    fmt = {".docx": "docx", ".odt": "odt", ".rtf": "rtf", ".html": "html", ".htm": "html"}[ext]
    out = run(["pandoc", "--sandbox", "-f", fmt, "-t", "gfm", "--wrap=none", str(path)],
              cfg["per_file_timeout"]).decode("utf-8", "replace")
    texts, warns = picture_texts(path, cfg) if ext in (".docx", ".odt") else ({}, [])

    def picture(m):
        return picture_note(texts.get(Path(m.group(1)).name))

    out = re.sub(r"!\[[^\]]*\]\(([^)\s]*)[^)]*\)", picture, out)
    out = re.sub(r"<img\s[^>]*?src=\"([^\"]*)\"[^>]*>", picture, out)
    if ext == ".docx":
        with zipfile.ZipFile(path) as z:
            out += page_parts(z, warns)
            out += "".join(end_charts(z, "word/", warns))
    return add_picture_flag(single(tidy(html_tables(out)), "pandoc", warns), len(texts))


SHEET_COLUMNS = 100
SHEET_ROWS = 100_000      # per sheet. The text budget below is what really bounds a workbook
WORKBOOK_BYTES = 20 * 1024 * 1024


def workbook_text(sheets, max_rows, pictures=None, charts_path=None):
    """Budget UTF-8 output across all sheets, including headings and picture notes."""
    from itertools import islice
    parts, warns = [], []
    remaining = WORKBOOK_BYTES
    count = 0

    def append(text):
        nonlocal remaining
        size = len(text.encode("utf-8"))
        if size > remaining:
            warns.append("workbook truncated at the text limit")
            return False
        parts.append(text)
        remaining -= size
        return True

    for title, columns, rows in sheets:
        if not append(("\n\n" if parts else "") + f"### Sheet: {title}\n\n"):
            break
        if columns > SHEET_COLUMNS:
            warns.append(f"sheet {title} truncated at {SHEET_COLUMNS} columns")
        width = min(columns, SHEET_COLUMNS)
        header = True
        for number, row in enumerate(islice(rows, max_rows + 1)):
            if number == max_rows:
                warns.append(f"sheet {title} truncated at {max_rows} rows")
                break
            cells = ["" if v is None else str(v).replace("|", "\\|").replace("\n", " ").strip()
                     for v in row[:width]]
            if not any(cells):
                continue
            line = "| " + " | ".join(cells) + " |"
            if not append(line + "\n|" + "---|" * width if header else "\n" + line):
                return single("".join(parts), "openpyxl" if pictures else "xlrd", warns)
            header = False
        if header and not append("(empty)"):
            break
    else:
        if pictures:
            texts, more = pictures()
            warns.extend(more)
            for text in texts.values():
                prefix = "" if count else "\n\n### Pictures in this workbook"
                if not append(prefix + "\n\n" + picture_note(text)):
                    break
                count += 1
        if charts_path and Path(charts_path).is_file():
            with zipfile.ZipFile(charts_path) as z:
                for block in end_charts(z, "xl/", warns):
                    if not append(block):
                        break
    result = single("".join(parts), "openpyxl" if pictures else "xlrd", warns)
    return add_picture_flag(result, count) if pictures else result


def extract_xlsx(path, cfg, max_rows=SHEET_ROWS):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        # max_column is None when the file does not say how wide a sheet is. Then read 100 columns without a warning
        sheets = ((ws.title, ws.max_column or SHEET_COLUMNS,
                   ws.iter_rows(max_col=min(ws.max_column or SHEET_COLUMNS, SHEET_COLUMNS), values_only=True))
                  for ws in wb.worksheets)
        return workbook_text(sheets, max_rows, lambda: picture_texts(path, cfg), path)
    finally:
        wb.close()


def extract_xls(path, cfg, max_rows=SHEET_ROWS):
    import xlrd
    wb = xlrd.open_workbook(path, on_demand=True)

    def row(sh, n):
        values = sh.row_values(n, 0, min(sh.ncols, SHEET_COLUMNS))
        for i, value in enumerate(values):
            kind = sh.cell(n, i).ctype
            if kind == xlrd.XL_CELL_DATE:
                try:
                    date = xlrd.xldate_as_datetime(value, wb.datemode)
                    values[i] = date.time() if 0 <= value < 1 else date
                except (ValueError, OverflowError, TypeError):
                    pass
            elif kind == xlrd.XL_CELL_BOOLEAN:
                values[i] = bool(value)
            elif kind == xlrd.XL_CELL_ERROR:
                values[i] = xlrd.error_text_from_code.get(value, value)
        return values

    def sheets():
        for i in range(wb.nsheets):
            sh = wb.sheet_by_index(i)
            yield sh.name, sh.ncols, (row(sh, n) for n in range(sh.nrows))
            wb.unload_sheet(i)

    try:
        return workbook_text(sheets(), max_rows)
    finally:
        wb.release_resources()


def slide_order(z, names, warns):
    part = "ppt/presentation.xml"
    if part not in z.NameToInfo:
        return names
    root = office_xml(z, part, warns)
    links = relationships(z, part, warns)
    ordered = []
    for slide in root.findall("sldIdLst/sldId"):
        rid = next((v for k, v in slide.items() if k.endswith("}id")), None)
        target = links.get(rid)
        if links and target not in z.NameToInfo:
            raise ExtractionError("corrupt", f"the slide {target or rid} is missing in the file")
        if target and target not in ordered:
            ordered.append(target)
    if not ordered:
        warns.append("the order of the slides could not be read")
        return names
    return ordered          # any other slide in the file was deleted by its author


def slide_paragraphs(root):
    paras = []
    stack = [root]
    while stack:
        item = stack.pop()
        if item.tag == "tbl":
            rows = []
            for row in item.findall("tr"):
                cells = []
                for cell in row.findall("tc"):
                    merged = any(cell.get(k) in ("1", "true") for k in ("hMerge", "vMerge"))
                    value = "" if merged else " ".join(
                        "".join(t.text or "" for t in p.iter("t")) for p in cell.iter("p"))
                    cells.append(pipe_cell(value))
                rows.append(cells)
            if rows:
                paras.append(oldoffice.table_lines(rows))
        elif item.tag == "p":
            line = "".join(" " if t.tag == "br" else t.text or "" for t in item.iter() if t.tag in ("t", "br")).strip()
            if line:
                paras.append(line)
        elif item.tag not in ("fld", "Fallback"):      # Fallback: the same shape again, for old programs
            stack.extend(reversed(item))
    return paras


def extract_pptx(path, cfg):
    texts, warns = picture_texts(path, cfg)
    with zipfile.ZipFile(path) as z:
        files = set(z.namelist())
        names = [n for n in files if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", n)]
        def slide_number(name):
            digits = Path(name).stem.removeprefix("slide").lstrip("0")
            return len(digits), digits, name

        names.sort(key=slide_number)
        pages, seen = [], set()
        for i, name in enumerate(slide_order(z, names, warns), 1):
            root = office_xml(z, name, warns, needed=True)
            if root.tag != "sld":
                raise ExtractionError("corrupt", f"{name} is not a slide")
            paras = slide_paragraphs(root)
            linked = relationships(z, name, warns).values()
            paras.extend(charts(z, linked, warns, seen))
            paras += [picture_note(texts[Path(t).name]) for t in linked if "/media/" in t and Path(t).name in texts]
            for notes in linked:
                if notes in files and "/notesSlides/" in notes:
                    root = office_xml(z, notes, warns)
                    for field in root.iter("fld"):
                        field.clear()
                    said = slide_paragraphs(root)
                    paras += ["**Speaker notes:** " + "\n\n".join(said)] if said else []
            pages.append("\n\n".join(paras))
    return add_picture_flag(slides(pages, "pptx-xml", warns), len(texts) if pages else 0)


def slides(bodies, engine, warns):
    pages = [{"n": i, "body": body, "plain": body, "flags": []} for i, body in enumerate(bodies, 1)]
    res = {"engine": engine, "page_count": len(pages), "pages": pages, "ocr_pages": [],
           "languages": [], "warnings": warns, "unit": "Slide"}
    alltext = "\n".join(p["plain"] for p in pages)
    res["languages"] = [l for l, c in (("ara", count_arabic(alltext)), ("eng", count_latin(alltext))) if c > 20]
    return res


def real_type(path):
    """The ending that fits the content of a file named .doc or .ppt. Many are a newer format under an old name."""
    with open(path, "rb") as f:
        start = f.read(1024)
    if start.startswith(b"PK"):
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
        except zipfile.BadZipFile:
            return None
        return next((ext for part, ext in (("word/document.xml", ".docx"), ("ppt/presentation.xml", ".pptx"),
                                           ("xl/workbook.xml", ".xlsx")) if part in names), None)
    start = start.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    if start.startswith(b"{\\rtf"):
        return ".rtf"
    return ".html" if re.match(rb"<(!doctype html|html|\?xml[^>]*>\s*<html)", start) else None


def old_office(read, path):
    try:
        return read(Path(path).read_bytes())
    except oldoffice.Locked:
        raise ExtractionError("encrypted", "protected by a password")
    except oldoffice.TooOld as e:
        raise ExtractionError("unsupported", f"{e}. Save it in a current format")
    except (oldoffice.Damaged, IndexError, struct.error, RecursionError) as e:
        raise ExtractionError("corrupt", f"cannot be read as an Office 97 to 2003 file: {e}")


def extract_doc(path, cfg):
    body, notes = old_office(oldoffice.doc_text, path)
    return single(tidy("\n\n".join([body] + [f"{title}\n\n{text}" for title, text in notes])), "docweb doc reader")


def extract_ppt(path, cfg):
    pages = ["\n\n".join(shown + (["**Speaker notes:** " + "\n\n".join(said)] if said else []))
             for shown, said in old_office(oldoffice.ppt_slides, path)]
    return slides(pages, "docweb ppt reader", [])


def extract_eml(path, cfg):
    with open(path, "rb") as fh:
        msg = email.message_from_binary_file(fh, policy=email.policy.default)
    head = [f"**{k}:** {msg.get(k, '')}" for k in ("From", "To", "Cc", "Date", "Subject") if msg.get(k)]
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        content = body.get_content()
        if body.get_content_type() == "text/html":
            try:
                content = run(["pandoc", "--sandbox", "-f", "html", "-t", "gfm", "--wrap=none"], cfg["per_file_timeout"],
                              content.encode("utf-8")).decode("utf-8", "replace")
                content = html_tables(content)
            except Exception:
                content = re.sub(r"<[^>]+>", " ", content)
        text = content
    atts = [a.get_filename() for a in msg.iter_attachments() if a.get_filename()]
    parts = ["\n".join(head), tidy(text)]
    if atts:
        parts.append("**Attachments (not converted):** " + ", ".join(atts))
    return single("\n\n".join(parts), "email")


def charge(cfg, count=1):
    if cfg and "_remaining" in cfg:
        if not count or count > cfg["_remaining"]:
            raise ExtractionError("deferred", "Unknown page count or daytime OCR limit reached")
        cfg["_remaining"] -= count


def image_count(path, limit):
    """Inspect the snapshot before Tesseract. Follow TIFF directories without decoding pixels."""
    with open(path, "rb") as stream:
        head = stream.read(32)
        if head.startswith((b"\xff\xd8\xff", b"BM")):
            return 1
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            stream.seek(12)
            frames = 0
            while chunk := stream.read(8):
                if len(chunk) != 8:
                    return None
                if chunk[:4] in (b"VP8 ", b"VP8L", b"ANMF"):
                    frames += 1
                if frames > limit:
                    return None
                size = int.from_bytes(chunk[4:], "little")
                stream.seek(size + size % 2, 1)
            return frames
        if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 13:
            stream.seek(13)
            flags = head[10]
            frames = 0
            if flags & 128:
                stream.seek(6 << (flags & 7), 1)
            while marker := stream.read(1):
                if marker == b";":
                    return frames
                if marker == b"!":
                    stream.read(1)
                elif marker == b",":
                    descriptor = stream.read(9)
                    if len(descriptor) != 9 or frames >= limit:
                        return None
                    frames += 1
                    flags = descriptor[-1]
                    if flags & 128:
                        stream.seek(6 << (flags & 7), 1)
                    stream.read(1)
                else:
                    return None
                while block := stream.read(1):
                    if not block[0]:
                        break
                    stream.seek(block[0], 1)
            return None
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            stream.seek(8)
            while chunk := stream.read(8):
                if chunk[4:] == b"IDAT":
                    return 1
                if chunk[4:] == b"acTL":
                    return int.from_bytes(stream.read(4), "big")
                stream.seek(int.from_bytes(chunk[:4], "big") + 4, 1)
            return None
        if head[:4] not in (b"II*\0", b"MM\0*"):
            return None
        order = "little" if head.startswith(b"II") else "big"
        offset, seen = int.from_bytes(head[4:8], order), set()
        while offset:
            if offset in seen or len(seen) >= limit:
                return None
            seen.add(offset)
            stream.seek(offset)
            entries = int.from_bytes(stream.read(2), order)
            stream.seek(entries * 12, 1)
            link = stream.read(4)
            if not entries or len(link) != 4:
                return None
            offset = int.from_bytes(link, order)
        return len(seen)


def image_pages(path, cfg):
    """(text, confidence) of every page of an image file, read through a PDF of the same pixels like a scanned PDF."""
    langs, dpi, timeout = cfg["ocr"]["languages"], int(cfg["ocr"]["dpi"]), cfg["per_file_timeout"]
    with tempfile.TemporaryDirectory() as td:
        count = None
        if "_remaining" in cfg:
            count = image_count(path, cfg["_remaining"])
            charge(cfg, count)
        base = Path(td) / "image"
        run(["tesseract", str(path), str(base), "-l", langs, "--dpi", str(dpi), "pdf"], timeout)
        pdf = base.with_suffix(".pdf")
        actual = pdf_info(pdf, timeout)[0]
        if count is not None and actual > count:
            charge(cfg, actual - count)
        return [ocr_pdf_page(pdf, n, langs, dpi, timeout) for n in range(1, actual + 1)]


def extract_image(path, cfg, ocr_allowed=True):
    if not ocr_allowed:
        raise ExtractionError("deferred", "needs OCR outside the OCR window")
    read = image_pages(path, cfg)
    many, low = len(read) > 1, int(cfg["ocr"].get("low_confidence", 70))
    res = single("\n".join(t for t, _ in read), "tesseract", [], ocr=True)      # languages of the whole file
    res["pages"] = []
    for n, (text, conf) in enumerate(read, 1):
        body = tidy(text)
        if conf is not None and conf < low:
            res["warnings"].append((f"page {n} " if many else "") + f"low ocr confidence {conf}")
        res["pages"].append({"n": n if many else None, "body": body, "plain": re.sub(r"^```\w*$", "", body, flags=re.M),
                             "flags": [f"ocr confidence {conf}"]})
    if many:
        res["page_count"], res["ocr_pages"] = len(read), list(range(1, len(read) + 1))
    return res


def extract(path, kind, cfg, ocr_allowed=True):
    if kind == "pdf":
        return extract_pdf(path, cfg, ocr_allowed)
    if kind == "pandoc":
        return extract_pandoc(path, cfg)
    if kind == "xlsx":
        return extract_xlsx(path, cfg)
    if kind == "xls":
        return extract_xls(path, cfg)
    if kind == "pptx":
        return extract_pptx(path, cfg)
    if kind == "doc":
        return extract_doc(path, cfg)
    if kind == "ppt":
        return extract_ppt(path, cfg)
    if kind == "eml":
        return extract_eml(path, cfg)
    if kind == "image":
        return extract_image(path, cfg, ocr_allowed)
    raise ExtractionError("unsupported", f"no engine for {kind}")


def check_tools():
    missing = [t for t in ("pdfinfo", "pdfimages", "pdftotext", "pdftoppm", "tesseract", "pandoc") if not shutil.which(t)]
    return missing
