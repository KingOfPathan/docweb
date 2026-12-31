"""Web page for status, documents, search and admin controls.

Standard library only (no web framework, no external scripts, fonts or CDNs), so it keeps working
offline and is not affected by third-party package updates. The web container has read-only
access to the register, library and shares. Its only writes go to the folder of the control database
(users, sessions, commands, audit trail) and its own error log beside it.
"""
import collections
import datetime
import functools
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import assess, errorlog
from .common import UnsafeFile, open_regular, regular_bytes
from .common import (ASCII_DIGITS, HARAKAT_RE, OUT_SUFFIX, PROBLEMS, READY, SKIP_DIRS, SKIP_FILE_PREFIXES, SUPPORTED, TYPE_GROUPS, UNSUPPORTED, VERSION, WAITING,
                     clean_path, file_types,
                     collection_for_yaml, config_errors, config_path, contained, is_text, iso, load_config, read_place, setup_dir,
                     library_clash, library_places, normalise_for_search, on_mount, own_ids, inside_own, is_own, smb_path,
                     source_for_rel, validate_collections, stop_cleanly)
from .health import overdue, worker_health
from .output import pages_from_markdown
from .register import Register, SearchIndex, control_db, forms, make_snippet, query_terms, to_fts_query
from .relations import Finder

SESSION_HOURS = 12
FAILED = {}          # "ip:<addr>" or "user:<name>" -> (count, first_ts) for login throttling
FAILED_MAX = 10000   # kept in memory: past this, expired entries go, then the oldest
ZIP_LOCK = threading.Lock()
TEST = {}            # the last test report: since, done, parts, problem. Gone after a restart
TEST_LOCK = threading.Lock()
TEST_WAIT = 240      # seconds the reading service has to answer with its live trial
PAGE_TIMES = {p: collections.deque(maxlen=200) for p in ("/", "/documents", "/search", "/doc", "/connections", "/problems", "/live", "/admin")}
FAILED_LOCK = threading.Lock()      # the page answers in many threads at once
TLS = False          # True only once the socket really speaks TLS
DUMMY_HASH = None


def forget_failures(now_t):
    """FAILED stays bounded, also when many addresses or names are tried. Call with FAILED_LOCK held."""
    if len(FAILED) <= FAILED_MAX:
        return
    for k in [k for k, (_, first) in FAILED.items() if now_t - first >= 300]:
        del FAILED[k]
    for k in sorted(FAILED, key=lambda k: FAILED[k][1])[:max(0, len(FAILED) - FAILED_MAX)]:
        del FAILED[k]


def token_hash(token):
    """Session tokens are stored hashed, so a copy of control.db cannot be used to sign in."""
    return hashlib.sha256(token.encode()).hexdigest()


class NotPermitted(Exception):
    pass

STATUS_LABEL = {
    "success": "Done", "success_with_warnings": "Done with warnings", "skipped_existing": "Existing copy kept",
    "queued": "Waiting", "queued_force": "Waiting (forced)", "retry": "Will retry", "deferred": "Waiting for night OCR",
    "failed": "Failed", "encrypted": "Password protected", "corrupt": "Corrupt", "unsupported": "Unsupported type",
    "too_large": "Too large", "orphan": "Source deleted", "detached": "Excluded or folder no longer configured",
}


def hash_password(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${h.hex()}"


def check_password(pw, stored):
    try:
        _, n, r, p, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
                ".woff2": "font/woff2", ".ico": "image/x-icon"}
STATIC = {p.name: (p.read_bytes(), STATIC_TYPES[p.suffix])          # read once at start: no path from a request is opened
          for p in (Path(__file__).parent / "static").iterdir() if p.suffix in STATIC_TYPES}

APP_NAME = "DocWeb"          # shown on every page and in the browser tab
E = html.escape
SUGGEST = "data-suggest autocomplete='off' aria-label='Search all documents'"      # app.js lists matching file names while typing

# What each problem means for the person who has to fix it, in the order shown.
PROBLEM_HELP = (
    ("failed", "Conversion failed several times. Open the document to check it, then retry."),
    ("encrypted", "Save a copy without the password in the same folder. It is picked up at the next scan."),
    ("corrupt", "The file cannot be opened. Replace it with a good copy, then it is converted again."),
    ("too_large", "The file is over the size limit. Split it, or ask for the limit to be raised."),
    ("unsupported", "This file type is not converted. Save it as PDF or a current Office format."),
    ("retry", "A try failed. It runs again by itself."),
    ("success_with_warnings", "A text copy exists, but some pages need care. Check them against the original."),
)

EVENT_LABEL = {
    "converted": "Converted", "excluded": "Excluded, removed from search", "kept_existing": "Kept the hand-made copy of", "moved": "Followed a move",
    "source_deleted": "Original deleted", "new": "Found", "changed": "Changed, converting again",
    "changed_during_conversion": "Changed while being read", "scan_error": "Folder not scanned",
    "scan_incomplete": "Folder partly unreadable", "retire_held": "Deletions held", "error": "Error",
    "read_error": "Could not read", "name_unreadable": "Name cannot be read", "encrypted": "Password protected", "corrupt": "Corrupt file",
    "unsupported": "Unsupported type", "too_large": "Too large", "validate": "Copies checked",
    "command": "Admin action", "config_error": "Setting refused", "metadata_repaired": "Header repaired",
    "library_moved": "Text copies moved", "version_kept": "Kept an edited text copy", "library_problem": "Place for text copies",
}

COMMAND_LABEL = {
    "pause": "Pause", "resume": "Resume", "rescan": "Scan now", "retry_failed": "Retry failed documents",
    "validate": "Check all copies", "self_test": "Test report", "reprocess": "Convert again", "allow_retire": "Allow deletions once",
    "set_collections": "Change folders",
}

NOTICES = {
    "sent": "Request sent. The converter acts on it within about 20 seconds, or after the files it is working on.",
    "added": "Folder added. Conversion starts after the converter's next check.",
    "saved": "Settings saved. The converter applies them within about 20 seconds.",
    "placed": "Place saved. The converter moves the text copies there after its next check.",
    "removed": "Collection removed. Its originals and text copies stay where they are.",
}


def when(ts):
    """'20:41' for today, '16 Dec 20:41' for this year, otherwise with the year."""
    try:
        t = datetime.datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return ""
    today = datetime.date.today()
    if t.date() == today:
        return f"{t:%H:%M}"
    return f"{t.day} {t:%b %H:%M}" if t.year == today.year else f"{t.day} {t:%b %Y %H:%M}"


def plural(n, one, many=None):
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def total(counts, keys):
    return sum(counts.get(k, 0) for k in keys)


def time_left_text(reg, collection, progress):
    """From what was converted in the last hour. None while it cannot be told: during the reading, a pause, or too early."""
    if collection in (progress or {}).get("reading", {}) or (progress or {}).get("phase") == "paused":
        return None
    waiting = total(reg.counts(collection), ("queued", "queued_force"))
    if not waiting:
        return None
    count, span = reg.con.execute(
        "SELECT COUNT(*), MAX(unixepoch(ts)) - MIN(unixepoch(ts)) FROM "
        "(SELECT ts, action, collection FROM events ORDER BY id DESC LIMIT 20000) "
        "WHERE collection=? AND action='converted' AND unixepoch(ts) BETWEEN unixepoch('now')-3600 AND unixepoch('now')",
        (collection,)).fetchone()
    if count < 20 or span < 600:
        return None
    minutes = waiting * span / (count - 1) / 60
    if minutes < 60:
        estimate = f"{max(1, round(minutes))} min"
    elif minutes < 1440:
        estimate = f"{round(minutes / 60)} h"
    else:
        estimate = plural(round(minutes / 1440), "day")
    return f"about {estimate} left"


def tile_text(reg, name, counts, progress):
    ready, waiting = total(counts, READY), total(counts, WAITING)
    if not progress or not waiting:
        text = plural(ready, "document")
        if waiting:
            text += f", {waiting:,} waiting"
    else:
        full = ready + waiting + total(counts, PROBLEMS)
        text = f"{ready:,} of {full:,} ready"
        if estimate := time_left_text(reg, name, progress):
            text += ", " + estimate
        if night := counts.get("deferred"):
            text += "<br>" + plural(night, "long scan") + (" waits" if night == 1 else " wait") + " for the night"
    if name in progress.get("reading", {}):
        text += f"<br>reading files, {int(progress['reading'][name]['files']):,} so far"
    return text


def age_seconds(ts):
    return max(0, int(time.time() - datetime.datetime.fromisoformat(ts).timestamp()))


def duration(seconds):
    """'14 s', '2 min 14 s', '1 h 2 min'. app.js has the same rule, so that the time goes on between two answers."""
    minutes, s = divmod(int(seconds), 60)
    h, m = divmod(minutes, 60)
    return " ".join(f"{n} {unit}" for n, unit in ((h, "h"), (m, "min"), (0 if h else s, "s")) if n) or "0 s"


def elapsed(ts):
    seconds = age_seconds(ts)
    return f"<span data-seconds='{seconds}'>{duration(seconds)}</span>"


def stuck(progress, kind):
    if kind != "bad" and progress.get("phase", "idle") not in ("idle", "paused") and progress.get("moved"):
        seconds = age_seconds(progress["moved"])
        if seconds > 600:
            limit = int(APP.cfg["per_document_timeout"])
            return (f"<p class='note warn'>No progress for {seconds // 60} minutes. "
                    f"One document may take about {duration(limit)}, then DocWeb goes on with the next.</p>")
    return ""


def pill(status):
    kind = ("bad" if status in PROBLEMS else "warn" if status in ("success_with_warnings", "retry") else
            "wait" if status in WAITING else "ok" if status in READY else "off")
    return f"<span class='pill {kind}'>{E(STATUS_LABEL.get(status, status))}</span>"


def bar(counts):
    """Share of ready, waiting and problem documents. SVG attributes, so no inline styles are needed."""
    parts = [("ok", total(counts, READY)), ("wait", total(counts, WAITING)), ("bad", total(counts, PROBLEMS))]
    full = sum(n for _, n in parts)
    x, out = 0.0, []
    for kind, n in parts:
        if n:
            w = 100 * n / full
            out.append(f"<rect class='{kind}' x='{x:.2f}' y='0' width='{w:.2f}' height='1'/>")
            x += w
    return f"<svg class='bar' viewBox='0 0 100 1' preserveAspectRatio='none' aria-hidden='true'>{''.join(out)}</svg>"


FILE_KIND = {".pdf": "pdf", ".docx": "word", ".odt": "word", ".rtf": "word", ".doc": "word", ".xlsx": "grid", ".xls": "grid",
             ".xlsm": "grid", ".xlsb": "grid", ".pptx": "slides", ".ppt": "slides", ".eml": "mail", ".msg": "mail", ".html": "web", ".htm": "web",
             ".jpg": "image", ".jpeg": "image", ".png": "image", ".tif": "image", ".tiff": "image",
             ".bmp": "image", ".webp": "image", ".gif": "image", ".jfif": "image", ".jp2": "image"}

# kind -> (heading on a document, heading on the connections page)
RELATION = {
    "mentions": "Mentions", "mentioned_by": "Mentioned by", "same": "Identical files",
    "edition": "Other editions", "similar": "Similar content",
}


def icon(name):
    return f"<svg class='icon' aria-hidden='true'><use href='/static/icons.svg?v={VERSION}#{name}'/></svg>"


def file_icon(r):
    ext = (r["ext"] or "").lower()
    return f"<span class='file {FILE_KIND.get(ext, 'other')}' aria-hidden='true'>{E(ext.lstrip('.')[:4].upper())}</span>"


def q_(value):
    return urllib.parse.quote(str(value), safe="")


def way(text):
    """Direction and language of a piece of a document, so that a screen reader changes its voice for Arabic."""
    letters = [c for c in text if c.isalpha()]
    return "dir='auto'" + (" lang='ar'" if sum("\u0600" <= c <= "\u06ff" or "\ufb50" <= c <= "\ufeff" for c in letters) * 2 > len(letters) else "")


def table(heads, rows, empty):
    if not rows:
        return f"<p class='empty'>{empty}</p>"
    return ("<div class='scroll'><table><thead><tr>" + "".join(f"<th scope='col'>{h}</th>" for h in heads)
            + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>")


def update_rows():
    """The latest updates, from the file deploy/update.py writes beside the settings."""
    try:
        lines = config_path().with_name("updates.jsonl").read_text("utf-8").splitlines()[-10:]
    except (OSError, UnicodeDecodeError):
        return []
    rows = []
    for line in reversed(lines):
        try:
            e = json.loads(line)
            what = f"{'Undo' if e['action'] == 'undo' else 'Update'} from {e['from']} to {e['to']}"
            result = {"ok": "Done", "taken back": f"Did not start, {e['from']} was put back"}.get(e["result"], "Failed")
            if e["result"] in ("pending", "complete", "healthy"):
                result = e["result"].capitalize() + " · " + e["backup"]
            rows.append(f"<tr><td>{E(when(e['time']))}</td><td>{E(what)}</td><td>{E(result)}</td></tr>")
        except (ValueError, KeyError, TypeError):
            continue
    return rows


def check(name, label, on):
    return f"<label class='check'><input type='checkbox' name='{name}' value='1'{' checked' if on else ''}> {label}</label>"


def type_field(value):
    """One field to type file types in, or to pick one from the list."""
    names = list(dict.fromkeys(["pdf", "word", "excel", "powerpoint", "image", "email", *(e[1:] for e in SUPPORTED)]))
    return (f"<label>File type<input name='type' list='types' value='{E(value)}' placeholder='All types' autocomplete='off' autocapitalize='off'"
            " spellcheck='false'></label><datalist id='types'>" + "".join(f"<option value='{n}'></option>" for n in names) + "</datalist>")


def type_error(wrong):
    """What to tell a person who typed a file type that finds nothing."""
    text = "".join(f"DocWeb does not read {E(w)} files. " if "." + w.lstrip("*.") in UNSUPPORTED else f"DocWeb does not know the file type {E(w[:40])}. "
                   for w in wrong[:5])
    return (f"<p class='note warn' role='alert'>{text}Write an ending such as pdf or docx, several with a comma between them, or one of the words "
            f"{', '.join(n for n in TYPE_GROUPS if '.' + n not in SUPPORTED)}. Leave the field empty to look in all documents.</p>")


def copy_button(text, label="Copy"):
    return f"<button type='button' class='copy' data-copy='{E(text)}'>{label}</button>"


def loose(term):
    """Pattern for a term that also matches the Arabic spellings search treats as equal."""
    same = {"ا": "[اأإآٱ]", "ي": "[يى]", "ه": "[هة]"}
    return "".join((same.get(c) or re.escape(c)) + (HARAKAT_RE.pattern + "*" if "\u0600" < c < "\u06ff" else "")
                   for c in normalise_for_search(term))


@functools.lru_cache(maxsize=50_000)
def name_key(path):
    """A path as it is compared with typed words. A file name cannot hold a slash, so 1/2022 finds 1-2022."""
    return normalise_for_search(path).translate(ASCII_DIGITS).replace("/", "-")


def name_words(query):
    """As query_terms, but a half-typed number such as 1/ keeps its slash."""
    return [w for t in query_terms(query, lambda t: re.sub(r"^\W+|[^\w/-]+$", "", t)) for w in name_key(t).split()]


def mark(text, query):
    """Escaped text with the searched words highlighted."""
    terms = sorted({loose(f) for t in query_terms(query) for f in forms(t)}, key=len, reverse=True)
    if not terms:
        return E(text)
    parts = re.split("(" + "|".join(terms) + ")", text, flags=re.I)
    return "".join(f"<mark>{E(p)}</mark>" if i % 2 else E(p) for i, p in enumerate(parts))


# ------------------------------------------------------------------ folders

def to_share_rel(raw):
    """'Share/Folder' from what a person pastes: a Windows path (\\\\server\\Share\\Folder), a TrueNAS path
    (/mnt/Pool/Share/Folder) or a path that is already relative."""
    p = re.sub(r"^(file|smb):(?=//)", "", str(raw).strip().strip('"').replace("\\", "/"), flags=re.I)
    if re.match(r"[A-Za-z]:(/|$)", p):
        raise ValueError(f"{p[:2].upper()} is a drive letter that only your computer knows. Paste the network path, which starts with "
                         f"\\\\{APP.cfg['smb_host']}\\")
    host_root = APP.cfg["shares_host_root"].rstrip("/") + "/"
    if p.startswith("//"):
        p = p[2:].partition("/")[2]
    elif p.startswith(host_root):
        p = p[len(host_root):]
    rel = real_case(clean_path(p))
    if any(x in SKIP_DIRS or x.startswith(".") for x in rel.split("/")):
        raise ValueError("Hidden folders, snapshots, recycle bins and the folders that DocWeb makes cannot be chosen.")
    return rel


def real_case(rel):
    """The path as it is written on the NAS. Windows accepts any capitals, the register does not."""
    at, parts = Path(APP.cfg["shares_root"]), rel.split("/")
    for i, part in enumerate(parts):
        try:
            names = os.listdir(at)
        except OSError:
            break
        if part not in names:
            parts[i] = next((n for n in names if is_text(n) and n.casefold() == part.casefold()), part)
        at = at / parts[i]
    return "/".join(parts)


def mount_lines(rel):
    """Compose volume lines (worker, web) that give both containers access to one more folder."""
    line = f"{APP.cfg['shares_host_root'].rstrip('/')}/{rel}:/shares/{rel}".replace("$", "$$")
    return "- " + json.dumps(line, ensure_ascii=False), "- " + json.dumps(line + ":ro", ensure_ascii=False)


def place_name(at, name):
    """The place of the library copies as a person knows it."""
    return f"<code>{E(smb_path(APP.cfg, at + '/' + name))}</code>" if at else "the Text Library"


def overlap(cols, rel):
    """(collection name, inside, message) if a folder is, lies inside or contains a configured folder."""
    me = rel.casefold() + "/"
    for c in cols:
        for s_ in c["sources"]:
            other = s_["path"].casefold() + "/"
            if me.startswith(other):
                return c["name"], True, f"This folder is already converted as part of {c['name']}."
            if other.startswith(me):
                return c["name"], False, f"A folder inside this one ({s_['path']}) already belongs to {c['name']}."
    return None


OWN_FOLDER = "This folder belongs to DocWeb itself and cannot be converted."
SYSTEM_DIRS = {"ix-applications", "ix-apps", "lost+found"}      # of TrueNAS, not shown when a whole pool is shared


def survey(base, seconds=2.0):
    """Quick count of what a folder holds, so a wrong choice is visible before it is made.
    ponytail: stops after a time limit and says so. Count in the worker if exact numbers are ever needed."""
    end = time.monotonic() + seconds
    out = {"docs": 0, "unsupported": 0, "copies": 0, "complete": True}
    own = own_ids(APP.cfg)
    for dirpath, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
                   and not os.path.islink(os.path.join(dirpath, d)) and not is_own(os.path.join(dirpath, d), own)]
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if fn.startswith(SKIP_FILE_PREFIXES) or fn.startswith("."):
                continue
            if fn.endswith(OUT_SUFFIX):
                out["copies"] += 1
            elif ext in SUPPORTED:
                out["docs"] += 1
            elif ext in UNSUPPORTED:
                out["unsupported"] += 1
        if time.monotonic() > end:
            out["complete"] = False
            break
    return out


def note_error(exc, step, hide=(), **facts):
    """Write an error of the web page down. The log gets the number and the place, never what was typed."""
    folder = errorlog.web_place(APP.state) if APP else None
    if folder is None:
        return "-"
    number = errorlog.record(folder, "web", exc, hide, step=step, next="shown to the user", **facts)
    web_log(f"ERROR {number} {type(exc).__name__} on {step}")
    print(f"web error {number} {type(exc).__name__} on {step}", file=sys.stderr, flush=True)
    return number


def web_log(line):
    try:
        errorlog.append(errorlog.web_place(APP.state) / "web.log", f"{iso()} {line}")
    except OSError as e:
        print(f"web.log cannot be written: {e}", file=sys.stderr, flush=True)


class App:
    def __init__(self):
        self.cfg = load_config()
        self.state = self.cfg["state_dir"]
        self.ctl = None
        self.cfg_mtime = self._mtime()

    @staticmethod
    def _mtime():
        try:
            return config_path().stat().st_mtime
        except OSError:
            return None

    def reload(self):
        """Pick up collection changes made by the worker, so permissions follow the current settings."""
        m = self._mtime()
        if m != self.cfg_mtime and m != getattr(self, "cfg_bad", None):
            try:
                self.cfg, self.cfg_mtime = load_config(), m
            except OSError as e:          # could not be read just now: keep the last good settings, try again next time
                print(f"Settings not reloaded: {e}", flush=True)
            except (SystemExit, Exception) as e:      # a typo while the page runs: keep the last good settings
                self.cfg_bad = m          # read again once the file changes
                print(f"Settings not reloaded: {e}", flush=True)

    def control(self):
        return control_db(self.state)

    def register(self):
        return Register(self.state, readonly=True)


APP = None
GATE = None            # answers everything until DocWeb is set up and its worker runs (ftc/setup.py)
SETUP_CODE = None      # set while there is no user. Shown only in the log
# these cover every collection
ADMIN_ONLY = {"/live", "/admin", "/reports", "/report", "/folders", "/folders/add", "/folders/place", "/errorlog", "/whats-new", "/test", "/test/report"}
PROJECT = "https://github.com/KingOfPathan/docweb"
CHANGELOG = Path(__file__).parents[1] / "CHANGELOG.md"
DOCS = Path(__file__).parents[1] / "docs"
# what the page Guides offers: name in the address -> file under docs, title, text. Nothing else can be asked for
GUIDES = {
    "walkthrough": ("pdf/DocWeb Walkthrough.pdf", "Walkthrough", "A guided tour with pictures, from the first sign in to daily use."),
    "technical": ("pdf/DocWeb Technical document.pdf", "Technical document",
                  "How DocWeb works inside, its limits, security and all settings. For administrators."),
    "how-it-works": ("images/20-how-it-works.png", "How DocWeb works", "From saving a document to finding it, in four steps."),
    "collections": ("images/21-collections.png", "Collections", "Folders form collections, and collections decide who can read what."),
    "new-file": ("images/22-from-file-to-search.png", "A new file", "What happens until you can search it."),
    "app": ("images/19-app.png", "The parts of DocWeb", "What the web page and the worker read and write."),
    "scan": ("images/23-cycle.png", "One file in a scan", "The checks before a text copy is written."),
    "pdf-page": ("images/24-pdf-page.png", "A page of a PDF", "How DocWeb decides how to read it."),
}


def changelog_html():
    try:
        notes = html.escape(CHANGELOG.read_text(encoding="utf8"))
    except OSError:
        return "<p>The release notes are unavailable.</p>"

    def link(m):
        label, url = m.groups()
        return f"<a href='{url}'>{label}</a>" if url.startswith(("https://", "#")) else label

    out = []
    releases = re.split(r"^## ", notes, flags=re.M)[1:]
    if not any(r.split()[0] == VERSION for r in releases if r.strip()):
        out.append(f"<h2>{VERSION} <small>This version</small></h2><p>No release notes yet.</p>")
    for i, release in enumerate(releases):
        if i == 5:
            out.append("<details><summary>Older versions</summary>")
        title, _, body = release.partition("\n")
        mark = " <small>This version</small>" if title.split(" ")[0] == VERSION else ""
        out.append(f"<h2>{title}{mark}</h2>")
        depth = 0
        for line in body.splitlines() + [""]:
            item = re.match(r"( *)- ", line)
            level = min(depth + 1, len(item[1]) // 2 + 1) if item else 0
            if level < depth:
                out.append("</li></ul>" * (depth - level))
            if item:
                out.append("<ul><li>" if level > depth else "</li><li>")
                line = line[item.end():]
            depth = level
            if line.strip():
                line = re.sub(r"\[([^]]+)\]\(([^)]+)\)", link, line)
                line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
                line = re.sub(r"`([^`]+)`", r"<code>\1</code>", line)
                out.append(line if item else f"<p>{line}</p>")
    if len(releases) > 5:
        out.append("</details>")
    return "".join(out)


def copy_slice(path, want=None, part=0):
    """Keep one bounded section even for a single line without page headings."""
    import io
    limit = 65536
    heading = re.compile(r"(?:#{2,4} (?:Page|Slide) (\d{1,9})(?: of \d+)?|--- Page (\d{1,9}) ---)\s*$")

    def sections(reader):
        page, piece, size, lines = None, 0, 0, []
        start = True
        while line := reader.readline(limit):
            match = heading.fullmatch(line) if start else None
            start = line.endswith("\n")
            if match or size >= limit:
                text = "".join(lines)
                generated = text.startswith("---\n") and '\nprocessor: "ftc ' in text
                if page is not None or piece or (text.strip() and not (match and generated)):
                    yield (page, piece), text
                page, piece = (int(match[1] or match[2]), 0) if match else (page, piece + 1)
                size, lines = 0, []
            lines.append(line)
            size += len(line)
        yield (page, piece), "".join(lines)

    previous = None
    with open_regular(path) as stream:
        chunks = sections(io.TextIOWrapper(stream, encoding="utf-8", errors="replace"))
        for key, text in chunks:
            if key == (want, part) or (want is None and previous is None and not part):
                following = next(chunks, (None, ""))[0]
                return text, previous, following
            previous = key
    return "Page unavailable.", previous, None



class Server(ThreadingHTTPServer):
    turned_away = 0

    def __init__(self, *args, **kwargs):
        import threading
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            Server.turned_away += 1
            try:
                request.settimeout(1)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\n"
                                b"Content-Type: text/plain\r\n\r\nbusy, try again")
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):        # a browser that went away, or no TLS: nothing to report
            super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = "ftc"
    sys_version = ""
    timeout = 60          # a connection that sends nothing, or takes nothing, is closed

    # -------------------------------------------------------------- plumbing

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        if TLS:          # every answer, also redirects and errors
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def ip(self):
        return self.client_address[0]

    def send(self, body, status=200, ctype="text/html; charset=utf-8", headers=None):
        """body is text, bytes or an open file. A file is sent in pieces, so its size does not matter for the memory."""
        is_file = hasattr(body, "read")
        data = body.encode("utf-8") if isinstance(body, str) else body
        size = os.fstat(body.fileno()).st_size if is_file else len(data)
        head = {"Content-Type": ctype, "Content-Length": str(size), "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "same-origin",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'self'; form-action 'self'; base-uri 'none'",
                "Cache-Control": "no-store"}
        head.update(headers or {})
        self.send_response(status)
        for k, v in head.items():
            self.send_header(k, v)
        self.end_headers()
        if not is_file:
            self.wfile.write(data)
            return
        while size > 0 and (piece := body.read(min(size, 1 << 18))):
            self.wfile.write(piece)
            size -= len(piece)
        if size:
            self.close_connection = True          # the file became shorter meanwhile

    def back(self, f, default):
        """Redirect target from the form, limited to a path on this site."""
        b = f.get("back", "")
        return b if b.isprintable() and b.startswith("/") and not b.startswith("//") and "\\" not in b else default

    def redirect(self, to, headers=None):
        self.send_response(303)
        self.send_header("Location", to)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def audit(self, user, action, detail=""):
        con = APP.control()
        con.execute("INSERT INTO audit (ts, username, ip, action, detail) VALUES (?,?,?,?,?)",
                    (iso(), user, self.ip(), action, detail[:1000]))
        con.commit()

    def session(self):
        c = re.search(r"(?:^|;)\s*ftc_session=([\w-]+)", self.headers.get("Cookie", ""))     # other apps on this address set cookies too
        if not c:
            return None
        con = APP.control()
        s = con.execute("SELECT s.*, u.role, u.collections FROM sessions s JOIN users u ON u.username=s.username"
                        " WHERE token=? AND u.disabled=0", (token_hash(c[1]),)).fetchone()
        if not s or s["expires"] < iso():
            return None
        return s

    def form(self):
        n = self.headers.get("Content-Length", "")
        raw = self.rfile.read(min(int(n), 1_000_000) if n.isdecimal() and len(n) < 20 else 0).decode("utf-8", "replace")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def allowed(self, s):
        names = [c["name"] for c in APP.cfg["collections"]]
        if s["collections"] == "*":
            return names
        own = [x.strip() for x in s["collections"].split(",")]
        return [n for n in names if n in own]

    def page(self, s, title, body, status=200, lead="", actions="", live=False, query="", notice="", above="", hero="", mark_="", headers=None):
        v = f"?v={VERSION}"
        head = (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{E(title)} - {APP_NAME}</title>"
                "<meta name='viewport' content='width=device-width, initial-scale=1'>"
                f"<link rel='icon' href='/static/favicon.ico{v}' sizes='16x16 24x24 32x32 48x48 64x64'><link rel='stylesheet' href='/static/app.css{v}'>"
                f"<script src='/static/app.js{v}' defer></script></head>")
        if s is None:
            return self.send(f"{head}<body class='gate'><main>{body}</main></body></html>", status, headers=headers)
        names = self.allowed(s)
        bad = APP.register().con.execute(
            f"SELECT COUNT(*) FROM files WHERE collection IN ({','.join('?' * len(names))})"
            f" AND status IN ({','.join('?' * len(PROBLEMS))})", (*names, *PROBLEMS)).fetchone()[0] if names else 0
        links = [("/", "home", "Home"), ("/documents", "folder", "Browse"), ("/connections", "link", "Connections"),
                 ("/problems", "alert", "Problems" + (f" <b>{bad:,}</b>" if bad else "")), ("/guides", "book", "Guides")]
        if s["role"] == "admin":
            links += [("/folders", "add", "Folders"), ("/admin", "gear", "System")]
        here = "/" + urllib.parse.urlparse(self.path).path.strip("/").split("/")[0]
        here = {"/doc": "/documents", "/report": "/admin", "/reports": "/admin", "/live": "/admin", "/whats-new": "/admin", "/test": "/admin"}.get(here, here)
        nav = "".join(f"<a href='{u}'{' aria-current=page' if u == here else ''}>{icon(i)}<span>{t}</span></a>" for u, i, t in links)
        find = "" if hero or here == "/search" else (
            "<header class='head'><form class='find' action='/search' role='search'>" + icon("search") +
            f"<input name='q' type='search' value='{E(query)}' {SUGGEST} placeholder='Search all documents'></form></header>")
        opened = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("collection", [""])[0]
        shelf = "".join(f"<a class='{self.colour(n)}' href='/documents?collection={q_(n)}'{' aria-current=true' if n == opened else ''}>"
                        f"{icon('folder')}<span>{E(n)}</span></a>" for n in names[:15])
        if shelf:
            shelf = f"<nav class='shelf' aria-label='Collections'><p>Collections</p>{shelf}</nav>"
        heading = hero or (f"<div class='top'><div>{above}<h1>{mark_}<span>{E(title)}</span></h1>{lead}</div>"
                           f"<div class='actions'>{actions}</div></div>")
        self.send(
            f"{head}<body class='app'><a class='skip' href='#main'>Skip to content</a><div class='side'>"
            f"<a class='brand' href='/'>{icon('web')}<b>{APP_NAME}</b><span>{E(APP.cfg['company'])}</span></a><nav class='menu' aria-label='Main'>{nav}</nav>{shelf}"
            f"<form class='who' method='post' action='/logout'>{self.csrf(s)}<span>{E(s['username'])}</span>"
            f"<button class='link'>Sign out</button></form></div><div class='pane'>{find}"
            f"<main id='main'{' data-live' if live else ''}>{heading}"
            + (f"<p class='note ok' role='status'>{E(notice)}</p>" if notice else "")
            + f"{body}</main></div></body></html>", status)

    @staticmethod
    def csrf(s):
        return f"<input type='hidden' name='csrf' value='{s['csrf']}'>"

    def command_button(self, s, cmd, label, cls="", back="/admin", **args):
        hidden = "".join(f"<input type='hidden' name='{k}' value='{E(str(v))}'>" for k, v in args.items())
        return (f"<form class='inline' method='post' action='/admin/command'>{self.csrf(s)}{hidden}"
                f"<input type='hidden' name='command' value='{cmd}'><input type='hidden' name='back' value='{E(back)}'>"
                f"<button class='{cls}'>{label}</button></form>")

    def problem_page(self, s, title, text, back, status=400):
        """An error a person can act on, instead of a blank page with one line."""
        self.page(s, title, f"<p class='note bad' role='alert'>{E(text)}</p>"
                  f"<p><a class='button' href='{E(back)}'>Go back</a></p>", status)

    # -------------------------------------------------------------- routing

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        gate = GATE
        if gate and not url.path.startswith("/static/") and url.path != "/favicon.ico":
            try:
                return gate.get(self, url, q)
            except (ConnectionError, TimeoutError):
                self.close_connection = True
                return
        if not gate:
            APP.reload()
        if url.path == "/healthz":
            h = worker_health(APP.cfg)
            return self.send(json.dumps(h), 200 if h["status"] in ("ok", "paused") else 503, "application/json")
        if url.path.startswith("/static/") or url.path == "/favicon.ico":          # browsers also ask for the second on their own
            item = STATIC.get(url.path.removeprefix("/static/").removeprefix("/"))
            if item is None:
                return self.send("Not found", 404, "text/plain")
            return self.send(item[0], ctype=item[1], headers={"Cache-Control": "max-age=86400"})
        if url.path in ("/login", "/setup"):
            first = first_run()
            if first != (url.path == "/setup"):
                return self.redirect("/setup" if first else "/login")
            return self.setup_form() if first else self.login_form()
        s = self.session()
        if not s:
            return self.redirect("/login")
        routes = {"/": self.dashboard, "/live": self.live_page, "/documents": self.documents, "/doc": self.doc, "/text": self.text,
                  "/original": self.original, "/search": self.search, "/problems": self.problems,
                  "/reports": self.reports, "/connections": self.connections, "/report": self.report, "/admin": self.admin,
                  "/folders": self.folders, "/folders/add": self.folder_add, "/folders/place": self.folder_place, "/suggest": self.suggest, "/errorlog": self.error_log,
                  "/whats-new": self.whats_new, "/test": self.test_page, "/test/report": self.test_report, "/guides": self.guides, "/guide": self.guide}
        fn = routes.get(url.path)
        if not fn:
            return self.problem_page(s, "Page not found", "This address does not exist.", "/", 404)
        if url.path in ADMIN_ONLY and s["role"] != "admin":
            return self.problem_page(s, "Administrators only", "Your account cannot open this page.", "/", 403)
        try:
            start = time.monotonic()
            fn(s, q)
            if url.path in PAGE_TIMES:
                PAGE_TIMES[url.path].append(time.monotonic() - start)
        except (ConnectionError, TimeoutError):      # the browser went away, for example while a large file was sent
            self.close_connection = True
        except (NotPermitted, UnsafeFile, ValueError, OverflowError):
            self.problem_page(s, "Not found", "This does not exist, or your account cannot open it.", "/", 404)
        except Exception as e:      # noqa: BLE001 - details go to the log, not to the browser
            number = note_error(e, url.path, q.values())
            self.problem_page(s, "Something went wrong", f"The error was logged with the number {number}. Try again, or tell your administrator"
                              " this number.", "/", 500)

    def do_POST(self):
        try:
            self.post()
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:      # noqa: BLE001 - details go to the log, not to the browser
            number = note_error(e, "the form " + urllib.parse.urlparse(self.path).path, getattr(self, "sent", {}).values())
            self.send(f"Something went wrong. The error was logged with the number {number}.", 500, "text/plain")

    def post(self):
        url = urllib.parse.urlparse(self.path)
        f = self.sent = self.form()
        if gate := GATE:
            return gate.post(self, url, f)
        APP.reload()
        if url.path == "/login":
            return self.login(f)
        if url.path == "/setup":
            return self.first_user(f)
        s = self.session()
        if not s or not hmac.compare_digest(f.get("csrf", "").encode(), s["csrf"].encode()):
            return self.login_form("Your session has ended. Sign in and try again.", 403)
        if url.path == "/logout":
            con = APP.control()
            con.execute("DELETE FROM sessions WHERE token=?", (s["token"],))
            con.commit()
            self.audit(s["username"], "logout")
            return self.redirect("/login", {"Set-Cookie": "ftc_session=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if TLS else "")})
        if s["role"] != "admin":
            return self.send("Forbidden", 403, "text/plain")
        if url.path == "/admin/command":
            return self.run_command(s, f)
        if url.path == "/admin/collections":
            return self.collections_post(s, f)
        if url.path == "/test/run":
            return self.test_run(s)
        return self.send("Not found", 404, "text/plain")

    # -------------------------------------------------------------- auth

    def login_form(self, msg="", status=200):
        error = f"<p class='note bad' role='alert'>{E(msg)}</p>" if msg else ""
        self.page(None, "Sign in", "<form class='login' method='post' action='/login'><p class='brand'>" + icon("web") + f"<b>{APP_NAME}</b>"
                  f"<span>{E(APP.cfg['company'])}</span></p>{error}"
                  "<label for='u'>User name</label><input id='u' name='username' autocomplete='username' required autofocus>"
                  "<label for='p'>Password</label><input id='p' name='password' type='password' autocomplete='current-password' required>"
                  "<button type='button' class='link' data-show='p' hidden>Show password</button>"
                  "<button class='primary'>Sign in</button>"
                  "<p class='hint'>Forgot your password? Ask your administrator.</p></form>", status)

    def setup_form(self, msg="", status=200, user=""):
        error = f"<p class='note bad' role='alert'>{E(msg)}</p>" if msg else ""
        self.page(None, "First start", "<form class='login' method='post' action='/setup'><p class='brand'>" + icon("web") + f"<b>{APP_NAME}</b>"
                  f"<span>{E(APP.cfg['company'])}</span></p>{error}"
                  "<p>Make the first administrator. The code shows that you manage this machine.</p>"
                  "<label for='c'>Code from the log</label><input id='c' name='code' autocomplete='off' aria-describedby='ch' required autofocus>"
                  "<p class='hint' id='ch'>In TrueNAS: Apps, docweb, Workloads, the log of docweb-web. Every restart makes a new code.</p>"
                  f"<label for='u'>User name</label><input id='u' name='username' maxlength='100' autocomplete='username' value='{E(user)}' required>"
                  "<label for='p'>Password, at least 10 characters</label><input id='p' name='password' type='password' minlength='10' autocomplete='new-password' required>"
                  "<label for='p2'>The same password again</label><input id='p2' name='again' type='password' autocomplete='new-password' required>"
                  "<button class='primary'>Start using DocWeb</button></form>", status)

    def first_user(self, f):
        """The first user. Possible only while there is none, and only with the code from the log."""
        global SETUP_CODE
        if not first_run():
            return self.redirect("/login")
        with FAILED_LOCK:
            cnt, first = FAILED.get("setup", (0, time.time()))
        if time.time() - first >= 300:
            cnt, first = 0, time.time()
        if cnt >= 10:
            return self.setup_form("Too many attempts. Wait 5 minutes.", 429)
        user = f.get("username", "").strip()
        code = re.sub(r"[^0-9a-z]", "", f.get("code", "").lower())
        if not hmac.compare_digest(code.encode(), SETUP_CODE.replace("-", "").encode()):
            with FAILED_LOCK:
                cnt, first = FAILED.get("setup", (0, time.time()))
                if time.time() - first >= 300:
                    cnt, first = 0, time.time()
                FAILED["setup"] = (cnt + 1, first)
            return self.setup_form("This code is not right. Look at the newest lines of the log.", 403, user)
        if not user or len(user) > 100 or not user.isprintable():
            return self.setup_form("Type a user name.", 400)
        if len(f.get("password", "")) < 10 or f["password"] != f.get("again"):
            return self.setup_form("The passwords must be the same and have at least 10 characters.", 400, user)
        con = APP.control()
        done = con.execute("INSERT INTO users (username, pw_hash, role, collections, created) SELECT ?,?,'admin','*',datetime('now')"
                           " WHERE NOT EXISTS (SELECT 1 FROM users)", (user, hash_password(f["password"]))).rowcount
        con.commit()
        if done:
            SETUP_CODE = None
            self.audit(user, "first_administrator")
        self.login(f)

    def login(self, f):
        global DUMMY_HASH
        user = f.get("username", "").strip()[:100]
        keys = [f"ip:{self.ip()}", f"user:{user.casefold()}"]
        now_t = time.time()
        with FAILED_LOCK:
            blocked = False
            for k in keys:
                cnt, first = FAILED.get(k, (0, now_t))
                if now_t - first >= 300:
                    FAILED.pop(k, None)
                elif cnt >= (5 if k.startswith("user:") else 30):     # one address can be a whole office
                    blocked = True
        if blocked:
            self.audit(user, "login_blocked")
            return self.login_form("Too many attempts. Wait 5 minutes.")
        con = APP.control()
        u = con.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE AND disabled=0"
                        " ORDER BY username=? DESC", (user, user)).fetchone()
        if DUMMY_HASH is None:
            DUMMY_HASH = hash_password(secrets.token_hex(8))
        ok = check_password(f.get("password", ""), u["pw_hash"] if u else DUMMY_HASH) and u is not None
        if not ok:
            with FAILED_LOCK:
                for k in keys:
                    cnt, first = FAILED.get(k, (0, now_t))
                    FAILED[k] = (cnt + 1, first if cnt else now_t)
                forget_failures(now_t)
            self.audit(user, "login_failed")
            return self.login_form("Wrong user or password.")
        with FAILED_LOCK:
            for k in keys:
                FAILED.pop(k, None)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        exp = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
        con.execute("INSERT INTO sessions (token, username, csrf, created, expires) VALUES (?,?,?,?,?)",
                    (token_hash(token), u["username"], csrf, iso(), exp))
        con.execute("DELETE FROM sessions WHERE expires < ?", (iso(),))
        con.commit()
        self.audit(u["username"], "login")
        secure = "; Secure" if TLS else ""
        self.redirect("/", {"Set-Cookie": f"ftc_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_HOURS * 3600}{secure}"})

    # -------------------------------------------------------------- pages

    def worker_state(self, s, reg, progress=None, counts=None):
        """(kind, headline, sentence) about the converter."""
        hb = reg.get_state("heartbeat") or {}
        age = None
        if hb.get("ts"):
            age = (datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(hb["ts"])).total_seconds()
        queue = int(hb.get("queue") or 0)
        if counts is not None:          # fresher than the sign of life, and only what this user may see
            queue = sum(total(c, WAITING) for c in counts.values())
        waiting = plural(queue, "document")
        if age is None or age >= 180:
            seen = f"Last sign of life: {when(hb['ts'])}. " if hb.get("ts") else ""
            return "bad", "Not responding", seen + "Check that the docweb-worker container is running on the NAS."
        if any(overdue(APP.cfg, reg)):
            return "warn", "Needs attention", "A folder is overdue for a complete scan."
        if progress is None:
            progress = reg.get_state("progress") or {}
        phase = progress.get("phase", "idle")
        if hb.get("paused") or phase == "paused":
            return "warn", "Paused", f"{waiting} waiting. Nothing is converted until it is resumed."
        cur = self.current_name(s, hb)
        if cur != "-":
            return "ok", "Converting", f"{cur}. {waiting} waiting."
        if progress.get("running"):
            return "ok", "Converting", self.current_name(s, {"current": progress["running"][0]})
        if progress.get("reading") or phase != "idle":
            return "ok", "Running", "Reading files." if progress.get("reading") or phase == "reading" else phase[0].upper() + phase[1:] + "."
        if queue:
            return "ok", "Running", f"{waiting} waiting. Long scans are read overnight."
        return "ok", "Up to date", "Every document found so far has been handled."

    def alerts(self, s, reg):
        out, admin, mine = [], s["role"] == "admin", self.allowed(s)
        if admin:
            for err in APP.cfg.get("config_errors", []):
                out.append(f"<div class='note bad'><p><b>A folder setting was refused.</b> {E(err)}</p></div>")
            for r in reg.con.execute("SELECT key, value FROM state WHERE key LIKE 'library_problem:%' AND value!='null'"):
                out.append(f"<div class='note bad'><p><b>{E(r['key'].split(':', 1)[1])}:</b> {E(json.loads(r['value']))}.</p></div>")
        for r in reg.con.execute("SELECT key, value FROM state WHERE value!='null' AND"
                                 " (key LIKE 'identity_block:%' OR key LIKE 'retire_hold:%')"):
            kind, name = r["key"].split(":", 1)
            if name not in mine:
                continue
            button = ""
            if kind == "identity_block":
                text = (f"<b>{E(name)} is stopped.</b> Its records do not match the folders set for it, so nothing in it is "
                        "converted or removed.")
                if admin:
                    text += " Run <code>migrate-register</code> in the worker container, first without <code>--confirm</code> (docs/TECHNICAL.md, section 6.4)."
            else:
                info = json.loads(r["value"]) or {}
                text = (f"<b>{plural(int(info.get('count') or 0), 'original')} disappeared from {E(name)} at once</b>"
                        f" ({E(when(info.get('ts')))}). No text copy was touched, in case the folder is only offline.")
                if admin:
                    text += " If the originals were deleted on purpose, allow it once."
                    button = self.command_button(s, "allow_retire", "They were deleted on purpose", back="/", collection=name)
            out.append(f"<div class='note bad'><p>{text}</p>{button}</div>")
        since = (datetime.datetime.now().astimezone() - datetime.timedelta(days=1)).isoformat(timespec="seconds")
        for e in reg.con.execute("SELECT collection, action, COUNT(*) n, MAX(detail) detail FROM events WHERE level='ERROR'"
                                 " AND action!='retire_held' AND ts >= ? GROUP BY collection, action", (since,)):
            if e["collection"] in mine or (e["collection"] is None and admin):
                label = EVENT_LABEL.get(e["action"], e["action"].replace("_", " ")).lower()
                out.append(f"<div class='note warn'><p><b>{E(e['collection'] or 'System')}: {E(label)}</b>, "
                           f"{plural(e['n'], 'time')} in the last 24 hours. {E((e['detail'] or '')[:300])}</p></div>")
        return "".join(out)

    def dashboard(self, s, q):
        reg, names, admin = APP.register(), self.allowed(s), s["role"] == "admin"
        counts = {n: reg.counts(n) for n in names}
        ready = sum(total(c, READY) for c in counts.values())
        progress = reg.get_state("progress") or {}
        kind, head, text = self.worker_state(s, reg, progress, counts)
        more = " <a href='/live'>Watch it live</a> · <a href='/admin'>Open System</a>" if admin else ""
        state = f"<p class='status {kind}'><b>{E(head)}.</b> <bdi>{E(text)}</bdi>{more}</p>"
        hero = ("<section class='hero'><h1>What are you looking for?</h1><form action='/search' role='search'>" + icon("search") +
                f"<input name='q' type='search' {SUGGEST} placeholder='A word, a &quot;phrase&quot; or a document number'>"
                f"<button class='primary'>Search</button></form>{self.recent(s)}"
                f"<p>{plural(ready, 'document')} ready to search, in English and Arabic</p></section>")
        body = [self.alerts(s, reg)]
        if admin:
            body.append(stuck(progress, kind))
        if admin:
            nxt = reg.get_state("next_scan")
            due = when(datetime.datetime.fromtimestamp(nxt).isoformat()) if nxt else "due now"
            oldest = reg.con.execute("SELECT MIN(updated) FROM files WHERE status IN "
                                     "('queued','queued_force','deferred','retry')").fetchone()[0]
            body.append(f"<p>Next scan {E(due)}. Oldest waiting since {E(when(oldest) or 'none')}.</p>")
            for path, info in overdue(APP.cfg, reg):
                body.append(f"<p class='note warn'>Needs attention. {E(path)}. Last complete scan "
                            f"{E(when(info.get('complete')) or 'never')}. {E(info.get('error') or '')}</p>")
        busy = kind != "ok" or progress.get("phase", "idle") != "idle"
        if busy:
            body.append(state)
        tiles = "".join(
            f"<li><a class='tile {self.colour(n)}' href='/documents?collection={q_(n)}'>{icon('folder')}<b dir='auto'>{E(n)}</b>"
            f"<span>{tile_text(reg, n, c, progress)}</span></a></li>"
            for n, c in counts.items())
        none = ("No folders yet. <a href='/folders/add'>Add the first folder</a> and its documents become searchable." if admin
                else "No collection is shared with you yet. Ask your administrator.")
        body.append("<h2>Collections</h2>" + (f"<ul class='tiles'>{tiles}</ul>" if tiles else f"<p class='empty'>{none}</p>"))
        new = self.ready_rows(reg, names, "ORDER BY first_seen DESC, id DESC LIMIT 8")
        seen, opened = set(), []
        for a in APP.control().execute("SELECT detail FROM audit WHERE username=? AND action='view_document' ORDER BY id DESC LIMIT 100",
                                       (s["username"],)):
            coll = next((n for n in names if a["detail"].startswith(n + "/")), None)
            r = reg.get(coll, a["detail"][len(coll) + 1:]) if coll and a["detail"] not in seen else None
            seen.add(a["detail"])
            if r and len(opened) < 8:
                opened.append(r)
        body.append("<div class='pair'><section><h2>Opened by you</h2>"
                    + self.doc_list(opened, "Documents you open are listed here, so you can return to them.")
                    + "</section><section><h2>New in the library</h2>" + self.doc_list(new, "Nothing has been converted yet.")
                    + "</section></div>")
        if not busy:
            body.append(state)
        self.page(s, "Home", "".join(body), live=True, hero=hero, notice=NOTICES.get(q.get("m"), ""))

    @staticmethod
    def colour(name):
        """One of eight colours per collection, by its place in the settings."""
        names = [c["name"] for c in APP.cfg["collections"]]
        return f"c{names.index(name) % 8}" if name in names else "c0"

    @staticmethod
    def ready_rows(reg, names, rest):
        if not names:
            return []
        return reg.con.execute(f"SELECT * FROM files WHERE collection IN ({','.join('?' * len(names))})"
                               f" AND status IN ({','.join('?' * len(READY))}) {rest}", (*names, *READY)).fetchall()

    def doc_list(self, rows, empty):
        if not rows:
            return f"<p class='empty'>{empty}</p>"
        return "<ul class='docs'>" + "".join(f"<li>{self.row_link(r)}</li>" for r in rows) + "</ul>"

    def current_name(self, s, hb):
        cur = hb.get("current")
        if isinstance(cur, dict) and cur.get("collection") in self.allowed(s):
            return cur.get("path") or "-"
        if isinstance(cur, str) and s["role"] == "admin":
            return cur          # heartbeat written by 1.0.0
        return "-" if not cur else "A document in another collection"

    def row_link(self, r, extra="", page=None):
        """File type, name and place of a document. The whole row is the link."""
        folder, _, name = r["rel_path"].rpartition("/")
        at = f"&amp;page={page}" if page else ""
        return (f"<a class='docline' href='/doc?id={r['id']}{at}'>{file_icon(r)}<span><b dir='auto'>{E(name)}</b>"
                f"<small dir='auto'>{E(r['collection'])}{' / ' + E(folder) if folder else ''}</small>{extra}</span></a>")

    def crumbs(self, collection="", folder=""):
        out = ["<a href='/documents'>All collections</a>"]
        if collection:
            out.append(f"<a href='/documents?collection={q_(collection)}'>{E(collection)}</a>")
        parts = folder.split("/") if folder else []
        out += [f"<a href='/documents?collection={q_(collection)}&amp;folder={q_('/'.join(parts[:i + 1]))}'>{E(x)}</a>"
                for i, x in enumerate(parts)]
        return f"<nav class='crumbs' aria-label='Folder path'>{'<i>/</i>'.join(out)}</nav>"

    def documents(self, s, q):
        """Folders like in Explorer. With a filter set, a flat list of everything below the open folder."""
        reg, names = APP.register(), self.allowed(s)
        coll = q.get("collection") if q.get("collection") in names else ""
        folder = q.get("folder", "").strip("/") if coll else ""
        status, name_filter = q.get("status", ""), q.get("name", "").strip()
        page_no = max(1, int(q.get("p", "1") or 1))
        kind = q.get("type", "").strip(" ,;")
        types, wrong = file_types(kind)
        filtered = bool(kind) or any(q.get(k) for k in ("name", "status", "ocr", "arabic"))
        body, rows, tiles = [], [], ""
        if not coll and not filtered:
            tiles = "".join(f"<li><a class='tile {self.colour(n)}' href='/documents?collection={q_(n)}'>{icon('folder')}<b>{E(n)}</b>"
                            f"<span>{plural(sum(v for k, v in reg.counts(n).items() if k not in ('orphan', 'detached')), 'document')}</span></a></li>"
                            for n in names)
        elif names:
            sql, args = f"SELECT * FROM files WHERE collection IN ({','.join('?' * len(names))})", list(names)
            for on, cond, *value in ((coll, "collection=?", coll), (status, "status=?", status),
                                     (q.get("ocr"), "ocr_pages IS NOT NULL AND ocr_pages != '[]'"),
                                     (q.get("arabic"), "languages LIKE '%ara%'")):
                if on:
                    sql += f" AND {cond}"
                    args += value
            if status not in ("orphan", "detached"):
                sql += " AND status NOT IN ('orphan','detached')"
            rows = reg.con.execute(sql + (" ORDER BY mtime DESC, id" if q.get("sort") == "new" else " ORDER BY rel_path COLLATE NOCASE"),
                                   args).fetchall()
            if name_filter:
                want = name_words(name_filter)
                rows = [r for r in rows if want and all(w in name_key(r["rel_path"]) for w in want)]
            if kind:
                rows = [r for r in rows if r["rel_path"].lower().endswith(types) and not wrong]
            start = folder + "/" if folder else ""
            rows = [r for r in rows if r["rel_path"].startswith(start)]
            if not filtered:
                inside = {}
                for r in rows:
                    sub, deeper, _ = r["rel_path"][len(start):].partition("/")
                    if deeper:
                        inside[sub] = inside.get(sub, 0) + 1
                rows = [r for r in rows if "/" not in r["rel_path"][len(start):]]
                tiles = "".join(f"<li><a class='tile {self.colour(coll)}' href='/documents?collection={q_(coll)}&amp;folder={q_(start + d)}'>"
                                f"{icon('folder')}<b>{E(d)}</b><span>{plural(n, 'document')}</span></a></li>" for d, n in inside.items())
        found = len(rows)
        hidden = "".join(f"<input type='hidden' name='{k}' value='{E(v)}'>" for k, v in (("collection", coll), ("folder", folder)) if v)
        sopts = "".join(f"<option value='{k}'{' selected' if k == status else ''}>{v}</option>" for k, v in STATUS_LABEL.items())
        order = "".join(f"<option value='{k}'{' selected' if k == q.get('sort', '') else ''}>{v}</option>"
                        for k, v in (("", "Name"), ("new", "Last changed first")))
        place = folder.rsplit("/", 1)[-1] or coll or "all collections"
        back = f"/documents?collection={q_(coll)}&amp;folder={q_(folder)}" if coll else "/documents"
        clear = f"<a href='{back}'>Clear</a>" if filtered else ""
        body.append(f"<form class='filters'>{hidden}<label class='wide'>File name contains"
                    f"<input name='name' type='search' value='{E(name_filter)}' placeholder='In {E(place)}'></label>{type_field(kind)}"
                    f"<label>State<select name='status'><option value=''>Any</option>{sopts}</select></label><label>Order by<select name='sort'>{order}</select></label>"
                    f"{check('ocr', 'Scanned', q.get('ocr'))}{check('arabic', 'Has Arabic', q.get('arabic'))}<button>Show</button>{clear}</form>")
        if tiles:
            body.append(f"<ul class='tiles'>{tiles}</ul>")
        if rows:
            body.append(table(("Document", "Pages", "Changed", "Status"), [
                f"<tr><td>{self.row_link(r)}</td><td class='num' data-l='Pages'>{r['pages'] or ''}</td>"
                f"<td class='num' data-l='Changed'>{iso(r['mtime'])[:10] if r['mtime'] else ''}</td><td>{'' if r['status'] in ('success', 'skipped_existing') else pill(r['status'])}</td></tr>"
                for r in rows[(page_no - 1) * 100:page_no * 100]], ""))
        elif wrong:
            body.append(type_error(wrong))
        elif not tiles:
            body.append("<p class='empty'>" + ("No file name, type or state matches. Clear the filter, or search inside the documents instead."
                                                if filtered else "Nothing here yet.") + "</p>")
        links = "".join(f"<a class='button' href='/documents?{E(urllib.parse.urlencode(dict(q, p=str(n))))}'>{t}</a>"
                        for n, t, on in ((page_no - 1, "Previous", page_no > 1), (page_no + 1, "Next", found > page_no * 100)) if on)
        if links:
            body.append(f"<p class='pager'>{links}<span>Page {page_no} of {-(-found // 100)}</span></p>")
        title = folder.rsplit("/", 1)[-1] or coll or "Browse"
        lead = f"<p>{plural(found, 'document')}{' found' if filtered else ' in this folder'}</p>" if found else ""
        self.page(s, title, "".join(body), lead=lead, above=self.crumbs(coll, folder) if coll else "")

    def get_row(self, s, q):
        r = APP.register().by_id(int(q.get("id", "0") or 0))
        if not r or r["collection"] not in self.allowed(s):
            raise NotPermitted()
        return r

    def coll_base(self, r):
        """Source folder of a register entry (collections can have several folders)."""
        c = next((c for c in APP.cfg["collections"] if c["name"] == r["collection"]), None)
        if c is None:
            raise NotPermitted()
        s_, _ = source_for_rel(c, r["rel_path"])
        if s_ is None:
            raise NotPermitted()
        return Path(APP.cfg["shares_root"]) / s_["path"]

    def copy_path(self, r):
        """(text copy, folder it must lie in), or (None, None) when the register lists no copy."""
        if r["library_path"]:
            places = library_places(APP.cfg, APP.register(), r["collection"])
            lib = next((x for x in places if (x / r["library_path"]).is_file()), places[0])
            return lib / r["library_path"], lib
        if r["beside_path"]:
            return Path(APP.cfg["shares_root"]) / r["beside_path"], self.coll_base(r)
        return None, None

    @staticmethod
    def library_name(r):
        at = APP.register().get_state(f"library_at:{r['collection']}")
        return smb_path(APP.cfg, f"{at}/{r['library_path']}") if at and r["library_path"] else r["library_path"]

    @staticmethod
    def reading_text(text, unit, want, links_to=()):
        """(page links, readable HTML) of a text copy. Direction is set per paragraph, for Arabic."""
        pages, out = pages_from_markdown(text), []
        hits = {E(x["hit"]): x["row"] for x in links_to if x["hit"]}         # reference numbers become links
        find = re.compile("|".join(re.escape(h) for h in sorted(hits, key=len, reverse=True))) if hits else None

        def linked(para):
            return find.sub(lambda m: f"<a href='/doc?id={hits[m[0]]['id']}' title='{E(Path(hits[m[0]]['rel_path']).name)}'>{m[0]}</a>",
                            E(para)) if find else E(para)

        for n, t in pages:
            paras = []
            for para in re.split(r"\n\s*\n", re.sub(r"<!--.*?-->", "", t, flags=re.S).strip()):
                if para.startswith("#"):
                    first, _, rest = para.partition("\n")
                    paras.append(f"<h4 {way(first)}>{E(first.lstrip('#').strip())}</h4>")
                    para = rest
                if para.strip():
                    paras.append(f"<p {way(para)}>{linked(para)}</p>")
            if n is not None:
                out.append(f"<section id='p{n}'{' class=here' if n == want else ''}><h3>{unit} {n}</h3>{''.join(paras)}</section>")
            elif paras:
                out.append(f"<section>{''.join(paras)}</section>")
        nums = [n for n, _ in pages if n is not None]
        jump = "".join(f"<a href='#p{n}'{' aria-current=true' if n == want else ''}>{n}</a>" for n in nums)
        return (f"<nav class='jump' aria-label='Pages'>{jump}</nav>" if len(nums) > 1 else ""), "".join(out)

    def doc(self, s, q):
        r = self.get_row(s, q)
        self.audit(s["username"], "view_document", f"{r['collection']}/{r['rel_path']}")
        want = int(q["page"]) if q.get("page", "").isdecimal() else None

        def listed(v):
            return ", ".join(str(x) for x in json.loads(v or "[]"))

        p, root = self.copy_path(r)
        view = q.get("view") if q.get("view") in ("text", "both", "original") else "text" if p is not None else "original"
        part = 0
        related, raw = [], ""
        jump, text, plain = "", "<p class='empty'>There is no text copy of this document yet.</p>", ""
        if p is not None:
            text = "<p class='empty'>The text copy cannot be found.</p>"
            if contained(p, root) and p.is_file():
                part = int(q["part"]) if re.fullmatch("[0-9]{1,9}", q.get("part", "")) else 0
                raw, previous, following = copy_slice(p, want, part)
                related = self.relations(s, r, raw)
                jump, text = self.reading_text(raw, "Slide" if r["ext"] == ".pptx" else "Page", want, related)
                links = []
                for label, target in (("Previous page", previous), ("Next page", following)):
                    if target:
                        number, piece = target
                        at = f"&amp;page={number}" if number is not None else ""
                        links.append(f"<a href='/doc?id={r['id']}{at}&amp;part={piece}&amp;view={view}'>{label}</a>")
                if links:
                    jump = f"<nav class='jump' aria-label='Pages'>{' '.join(links)}</nav>"
                text = f"<div class='sheet'>{text}</div>"
                plain = f"<a href='/text?id={r['id']}'>Plain text</a>"
        opened = ""
        if r["status"] == "orphan":
            original = "<p class='empty'>The original was deleted.</p>"
        else:
            opened = f"<a href='/original?id={r['id']}'>Open</a>"
            original = (f"<p class='empty'>This file type cannot be shown here. <a href='/original?id={r['id']}'>Download the original</a>.</p>")
            if r["ext"] in (".pdf", ".png", ".jpg", ".jpeg"):
                at = f"#page={want or 1}&amp;navpanes=0" if r["ext"] == ".pdf" else ""
                original = f"<iframe title='Original document' src='/original?id={r['id']}{at}'></iframe>"
        path = smb_path(APP.cfg, r["share_rel"])
        facts = [("Collection", r["collection"]), ("Pages", r["pages"]), ("Pages read by OCR", listed(r["ocr_pages"])),
                 ("Languages", listed(r["languages"])),
                 ("Text copy made by", {"ftc": APP_NAME, "manual": "a person (kept as it is)"}.get(r["output_origin"], "")),
                 ("Updated", when(r["updated"])), ("Engine", r["engine"]), ("Library copy", self.library_name(r)),
                 ("Original SHA-256", r["sha256"]), ("Copy SHA-256", r["out_sha256"]),
                 ("Last check found", "; ".join((json.loads(r["validation"] or "null") or {}).get("issues", [])))]
        notes = ""
        if r["last_error"]:
            notes += f"<p class='note {'bad' if r['status'] in PROBLEMS else 'warn'}'>{E(r['last_error'])}</p>"
        if listed(r["warnings"]):
            notes += f"<p class='note warn'><b>Check against the original:</b> {E(listed(r['warnings']))}</p>"
        redo = ""
        if s["role"] == "admin":
            manual = (check("include_manual", "Replace the hand-made copy (it moves to _Retired)", False)
                      if r["output_origin"] == "manual" else "")
            redo = (f"<form class='redo' method='post' action='/admin/command'>{self.csrf(s)}<input type='hidden' name='command' value='reprocess'>"
                    f"<input type='hidden' name='ids' value='{r['id']}'><input type='hidden' name='back' value='/doc?id={r['id']}'>"
                    f"{manual}<button>Convert again</button></form>")
        rows = "".join(f"<div><dt>{k}</dt><dd>{E(str(v))}</dd></div>" for k, v in facts if v not in (None, ""))
        here = f"/doc?id={r['id']}" + (f"&amp;page={want}" if want else "")
        if part:
            here += f"&amp;part={part}"
        tabs = "".join(f"<a href='{here}&amp;view={k}'{' aria-current=true' if k == view else ''}>{t}</a>"
                       for k, t in (("text", "Text"), ("both", "Side by side"), ("original", "Original")))
        panes = ""
        if view != "original":
            panes += f"<section><div class='bar-head'><h2>Text</h2>{plain}</div>{jump}{text}</section>"
        if view != "text":
            panes += f"<section><div class='bar-head'><h2>Original</h2>{opened}</div>{original}</section>"
        state = "" if r["status"] in ("success", "skipped_existing") else f"<p>{pill(r['status'])}</p>"
        body = (f"{notes}<div class='reader {view}'><div class='panes'>{panes}</div>{self.related_rail(r, related)}</div>"
                f"<details class='facts'><summary>File details</summary><dl>{rows}</dl>{redo}</details>")
        folder, _, name = r["rel_path"].rpartition("/")
        self.page(s, name, body, lead=state, above=self.crumbs(r["collection"], folder), mark_=file_icon(r),
                  actions=f"<nav class='tabs' aria-label='View'>{tabs}</nav>{copy_button(path, 'Copy file path')}",
                  notice=NOTICES.get(q.get("m"), ""))

    # -------------------------------------------------------------- relations

    def finder(self, s):
        names = self.allowed(s)
        return Finder(APP.state, [c for c in APP.cfg["collections"] if c["name"] in names], APP.register())

    def relations(self, s, r, text):
        """Never the reason a document cannot be read: a failure here is logged and the list stays empty."""
        try:
            return self.finder(s).related(r, text)
        except Exception as e:      # noqa: BLE001
            note_error(e, "connections of a document", document=r["id"])
            return []

    def relation_item(self, x):
        why = f"p. {x['page']}: {x['why']}" if x["page"] else x["why"]
        if x["kind"] == "similar":
            why = "Shares: " + why
        return self.row_link(x["row"], f"<em dir='auto'>{E(why)}</em>", x["page"] if x["kind"] == "mentioned_by" else None)

    def related_rail(self, r, related):
        if not related:
            return ("<aside class='rail'><h2>Connected documents</h2><p class='empty'>No connection found. Documents are connected when "
                    "one mentions the other, or when they share a title or much of their wording.</p></aside>")
        parts = [f"<aside class='rail'><div class='bar-head'><h2>Connected documents</h2><a href='/connections?id={r['id']}'>Show as map</a></div>"]
        for kind, label in RELATION.items():
            found = [x for x in related if x["kind"] == kind]
            if found:
                items = [f"<li>{self.relation_item(x)}</li>" for x in found]
                rest = f"<details><summary>{len(items) - 4} more</summary><ul class='docs'>{''.join(items[4:])}</ul></details>" if len(items) > 4 else ""
                parts.append(f"<section class='{kind}'><h3>{icon(kind)}{label} <span>{len(found)}</span></h3>"
                             f"<ul class='docs'>{''.join(items[:4])}</ul>{rest}</section>")
        return "".join(parts) + "</aside>"

    def connections(self, s, q):
        if not q.get("id"):
            return self.connections_home(s, q)
        r = self.get_row(s, q)
        self.audit(s["username"], "view_document", f"{r['collection']}/{r['rel_path']}")
        p, root = self.copy_path(r)
        text = ""
        if p is not None and contained(p, root) and p.is_file():
            with open_regular(p) as stream:
                text = stream.read(1 << 20).decode("utf-8", "replace")
        related = self.relations(s, r, text)

        def column(side, *kinds):
            out = []
            for kind in kinds:
                found = [x for x in related if x["kind"] == kind]
                cards = "".join(f"<li><a class='node' href='/connections?id={x['row']['id']}'>{file_icon(x['row'])}<span>"
                                f"<b>{E(Path(x['row']['rel_path']).name)}</b><small>{E(x['row']['collection'])}</small>"
                                f"<em dir='auto'>{E(('p. %s: ' % x['page'] if x['page'] else '') + x['why'])}</em></span></a></li>" for x in found[:12])
                more = f"<p class='more'>and {len(found) - 12} more, listed on the document</p>" if len(found) > 12 else ""
                if cards:
                    out.append(f"<section class='{kind}'><h2>{icon(kind)}{RELATION[kind]} <span>{len(found)}</span></h2><ul>{cards}</ul>{more}</section>")
            return f"<div class='{side}'>{''.join(out)}</div>" if out else ""

        left, right = column("from", "mentioned_by", "edition"), column("to", "mentions", "same", "similar")
        name = Path(r["rel_path"]).name
        centre = (f"<div class='centre'><a class='node' href='/doc?id={r['id']}'>{file_icon(r)}<span><b>{E(name)}</b>"
                  f"<small>{E(r['collection'])}</small><em>Open this document</em></span></a></div>")
        shape = " no-from" * (not left) + " no-to" * (not right)
        body = (f"<div class='map{shape}'>{left}{centre}{right}</div>" if related else
                f"<div class='map no-from no-to'>{centre}</div><p class='empty'>No connection found for this document.</p>")
        self.page(s, "Connections", body, lead="<p>Choose a document to put it in the middle.</p>" if related else "",
                  above="<nav class='crumbs'><a href='/connections'>All connections</a></nav>")

    def connections_home(self, s, q):
        finder, name = self.finder(s), q.get("name", "").strip()
        body = ["<form class='filters'><label class='wide'>Start from a document<input name='name' type='search' "
                f"value='{E(name)}' placeholder='Part of its file name'></label><button class='primary'>Find</button></form>"]
        if name:
            want = name.casefold().split()
            rows = [r for r in finder.rows.values() if all(w in r["rel_path"].casefold() for w in want)]
            body.append("<ul class='docs wide'>" + "".join(
                f"<li>{self.row_link(r).replace('/doc?id=', '/connections?id=')}</li>" for r in rows[:30]) + "</ul>"
                if rows else "<p class='empty'>No file name contains this. Try one word of it.</p>")
            if len(rows) > 30:
                body.append(f"<p class='more'>The first 30 of {len(rows):,}. Add another word.</p>")
        else:
            for kind, label, text, found in zip(
                    ("edition", "same"), ("Editions of the same title", "Identical files"),
                    ("Documents whose names differ only in number, date or version.", "The same file kept in more than one place."),
                    reversed(finder.groups())):
                items = "".join(
                    f"<details class='family'><summary><b>{E(Path(g[0]['rel_path']).name)}</b> <span>and {plural(len(g) - 1, 'other')}</span></summary>"
                    f"<ul class='docs'>{''.join(f'<li>{self.row_link(r)}</li>' for r in g[:50])}</ul></details>" for g in found[:40])
                body.append(f"<section class='group'><h2>{icon(kind)}{label} <span>{len(found):,}</span></h2><p>{text}</p>"
                            + (items or "<p class='empty'>None.</p>") + "</section>")
        self.page(s, "Connections", "".join(body), lead="<p>See which documents mention each other, repeat each other or belong together.</p>")

    def text(self, s, q):
        r = self.get_row(s, q)
        p, root = self.copy_path(r)
        if p is None or not contained(p, root) or not p.is_file():
            raise NotPermitted()
        self.audit(s["username"], "open_text", f"{r['collection']}/{r['rel_path']}")
        with open_regular(p) as stream:
            self.send(stream, ctype="text/plain; charset=utf-8",
                  headers={"Content-Security-Policy": "sandbox; default-src 'none'"})

    def original(self, s, q):
        r = self.get_row(s, q)
        base = self.coll_base(r)
        p = Path(APP.cfg["shares_root"]) / r["share_rel"]
        if r["status"] == "orphan" or not contained(p, base) or not p.is_file():
            raise NotPermitted()
        self.audit(s["username"], "open_original", f"{r['collection']}/{r['rel_path']}")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        disp = "inline" if ctype in ("application/pdf", "image/png", "image/jpeg") else "attachment"
        if disp == "attachment":
            ctype = "application/octet-stream"
        fname = urllib.parse.quote(p.name)
        hdr = {"Content-Disposition": f"{disp}; filename*=UTF-8''{fname}"}
        if ctype != "application/pdf":
            hdr["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'"
        with open_regular(p) as fh:
            self.send(fh, ctype=ctype, headers=hdr)

    def recent(self, s):
        """The last searches of this person, to run again."""
        rows = APP.control().execute("SELECT detail FROM audit WHERE username=? AND action='search' GROUP BY detail"
                                     " ORDER BY MAX(id) DESC LIMIT 5", (s["username"],)).fetchall()
        links = ""
        for r in rows:
            query, _, kind = r["detail"].partition("\n")
            links += (f"<a href='/search?q={q_(query)}{'&amp;type=' + q_(kind) if kind else ''}' dir='auto'>"
                      f"{E(query[:60])}{' (' + E(kind[:30]) + ')' if kind else ''}</a>")
        return f"<nav class='recent' aria-label='Your last searches'><span>Your last searches</span>{links}</nav>" if links else ""

    def named(self, names, query, types=()):
        """Documents whose file name holds every word. 1/2022 also finds 1-2022, as a file name cannot hold a slash."""
        want = name_words(query)
        return [r for r in self.ready_rows(APP.register(), names, "ORDER BY rel_path")
                if want and all(w in name_key(r["rel_path"].rsplit("/", 1)[-1]) for w in want)
                and (not types or r["rel_path"].lower().endswith(types))]

    def suggest(self, s, q):
        """File names for the list under the search box. Not audited: nothing is opened, and Browse shows the same names."""
        query = q.get("q", "").strip()
        names = [name for name in self.allowed(s) if not q.get("collection") or name == q["collection"]]
        types, wrong = file_types(q.get("type", ""))
        rows = self.named(names, query, types)[:7] if len(query) > 1 and not wrong else []
        self.send(json.dumps([{"id": r["id"], "name": r["rel_path"].rsplit("/", 1)[-1], "place": r["collection"],
                               "type": (r["ext"] or "").lstrip(".")[:4].upper(), "kind": FILE_KIND.get((r["ext"] or "").lower(), "other")}
                              for r in rows]), ctype="application/json")

    def search(self, s, q):
        query = q.get("q", "").strip()
        names = self.allowed(s)
        coll = q.get("collection") if q.get("collection") in names else None
        opts = "".join(f"<option{' selected' if n == coll else ''}>{E(n)}</option>" for n in names)
        kind = q.get("type", "").strip(" ,;")
        types, wrong = file_types(kind)
        only_type = f"&amp;type={q_(kind)}" if types else ""
        body = ["<form class='filters'><label class='wide'>Search for"
                f"<input name='q' type='search' value='{E(query)}' {SUGGEST}{'' if query else ' autofocus'}></label>"
                f"<label>In<select name='collection'><option value=''>All my collections</option>{opts}</select></label>{type_field(kind)}"
                "<button class='primary'>Search</button></form>"]
        lead = "<p>Every word must appear on the page. Use quotes for a phrase, OR between words, and a star for the beginning of a word (maint*). English and Arabic.</p>"
        if wrong:
            body.append(type_error(wrong))
        elif query:
            self.audit(s["username"], "search", query.replace("\n", " ") + ("\n" + kind if types else ""))
            reg = APP.register()

            unavailable = set()
            document = None
            offset = 0
            if re.fullmatch("[0-9]{1,18}", q.get("document", "")):
                row = self.get_row(s, {"id": q["document"]})
                document, coll = row["id"], row["collection"]
                if re.fullmatch("[0-9]{1,9}", q.get("offset", "")):
                    offset = int(q["offset"])
            capped = set()

            def pages(text, only=coll, types=types):
                found = []
                for c in APP.cfg["collections"]:
                    if c["name"] not in names or (only and c["name"] != only):
                        continue
                    try:
                        batch = SearchIndex(APP.state, c["slug"], readonly=True).search(text, 101, document, offset, types)
                        if len(batch) > 100:
                            capped.add(c["name"])
                        found.extend(batch[:100])
                    except (sqlite3.Error, OSError) as e:
                        note_error(e, "/search", q.values(), collection=c["name"])
                        unavailable.add(c["name"])
                return found

            hits = pages(query)
            if document is None:
                hits.sort(key=lambda h: (h["score"], h["file_id"], h["page"] or 0))
            named = [] if document else self.named([coll] if coll else names, query, types)
            if named:
                rest = f"<p class='more'><a href='/documents?name={q_(query)}{only_type}'>Browse all {len(named):,}</a></p>" if len(named) > 5 else ""
                body.append(f"<section class='named'><h2>In the file name</h2>{self.doc_list(named[:5], '')}{rest}</section><h2>In the text</h2>")
            docs = {}
            for h in hits[:200]:
                docs.setdefault(h["file_id"], []).append(h)
            for fid, found in docs.items():
                r = reg.by_id(fid)
                if not r or r["collection"] not in names:
                    continue
                body.append(f"<article class='hit'>{self.row_link(r)}")
                revision = reg.get_state(f"revision:{fid}", r["sha256"])
                if (reg.get_state(f"pending:{fid}") or revision != r["sha256"]
                        or r["status"] not in READY):
                    body.append("<p class='note warn'>text from an earlier version</p>")
                for h in (found if document else found[:4]):
                    at, label = (f"&amp;page={h['page']}", f"p. {h['page']}") if h["page"] else ("", "Text")
                    snip = mark(make_snippet(h["original"], query), query)
                    body.append(f"<a class='passage' href='/doc?id={fid}{at}'><b>{label}</b><span {way(h['original'])}>{snip}</span></a>")
                url = f"/search?q={q_(query)}&amp;collection={q_(r['collection'])}{only_type}&amp;document={fid}"
                if document:
                    if offset:
                        body.append(f"<a href='{url}&amp;offset={max(0, offset - 100)}'>Previous matches</a> ")
                    if capped:
                        body.append(f"<a href='{url}&amp;offset={offset + 100}'>More matches</a>")
                elif len(found) > 4 or capped or len(hits) > 200:
                    body.append(f"<p class='more'><a href='{url}'>All matches in this document</a></p>")
                body.append("</article>")
            lead = f"<p>{plural(len(hits), 'matching page')} in {plural(len(docs), 'document')}</p>"
            if capped or len(hits) > 200:
                lead = ("<p>Showing up to 100 matching pages at a time.</p>" if document else
                        "<p>Showing up to 100 matching pages per collection and 200 in all.</p>")
            empty = self.nothing_found(query, coll, pages, only_type) if not docs and not unavailable else ""
            if unavailable:
                lead = ("<p role='alert'>Search index unavailable for " + E(", ".join(sorted(unavailable)))
                        + ". Results may be incomplete. Try again or contact the administrator.</p>")
            else:
                body.append(empty)
        else:
            if types:
                body.append("<p class='note'>Type a word to look for, or <a href='/documents?type=" + q_(kind) + "'>show all documents of this type</a>.</p>")
            body.append(self.recent(s))
        self.page(s, "Search", "".join(body), lead=lead, query=query)

    @staticmethod
    def nothing_found(query, coll, pages, only_type=""):
        """Ways on from an empty result, only those that do find something."""
        if not to_fts_query(query):
            return ("<div class='empty'><p><b>There is no word to look for.</b> Type at least one word or number. "
                    "NOT needs a word before it, for example <code>tenant NOT maintenance</code>.</p></div>")
        terms = query_terms(query)
        words = [f'"{t}"' if " " in t else t for t in terms] if len(terms) > 1 else list(dict.fromkeys(" ".join(terms).split()))
        ways, absent = [], []
        if coll and (n := len(pages(query, None))):
            ways.append((f"/search?q={q_(query)}{only_type}", "Search all my collections", n))
        at = f"&amp;collection={q_(coll)}" if coll else ""
        if only_type and (n := len(pages(query, types=()))):
            ways.append((f"/search?q={q_(query)}{at}", "Search all file types", n))
        for w in words[:6] if len(words) > 1 else ():
            if n := len(pages(w)):
                ways.append((f"/search?q={q_(w)}{at}{only_type}", f"Only {E(w)}", n))
            else:
                absent.append(E(w))
        items = "".join(f"<li><a class='button' href='{u}'>{t}&nbsp;<span>{n}{'+' if n >= 100 else ''}</span></a></li>" for u, t, n in ways)
        return ("<div class='empty'><p><b>Nothing found in the text.</b> "
                + (f"No page has: {', '.join(absent)}. " if absent else "")
                + ("These do find pages:" if items else "Check the spelling, or look for the document by its folder.") + "</p>"
                + (f"<ul class='ways'>{items}</ul>" if items else "<p><a class='button' href='/documents'>Browse the folders</a></p>") + "</div>")

    def problems(self, s, q):
        names = self.allowed(s)
        rows = APP.register().con.execute(f"SELECT * FROM files WHERE collection IN ({','.join('?' * len(names))}) ORDER BY rel_path",
                                          names).fetchall() if names else []
        body = []
        unfinished = APP.register().get_state("unfinished") if s["role"] == "admin" else None
        if unfinished:
            body.append("<h2>Unfinished files older than one day</h2><ul>" +
                        "".join(f"<li>{E(path)}</li>" for path in unfinished) + "</ul>" +
                        self.command_button(s, "unfinished", "Move unfinished files to _Retired", "primary", "/problems"))
        for status, advice in PROBLEM_HELP:
            found = [r for r in rows if r["status"] == status]
            if not found:
                continue
            lines = []
            for r in found[:200]:
                detail = r["last_error"] or ", ".join(json.loads(r["warnings"] or "[]"))
                lines.append(f"<tr><td>{self.row_link(r)}</td><td>{E(detail)}</td></tr>")
            more = f"<p class='more'><a href='/documents?status={status}'>See all {len(found):,}</a></p>" if len(found) > 200 else ""
            body.append(f"<section class='group'><h2>{STATUS_LABEL[status]} <span>{len(found):,}</span></h2><p>{advice}</p>"
                        + table(("Document", "Detail"), lines, "") + more + "</section>")
        for c in APP.cfg["collections"]:
            found = APP.register().get_state(f"unnamed:{c['name']}") if c["name"] in names else None
            if found:
                rows_ = [f"<tr><td>{E(c['name'])}</td><td>{E(os.path.relpath(p, APP.cfg['shares_root']))}</td></tr>" for p in found[:200]]
                body.append(f"<section class='group'><h2>Name cannot be read <span>{len(found):,}</span></h2><p>These names hold damaged "
                            "characters, shown here as question marks. Rename the file or folder in Windows Explorer and it is converted at "
                            "the next scan.</p>" + table(("Collection", "Place"), rows_, "") + "</section>")
        retry = s["role"] == "admin" and any(r["status"] in ("failed", "retry", "corrupt") for r in rows)
        self.page(s, "Problems", "".join(body) or "<p class='empty'>No problems. Every document found so far could be read.</p>",
                  actions=self.command_button(s, "retry_failed", "Retry failed documents", "primary", "/problems") if retry else "",
                  notice=NOTICES.get(q.get("m"), ""))

    def reports(self, s, q):
        d = Path(APP.cfg["library_root"]) / "_Reports"
        files = sorted(d.glob("*.md"), reverse=True) if d.exists() else []
        body = ["<h2>Daily reports</h2>"]
        if files:
            body.append("<ul class='files'>" + "".join(
                f"<li><a href='/report?name={urllib.parse.quote(f.name)}'>{E(f.stem)}</a></li>" for f in files[:60]) + "</ul>")
        else:
            body.append("<p class='empty'>The first report is written the morning after the converter starts.</p>")
        rows = []
        for r in APP.register().con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 50"):
            n = (json.loads(r["counts"] or "null") or {}).get("processed")
            rows.append(f"<tr><td>{E(when(r['started']))}</td><td>{E(when(r['finished'])) or 'Not finished'}</td>"
                        f"<td>{'' if n is None else plural(n, 'document')}</td></tr>")
        body.append("<h2>Runs started by hand</h2>" + table(("Started", "Finished", "Handled"), rows, "None."))
        self.page(s, "Reports", "".join(body))

    def report(self, s, q):
        name = Path(q.get("name", "")).name
        p = Path(APP.cfg["library_root"]) / "_Reports" / name
        if not name.endswith(".md") or not p.is_file():
            return self.problem_page(s, "Report not found", "This report does not exist any more.", "/reports", 404)
        self.page(s, p.stem, f"<pre>{E(regular_bytes(p).decode('utf-8', 'replace'))}</pre>")

    # -------------------------------------------------------------- folders (admin)

    def configured(self):
        """Collections as they will be once the worker has applied a change that is still waiting, so a
        second change made within those seconds builds on the first instead of undoing it."""
        c = APP.control().execute("SELECT args FROM commands WHERE command='set_collections' AND status='pending'"
                                  " ORDER BY id DESC LIMIT 1").fetchone()
        return validate_collections(json.loads(c["args"])["collections"])[0] if c else load_config()["collections"]

    def needs_migration(self, c):
        """True if a second folder would stop this collection: it was set up with one folder and has entries."""
        return not c["labelled"] and APP.register().con.execute(
            "SELECT 1 FROM files WHERE collection=? AND status NOT IN ('orphan','detached') LIMIT 1",
            (c["name"],)).fetchone() is not None

    def folders(self, s, q):
        reg, shares = APP.register(), Path(APP.cfg["shares_root"])
        last = APP.control().execute("SELECT * FROM commands WHERE command='set_collections' ORDER BY id DESC LIMIT 1").fetchone()
        body = []
        busy = (reg.get_state("progress") or {}).get("phase", "idle") != "idle"
        if last and last["status"] == "pending":
            timing = ("It is applied as soon as the documents that are being converted now are done." if busy
                      else "It normally takes less than a minute.")
            body.append(f"<p class='note warn'>A change is waiting for the converter. {timing}</p>")
        elif last and last["status"] == "error":
            body.append(f"<p class='note bad'>The last change was not applied. {E(last['result'] or '')}</p>")
        for c in self.configured():
            n, name = reg.counts(c["name"]), E(c["name"])
            items = "".join(f"<li><code>{E(smb_path(APP.cfg, x['path']))}</code>"
                            + ("" if (shares / x["path"]).is_dir() else "<span class='pill bad'>Not reachable</span>") + "</li>"
                            for x in c["sources"])
            if self.needs_migration(c):
                add = "<p class='hint'>This collection was set up with one folder. Adding another needs the command migrate-register (docs/TECHNICAL.md, section 6.4).</p>"
            else:
                add = f"<a class='button' href='/folders/add?collection={urllib.parse.quote(c['name'], safe='')}'>Add a folder to it</a>"
            place = ""
            if c["library"]:
                wish, now_at = c["library_at"], reg.get_state(f"library_at:{c['name']}") or ""
                why = reg.get_state(f"library_problem:{c['name']}")
                state = ("<p class='note warn'>This place is used after the converter's next check. Text copies that exist already are moved there.</p>"
                         if wish != now_at and not why else f"<p class='note bad'>{E(why)}.</p>" if why else "")
                place = (f"<div class='place'><span>Second copy in</span> {place_name(wish, c['name'])}"
                         f"<a href='/folders/place?collection={urllib.parse.quote(c['name'], safe='')}'>Change the place</a></div>{state}")
            body.append(
                f"<article class='coll'><div class='bar-head'><h2>{name}</h2>"
                f"<span>{plural(total(n, READY), 'document')} ready, {total(n, WAITING):,} waiting</span></div>"
                f"{bar(n)}<ul class='paths'>{items}</ul>{place}{add}"
                f"<details><summary>Settings</summary><form method='post' action='/admin/collections'>{self.csrf(s)}"
                f"<input type='hidden' name='edit' value='{name}'>"
                f"{check('beside', 'Write a text copy next to each original', c['beside'])}"
                f"{check('library', 'Write a second text copy into the place shown above', c['library'])}"
                f"<label>Skip files matching<input name='exclude' value='{E(', '.join(c['exclude']))}' placeholder='*.tmp, Drafts/*'></label>"
                "<button>Save settings</button></form></details>"
                f"<details><summary>Remove</summary><form method='post' action='/admin/collections'>{self.csrf(s)}"
                f"<input type='hidden' name='remove' value='{name}'><p>DocWeb stops watching these folders. Originals and text copies stay "
                "where they are. Adding the same folder under the same name later continues where it stopped.</p>"
                f"<button class='danger'>Remove {name}</button></form></details></article>")
        self.page(s, "Folders", "".join(body) or "<p class='empty'>No folders yet. Add one and its documents become searchable text.</p>",
                  lead="<p>Documents in these folders are converted and kept up to date.</p>",
                  actions="<a class='button primary' href='/folders/add'>Add a folder</a>",
                  notice="Settings saved." if busy and q.get("m") == "saved" else NOTICES.get(q.get("m"), ""))

    def folder_place(self, s, q):
        """Choose where the second text copy of a collection is kept."""
        if q.get("collection") not in [c["name"] for c in self.configured()]:
            return self.problem_page(s, "Collection not found", "This collection does not exist any more.", "/folders", 404)
        self.folder_add(s, q, "/folders/place")

    def folder_add(self, s, q, page="/folders/add"):
        shares, cols = Path(APP.cfg["shares_root"]), self.configured()
        into = q.get("collection", "") if q.get("collection") in [c["name"] for c in cols] else ""
        keep = f"collection={urllib.parse.quote(into, safe='')}" if into else ""

        def url(rel):
            return f"{page}?at={urllib.parse.quote(rel, safe='')}&amp;{keep}"

        raw, message, at = q.get("at", "").strip(), "", ""
        if raw:
            try:
                at = to_share_rel(raw)
            except ValueError as e:
                message = f"<p class='note bad' role='alert'>{E(str(e))}</p>"
        if at and (not contained(shares / at, shares) or not (shares / at).is_dir()):
            worker_line, web_line = mount_lines(at)
            message = (
                f"<p class='note warn' role='alert'><b><code>{E(smb_path(APP.cfg, at))}</code> was not found.</b> Check the spelling, or "
                "look for it in the list. If the folder is a new dataset, restart the app in TrueNAS once, then it appears here.</p>"
            ) if on_mount(shares, shares) else (
                f"<div class='note warn' role='alert'><p><b>DocWeb has no access to <code>{E(smb_path(APP.cfg, at))}</code>.</b> "
                "Check the spelling first. If it is right, the folder is not shared with the app yet: DocWeb sees only folders that "
                "were approved for it.</p><p>Send these two lines to whoever manages the NAS. They go under "
                "<code>volumes:</code> in the app's Compose file.</p>"
                f"<div class='line'><span>worker</span><pre>{E(worker_line)}</pre>{copy_button(worker_line)}</div>"
                f"<div class='line'><span>web</span><pre>{E(web_line)}</pre>{copy_button(web_line)}</div></div>")
            at = ""
        base = shares / at if at else shares
        subs = []
        try:
            with os.scandir(base) as it:
                subs = sorted((d.name for d in it if d.is_dir(follow_symlinks=False) and is_text(d.name) and d.name not in SKIP_DIRS
                               and not d.name.startswith(".")), key=str.casefold)
        except OSError:
            message = "<p class='note bad' role='alert'>This folder cannot be read.</p>"
        rows, own = [], own_ids(APP.cfg)
        subs = [d for d in subs if d not in SYSTEM_DIRS and not is_own(base / d, own)]
        for d in subs:
            rel = f"{at}/{d}" if at else d
            o = overlap(cols, rel)
            tag = "" if not o else (f"<span class='pill ok'>{E(o[0])}</span>" if o[1] else f"<span class='pill off'>Partly in {E(o[0])}</span>")
            rows.append(f"<li><a href='{url(rel)}'>{icon('folder')}<span>{E(d)}</span></a>{tag}</li>")
        parts = at.split("/") if at else []
        crumbs = [f"<a href='{page}?{keep}'>NAS</a>"] + [
            f"<a href='{url('/'.join(parts[:i + 1]))}'>{E(x)}</a>" for i, x in enumerate(parts)]
        filt = ("<input type='search' data-filter='subs' aria-label='Filter these folders' placeholder='Filter these folders'>"
                if len(subs) > 12 else "")
        none = "No folders inside this one." if at else "No NAS folder is shared with the app yet. Paste a path below to see what is needed."
        listing = f"<ul id='subs'>{''.join(rows)}</ul>" if rows else f"<p class='empty'>{none}</p>"
        hidden = f"<input type='hidden' name='collection' value='{E(into)}'>" if into else ""
        example = E(smb_path(APP.cfg, "Share/Folder"))
        browser = (f"<section class='browse'><nav class='crumbs' aria-label='Folder path'>{'<i>/</i>'.join(crumbs)}</nav>{filt}{listing}"
                   f"<form class='paste' action='{page}'><label for='at'>Or paste a folder path from Windows Explorer</label>"
                   f"<div><input id='at' name='at' placeholder='{example}' required>{hidden}<button>Open</button></div></form></section>")
        if page == "/folders/place":
            side = self.place_choice(s, cols, at, next(c for c in cols if c["name"] == into))
            return self.page(s, f"Second copy of {into}", f"{message}<div class='picker'>{browser}{side}</div>",
                             lead="<p>Open the folder where DocWeb should keep the second text copy. The copy beside each original is not affected.</p>")
        self.page(s, "Add a folder", f"{message}<div class='picker'>{browser}{self.folder_choice(s, cols, at, base, into)}</div>",
                  lead="<p>Open the folder you want. Everything inside it, including subfolders, is converted.</p>")

    def place_refused(self, cols, coll, at):
        """Why the second copies of a collection cannot be kept in a folder, or None. The worker checks again, also if it may write."""
        base = Path(APP.cfg["shares_root"]) / at
        if not base.is_dir() or not contained(base, APP.cfg["shares_root"]):
            return f"The app has no access to this folder: {at}"
        if APP.cfg.get("require_mounts", True) and not on_mount(base, APP.cfg["shares_root"]):
            return "Only a folder further inside is shared with the app. Open it on the left."
        if inside_own(base / coll["name"], APP.cfg["shares_root"], own_ids(APP.cfg)):
            return "This folder belongs to DocWeb itself. Choose another one, or Back to the Text Library."
        why = library_clash(dict(coll, library_at=at), cols)
        return why and why[0].upper() + why[1:] + "."

    def place_choice(self, s, cols, at, c):
        """Right side of the picker: the place in use, and the form that changes it."""
        def form(value, label, kind):
            return (f"<form method='post' action='/admin/collections'>{self.csrf(s)}<input type='hidden' name='place' value='{E(c['name'])}'>"
                    f"<input type='hidden' name='library_at' value='{E(value)}'><button{kind}>{label}</button></form>")

        back = form("", "Back to the Text Library", "") if c["library_at"] else ""
        used = f"<p>Now in {place_name(c['library_at'], c['name'])}</p>"
        if not at:
            return f"<aside class='choice'><h2>No folder chosen</h2>{used}<p>Open a folder on the left.</p>{back}</aside>"
        why = "The copies are already kept here." if at == c["library_at"] else self.place_refused(cols, c, at)
        if why:
            return f"<aside class='choice'><h2>{E(at.rsplit('/', 1)[-1])}</h2>{used}<p class='note warn'>{E(why)}</p>{back}</aside>"
        n = APP.register().con.execute("SELECT COUNT(*) FROM files WHERE collection=? AND library_path IS NOT NULL AND status!='orphan'",
                                       (c["name"],)).fetchone()[0]
        moved = f"<p>{plural(n, 'text copy', 'text copies')} will be moved there. Files that DocWeb did not make are never overwritten.</p>" if n else ""
        return (f"<aside class='choice'><h2>{E(at.rsplit('/', 1)[-1])}</h2>{used}<p>New place: {place_name(at, c['name'])}</p>{moved}"
                "<p class='note warn'><b>Who can open this folder?</b> Everyone who can open it on the NAS can read the full text of "
                f"every document in {E(c['name'])}.</p>{form(at, 'Keep the copies here', ' class=primary')}{back}</aside>")

    def folder_choice(self, s, cols, at, base, into):
        """Right side of the picker: what the open folder holds and the form that adds it."""
        if not at:
            return "<aside class='choice'><h2>No folder chosen</h2><p>Open a folder to see what it holds.</p></aside>"
        n, last = survey(base), at.rsplit("/", 1)[-1]
        more = "" if n["complete"] else "over "
        facts = f"<div><dd>{more}{n['docs']:,}</dd><dt>to convert</dt></div>"
        if n["copies"]:
            facts += f"<div><dd>{more}{n['copies']:,}</dd><dt>text copies already there (hand-made ones are kept)</dt></div>"
        if n["unsupported"]:
            facts += f"<div><dd>{more}{n['unsupported']:,}</dd><dt>of a type that is not converted</dt></div>"
        top = f"<aside class='choice'><h2>{E(last)}</h2><p><code>{E(smb_path(APP.cfg, at))}</code></p><dl>{facts}</dl>"
        why = overlap(cols, at)
        if why:
            return f"{top}<p class='note warn'>{E(why[2])}</p></aside>"
        if not (n["docs"] or n["unsupported"] or n["copies"]) and n["complete"] and on_mount(APP.cfg["shares_root"], APP.cfg["shares_root"]):
            top += "<p class='note warn'>No documents were found here. If this is a new dataset, restart the app in TrueNAS once.</p>"
        if inside_own(base, APP.cfg["shares_root"], own_ids(APP.cfg)):
            return f"{top}<p class='note warn'>{OWN_FOLDER}</p></aside>"
        if APP.cfg.get("require_mounts", True) and not on_mount(base, APP.cfg["shares_root"]):
            return f"{top}<p class='note warn'>Only a folder further inside is shared with the app. Open it on the left.</p></aside>"
        opts = "".join(f"<option value='{E(c['name'])}'{' selected' if c['name'] == into else ''}>{E(c['name'])}</option>"
                       for c in cols if not self.needs_migration(c))
        group = ("<label>Put it in<select name='collection' data-new='newname'><option value=''>A new collection</option>"
                 f"{opts}</select></label>" if opts else "")
        return (f"{top}<form method='post' action='/admin/collections'>{self.csrf(s)}<input type='hidden' name='path' value='{E(at)}'>{group}"
                f"<div id='newname'><label>Name of the new collection<input name='name' maxlength='100' value='{E(last)}'></label>"
                "<p class='hint'>People see this name in search and as a folder of text copies. It cannot be changed later.</p>"
                f"{check('beside', 'Write a text copy next to each original', True)}"
                f"{check('library', 'Write a second text copy', True)}"
                "<label>Place for the second copy<input name='library_at' placeholder='Empty: default Text Library'></label>"
                "<p class='hint'>Paste a folder path, or leave it empty for the Text Library. You can change it later.</p></div>"
                "<p class='hint'>Readers who may open all collections can open the documents of this folder too.</p>"
                "<button class='primary'>Add this folder</button></form></aside>")

    def collections_post(self, s, f):
        current = self.configured()
        cols = [collection_for_yaml(c) for c in current]
        by_name = {c["name"]: c for c in cols}
        if "remove" in f or "edit" in f or "place" in f:
            c = by_name.get(f.get("remove", f.get("edit", f.get("place"))))
            if c is None:
                return self.problem_page(s, "Not changed", "This collection does not exist any more.", "/folders")
            if "remove" in f:
                cols.remove(c)
            elif "place" in f:
                try:
                    at = to_share_rel(f["library_at"]) if f.get("library_at") else ""
                except ValueError as e:
                    return self.problem_page(s, "Not changed", str(e), "/folders")
                why = at and self.place_refused(current, next(x for x in current if x["name"] == c["name"]), at)
                if why:
                    return self.problem_page(s, "Not changed", why, "/folders")
                c["library_at"] = at
            else:
                c.update(beside=bool(f.get("beside")), library=bool(f.get("library")),
                         exclude=[x.strip() for x in f.get("exclude", "").split(",") if x.strip()])
                if not (c["beside"] or c["library"]):
                    return self.problem_page(s, "Not saved", "Choose at least one place for the text copies.", "/folders")
            done = "removed" if "remove" in f else "placed" if "place" in f else "saved"
        else:
            try:
                path = to_share_rel(f.get("path", ""))
            except ValueError as e:
                return self.problem_page(s, "Folder not added", str(e), "/folders/add")

            def refuse(text):
                return self.problem_page(s, "Folder not added", text, "/folders/add?at=" + urllib.parse.quote(path, safe=""))

            target = Path(APP.cfg["shares_root"]) / path
            if not target.is_dir() or not contained(target, APP.cfg["shares_root"]):
                return refuse(f"The app has no access to this folder: {path}")
            if inside_own(target, APP.cfg["shares_root"], own_ids(APP.cfg)):
                return refuse(OWN_FOLDER)
            why = overlap(current, path)
            if why:
                return refuse(why[2])
            name = f.get("collection", "").strip() or f.get("name", "").strip() or path.split("/")[-1]
            same = next((c for c in current if c["name"].casefold() == name.casefold()), None)
            if same and not f.get("collection", "").strip():
                return refuse(f"There is already a collection called {same['name']}. Type another name, or choose it under Put it in.")
            if "," in name and not same:
                return refuse("A collection name cannot hold a comma, because the list of collections a reader may open is separated by commas.")
            if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
                return refuse(f"Windows cannot open a folder called {name}. Type another name.")
            if same and self.needs_migration(same):
                return refuse(f"{same['name']} was set up with one folder. Adding another would stop it until someone runs "
                              "migrate-register. Choose another name, or ask them to do it.")
            if not same and not (f.get("beside") or f.get("library")):
                return refuse("Choose at least one place for the text copies.")
            new = {"name": name, "path": path, "beside": bool(f.get("beside")), "library": bool(f.get("library")), "exclude": []}
            if not same and new["library"] and f.get("library_at", "").strip():
                try:
                    new["library_at"] = to_share_rel(f["library_at"])
                except ValueError as e:
                    return refuse(str(e))
                mine = {"name": name, "sources": [{"path": path}]}
                why = self.place_refused(current + [mine], mine, new["library_at"])
                if why:
                    return refuse(f"Place for the second copy: {why}")
            cols.append(new)
            valid, messages = validate_collections(cols)
            if config_errors(messages):
                return refuse("; ".join(config_errors(messages)))
            cols = [collection_for_yaml(c) for c in valid]
            done = "added"
        self.queue_command(s, "set_collections", {"collections": cols})
        self.redirect(f"/folders?m={done}")

    # -------------------------------------------------------------- system (admin)

    def live_page(self, s, q):
        values = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query, keep_blank_values=True).get("after")
        if values and (len(values) != 1 or not re.fullmatch("[0-9]{1,19}", values[0]) or int(values[0]) >= 2**63):
            return self.send("Invalid event id", 400)
        after = int(values[0]) if values else 0
        reg = APP.register()
        progress = reg.get_state("progress") or {}
        kind, head, text = self.worker_state(s, reg, progress, {n: reg.counts(n) for n in self.allowed(s)})
        top = f"<p class='status {kind}'><b>{E(head)}.</b> <bdi>{E(text)}</bdi></p>"
        hb = reg.get_state("heartbeat") or {}
        if hb.get("ts"):
            top += f"<p>Last sign of life {elapsed(hb['ts'])} ago</p>"
        if progress:
            if progress.get("moved") and progress["phase"] not in ("idle", "paused"):
                top += f"<p>Last progress {elapsed(progress['moved'])} ago</p>" + stuck(progress, kind)
            for name, info in progress.get("reading", {}).items():
                top += f"<p><b><bdi>{E(name)}</bdi></b>: reading files, {int(info['files']):,} so far, for {elapsed(info['since'])}</p>"
            rows = []
            for doc in progress.get("running", []):
                row = dict(doc, id=int(doc["id"]), rel_path=doc["path"], ext=Path(doc["path"]).suffix)
                page = f"page {int(doc['page'])} of {int(doc['pages'])}" if doc.get("page") and doc.get("pages") else ""
                rows.append(f"<tr><td>{self.row_link(row)}</td><td>{page}</td><td>{elapsed(doc['since'])}</td></tr>")
            top += table(["Document", "Page", "Elapsed"], rows, "No documents running.")
        newest = reg.con.execute("SELECT MAX(id) FROM events").fetchone()[0] or 0
        events = reg.con.execute("SELECT * FROM events WHERE id>? AND id<=? AND action!='new' ORDER BY id "
                                 + ("ASC" if values else "DESC") + " LIMIT 200", (after, newest)).fetchall()
        events = events if values else events[::-1]
        last = events[-1]["id"] if values and len(events) == 200 else newest      # the rest comes with the next answer
        lines = []
        for event in events:
            label = EVENT_LABEL.get(event["action"], event["action"].replace("_", " ").capitalize())
            error = " class='error'" if event["level"] in ("ERROR", "WARNING", "WARN") else ""
            lines.append(f"<li{error}><time>{E(event['ts'][11:19] if len(when(event['ts'])) == 5 else when(event['ts']))}</time> "
                         f"<b>{E(label)}</b> <bdi>{E(event['collection'] or 'System')}</bdi> "
                         f"<bdi>{E(event['detail'] or '')}</bdi></li>")
        log = "".join(lines)
        if values:
            return self.send(json.dumps(dict(top=top, log=log, last=last)), ctype="application/json")
        body = (f"<div id='snapshot'>{top}</div><h2>Activity</h2>"
                "<div id='filters' hidden><button type='button' aria-pressed='false'>Pause scrolling</button> "
                "<button type='button' aria-pressed='false'>Errors only</button></div>"
                "<p id='connection' role='status'></p>"
                f"<ol id='terminal' data-last='{last}' tabindex='0' aria-label='Recent activity'>{log}</ol>")
        self.page(s, "Live activity", body)

    def admin(self, s, q):
        con = APP.control()
        kind, head, text = self.worker_state(s, APP.register())
        buttons = (self.command_button(s, "resume", "Resume", "primary") if head == "Paused" else self.command_button(s, "pause", "Pause")) + (
            self.command_button(s, "rescan", "Scan now") + self.command_button(s, "retry_failed", "Retry failed documents")
            + self.command_button(s, "validate", "Check all copies"))
        body = [f"<section class='state {kind}'><div><h2>{head}</h2><p>{E(text)}</p></div><div class='actions'>{buttons}</div></section>"]
        warning = config_path().with_name("certificate-warning.txt")
        if warning.exists() and (message := warning.read_text("utf-8")):
            body.append(f"<p class='note warn'>{E(message)}</p>")
        items = []
        for e in APP.register().con.execute("SELECT * FROM events WHERE action!='new' ORDER BY id DESC LIMIT 15"):
            label = EVENT_LABEL.get(e["action"], e["action"].replace("_", " ").capitalize())
            items.append(f"<li class='{e['level'].lower()}'><time>{E(when(e['ts']))}</time>"
                         f"<span><b>{E(label)}</b> {E(e['detail'] or '')}</span></li>")
        body.append("<h2>Recent activity</h2>" + (f"<ol class='log'>{''.join(items)}</ol>" if items else "<p class='empty'>Nothing yet.</p>"))
        rows = []
        for c in con.execute("SELECT * FROM commands ORDER BY id DESC LIMIT 20"):
            result = "Waiting" if c["status"] in ("pending", "running") else "Done" if c["result"] in ("ok", "", None) else c["result"]
            rows.append(f"<tr><td>{E(when(c['created']))}</td><td>{E(c['username'] or '')}</td>"
                        f"<td>{E(COMMAND_LABEL.get(c['command'], c['command']))}</td><td>{E(result)}</td></tr>")
        body.append("<h2>Requests</h2>" + table(("Time", "User", "Request", "Result"), rows, "None yet."))
        rows = [f"<tr><td>{E(u['username'])}</td><td>{'Administrator' if u['role'] == 'admin' else 'Reader'}</td>"
                f"<td>{'All collections' if u['collections'] == '*' else E(u['collections'])}</td>"
                f"<td>{'Disabled' if u['disabled'] else 'Active'}</td></tr>"
                for u in con.execute("SELECT username, role, collections, disabled FROM users ORDER BY username")]
        body.append("<h2>Users</h2>" + table(("User", "Role", "Can read", "State"), rows, "None.")
                    + "<p class='hint'>Users and passwords are managed on the NAS: <code>docker exec -it docweb-web python3 -m ftc "
                      "adduser NAME --role viewer --collections \"A,B\"</code>. <code>disable-user NAME</code> and <code>enable-user NAME</code> "
                      "stop and allow a user.</p>")
        body.append("<h2>Error log</h2><p>One file with everything DocWeb knows about errors, to keep or to give to someone who helps you. "
                    "It holds no passwords, no documents and nothing people searched for. DocWeb sends it nowhere.</p>"
                    "<form class='actions' action='/errorlog'><button name='names' value='no' class='primary'>Download without names</button>"
                    "<button name='names' value='yes'>Download everything</button></form>"
                    "<p class='hint'>Without names, files, folders, collections and users get codes. Look through it before you pass it on. "
                    "<b>Everything</b> holds the names of your files and folders. Never post that one publicly.</p>")
        body.append("<h2>Updates</h2>" + table(("Time", "Change", "Result"), update_rows(), "No updates yet.")
                    + "<p class='hint'>Updates and the way back are started from a PC or on the NAS, never from this page. See docs/INSTALL.md.</p>")
        rows = [f"<tr><td>{E(when(a['ts']))}</td><td>{E(a['username'] or '')}</td><td>{E(a['ip'] or '')}</td>"
                f"<td>{E((a['action'] or '').replace('_', ' '))}</td><td>{E(a['detail'] or '')}</td></tr>"
                for a in con.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")]
        body.append("<details><summary>Who did what (latest 100)</summary>"
                    + table(("Time", "User", "Address", "Action", "Detail"), rows, "Nothing yet.") + "</details>")
        self.page(s, "System", "".join(body), lead=f"<p>DocWeb <a href='/whats-new'>{VERSION}</a>, see what is new. Project: "
                  f"<a href='{PROJECT}' target='_blank' rel='noopener noreferrer'>{PROJECT}</a> (needs the internet)</p>",
                  actions="<a class='button' href='/test'>Test report</a><a class='button' href='/live'>Live activity</a><a class='button' href='/reports'>Daily reports</a>", notice=NOTICES.get(q.get("m"), ""))

    def test_run(self, s):
        """Start the test, one at a time. A trial that still waits from before is used again."""
        with TEST_LOCK:
            if TEST and not TEST.get("done"):
                return self.redirect("/test")
            row = APP.control().execute("SELECT id FROM commands WHERE command='self_test' AND status='pending' ORDER BY id LIMIT 1").fetchone()
            if row is None:
                self.queue_command(s, "self_test", {})
                row = APP.control().execute("SELECT id FROM commands WHERE command='self_test' ORDER BY id DESC LIMIT 1").fetchone()
            TEST.clear()
            TEST.update(since=iso())
            try:
                threading.Thread(target=run_test, args=(row["id"],), daemon=True).start()
            except RuntimeError:            # no thread left. The next try must not find a test that never ends
                TEST.clear()
                raise
        self.redirect("/test")

    def test_page(self, s, q):
        test = dict(TEST)
        running = bool(test) and not test.get("done")
        lead = ("<p>DocWeb checks itself: the reading service, the conversion, every collection, this web page and the space. It also reads a few"
                " made-up documents. It changes nothing and sends nothing anywhere.</p>")
        look = "" if test else " class='primary'"
        button = f"<form class='inline' method='post' action='/test/run'>{self.csrf(s)}<button{look}>{'Run it again' if test else 'Run the test'}</button></form>"
        if running:
            return self.page(s, "Test report", f"<section class='state' role='status'><div><h2>The test is running</h2><p>For {elapsed(test['since'])}. Usually it takes less than a"
                             f" minute, and about {TEST_WAIT // 60 + 1} when the reading service does not answer. This page shows the result by itself.</p></div>"
                             "<div class='actions'><a class='button' href='/test'>Look now</a></div></section>", lead=lead, live=True)
        if not test:
            return self.page(s, "Test report", "<p class='empty'>No test since the web page started.</p>", lead=lead, actions=button)
        if test.get("problem"):
            return self.page(s, "Test report", f"<p class='note bad' role='alert'>The test could not be finished. The error was logged with the number {E(test['problem'])}.</p>",
                             lead=lead, actions=button)

        def shown(m):
            if m[1] == "doc":
                number, _, path = m[2].partition("|")
                return f"<a href='/doc?id={number}'><bdi>{path}</bdi></a>"
            return f"<bdi>{m[2]}</bdi>"

        def text(line):
            return assess.MARK.sub(shown, E(line))

        state, words = assess.verdict(test["parts"])
        body = [f"<section class='state {state}'><div><h2>{assess.WORDS[state]}</h2><p>{E(words)}. Finished at {E(when(test['done']))}.</p></div>"
                "<div class='actions'><a class='button primary' href='/test/report'>Download the report</a></div></section>"
                "<p class='hint'>In the downloaded file, files, folders and collections have codes instead of names. A name that DocWeb does not know can stand in a message, so look through it before you pass it on.</p>"]
        for p in test["parts"]:
            body.append(f"<details class='part'{'' if p.state == assess.OK else ' open'}><summary><span class='pill {p.state}'>{assess.WORDS[p.state]}</span>"
                        f" <b>{E(p.name)}</b> <span>{text(p.short)}</span></summary><ul>{''.join(f'<li>{text(line)}</li>' for line in p.lines)}</ul></details>")
        self.page(s, "Test report", "".join(body), lead=lead, actions=button)

    def test_report(self, s, q):
        test = dict(TEST)
        if not test.get("parts"):
            return self.redirect("/test")
        if not ZIP_LOCK.acquire(timeout=5):
            return self.problem_page(s, "Please wait", "Another file is being made. Try again in a minute.", "/test", 503)
        try:
            data = assess.report(APP.cfg, test["parts"], test["done"])
        finally:
            ZIP_LOCK.release()
        self.audit(s["username"], "test_report", "without names")
        self.send(data, ctype="text/markdown; charset=utf-8",
                  headers={"Content-Disposition": f"attachment; filename=\"DocWeb test report {test['done'][:10]}.md\""})

    def whats_new(self, s, q):
        self.page(s, "What's new", changelog_html())

    def guides(self, s, q):
        documents, pictures = [], []
        for key, (file, title, text) in GUIDES.items():
            if not (DOCS / file).is_file():
                continue
            load = f"<a class='button' href='/guide?name={key}&amp;download=1' aria-label='Download {E(title)}'>Download</a>"
            if file.endswith(".pdf"):
                documents.append(f"<li><div><b>{E(title)}</b><span>{E(text)}</span></div><div class='actions'>"
                                 f"<a class='button primary' href='/guide?name={key}' target='_blank' aria-label='Open {E(title)} in a new tab'>Open</a>{load}</div></li>")
            else:
                pictures.append(f"<li><a href='/guide?name={key}' target='_blank'><img src='/guide?name={key}' alt='{E(title)}. Opens in a new tab' loading='lazy'></a>"
                                f"<div><b>{E(title)}</b><span>{E(text)}</span></div>{load}</li>")
        body = (f"<h2>Documents</h2><ul class='guides'>{''.join(documents)}</ul>" if documents else "") + (
            f"<h2>Diagrams</h2><ul class='guides pictures'>{''.join(pictures)}</ul>" if pictures else "")
        self.page(s, "Guides", body or "<p class='empty'>The guides are missing in this installation.</p>",
                  lead=f"<p>For DocWeb {VERSION}. They are part of DocWeb and need no internet.</p>")

    def guide(self, s, q):
        file = DOCS / GUIDES.get(q.get("name"), ("",))[0]
        if not file.is_file():
            raise NotPermitted()
        disp = "attachment" if q.get("download") else "inline"
        with open(file, "rb") as f:
            self.send(f, ctype="application/pdf" if file.suffix == ".pdf" else "image/png",
                      headers={"Content-Disposition": f"{disp}; filename=\"{file.name}\""})

    def error_log(self, s, q):
        """One ZIP with everything about errors. Made on the spot, one at a time."""
        show = q.get("names") == "yes"
        if not ZIP_LOCK.acquire(timeout=5):
            return self.problem_page(s, "Please wait", "The error log is being made for somebody else. Try again in a minute.", "/admin", 503)
        try:
            with tempfile.TemporaryFile() as f:
                errorlog.write_zip(APP.cfg, f, show)
                f.seek(0)
                self.audit(s["username"], "error_log", "with names" if show else "without names")
                self.send(f, ctype="application/zip", headers={"Content-Disposition": "attachment; filename=\"DocWeb error log "
                          f"{iso()[:10]}{' with names' if show else ''}.zip\""})
        finally:
            ZIP_LOCK.release()

    def queue_command(self, s, command, args):
        con = APP.control()
        con.execute("INSERT INTO commands (created, username, command, args) VALUES (?,?,?,?)",
                    (iso(), s["username"], command, json.dumps(args, ensure_ascii=False)))
        con.commit()
        self.audit(s["username"], "command", f"{command} {json.dumps(args, ensure_ascii=False)}")

    def run_command(self, s, f):
        cmd = f.get("command", "")
        if cmd not in ("unfinished", "pause", "resume", "rescan", "retry_failed", "validate", "reprocess", "allow_retire"):
            return self.send("Unknown command", 400, "text/plain")
        args = {}
        if cmd == "reprocess":
            args = {"ids": [int(x) for x in f.get("ids", "").split(",") if x.strip().isdecimal()],
                    "include_manual": bool(f.get("include_manual"))}
        if cmd == "allow_retire":
            if f.get("collection") not in [c["name"] for c in APP.cfg["collections"]]:
                return self.send("Unknown collection", 400, "text/plain")
            args = {"collection": f["collection"]}
        self.queue_command(s, cmd, args)
        back = self.back(f, "/admin")
        self.redirect(back + ("&" if "?" in back else "?") + "m=sent")


def run_test(number):
    """In a thread of its own: wait for the live trial of the reading service, then look at everything."""
    try:
        trial, why, end = None, None, time.monotonic() + TEST_WAIT
        while trial is None and why is None:
            reg = APP.register()
            try:
                found, beat = reg.get_state("trial") or {}, (reg.get_state("heartbeat") or {}).get("ts")
            finally:
                reg.con.close()
            con = APP.control()
            row = con.execute("SELECT status, result, created FROM commands WHERE id=?", (number,)).fetchone()
            con.close()
            # an older user list that came back can count from a number that was used already
            if found.get("id") == number and row and age_seconds(found["since"]) <= age_seconds(row["created"]) + 2:
                trial = found
            elif row and row["status"] == "error":
                why = assess.STUCK, "The live trial did not end", assess.said(row["result"])
            elif beat is None or age_seconds(beat) > assess.SILENT:
                why = assess.STUCK, "The live trial could not start, because the reading service does not answer"
            elif time.monotonic() > end:
                why = assess.STUCK, f"The reading service did not answer within {duration(TEST_WAIT)}", "It may be busy with one long step. See Conversion"
            else:
                time.sleep(1)
        parts = assess.look(APP.cfg, trial, why, {k: list(v) for k, v in PAGE_TIMES.items() if v}, Server.turned_away, errorlog.STARTED)
        TEST.update(parts=parts, done=iso())
    except Exception as e:      # noqa: BLE001 - shown on the page with its number
        number = "-"
        try:
            number = note_error(e, "the test report")
        finally:
            TEST.update(problem=number, done=iso())


def first_run():
    return bool(SETUP_CODE) and not APP.control().execute("SELECT 1 FROM users LIMIT 1").fetchone()


def wait_for_worker(seconds=180.0):
    """An app installed from install.yaml gets settings and certificate from the worker. Never start without them."""
    from .first_start import wanted
    end = time.monotonic() + seconds
    while True:
        lacks = [str(p) for p in wanted() if not p.exists()]
        if setup_dir():                    # opening a missing user database would make an empty one, and that would replace the saved users
            lacks += [str(p) for p in [setup_dir() / "control/control.db"] if not p.exists()]
            lacks += ["restored users"] if (config_path().parent.parent / "control/restored").exists() else []
        if not lacks:
            try:
                db = config_path().parent.parent / "register/register.db"
                con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
                try:
                    row = con.execute("SELECT value FROM state WHERE key='heartbeat'").fetchone()
                    if row and json.loads(row[0]).get("version") == VERSION:
                        return
                finally:
                    con.close()
            except sqlite3.Error:
                pass
            lacks.append(f"worker heartbeat for {VERSION}")
        if time.monotonic() > end:
            raise SystemExit(f"Not there: {', '.join(lacks)}. Look at the log of docweb-worker.")
        time.sleep(0.5)


def tls_files(env=os.environ):
    """(cert, key) to use, None for plain HTTP. Asked for but missing stops the start: never fall back to HTTP."""
    cert, key = env.get("FTC_TLS_CERT"), env.get("FTC_TLS_KEY")
    if not cert and not key:
        return None
    lacks = [f"{name}={value or '(not set)'}" for name, value in (("FTC_TLS_CERT", cert), ("FTC_TLS_KEY", key))
             if not value or not Path(value).is_file()]
    if lacks:
        raise SystemExit(f"TLS is configured but these are missing: {', '.join(lacks)}. "
                         "DocWeb does not start without encryption. Put the certificate back (INSTALL A4) or remove both settings.")
    return cert, key


def open_app():
    """Settings and worker are there: from now on the real pages answer."""
    global APP, SETUP_CODE
    app = App()
    con = app.control()
    if not con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        code = secrets.token_hex(6)
        SETUP_CODE = f"{code[:4]}-{code[4:8]}-{code[8:]}"
        print(f"No users yet. Open the web page and make the first administrator with this code: {SETUP_CODE}", flush=True)
    con.close()
    APP = app
    web_log(f"INFO DocWeb {VERSION} web page started")


def open_gate(ctx):
    """In the background: wait until the setup page was filled in and the worker runs with the settings."""
    global GATE
    from .setup import use_timezone
    try:
        while not (read_place() and config_path().is_file()):
            time.sleep(0.5)
        wait_for_worker(float("inf"))
        use_timezone()
        certs = config_path().parent.parent / "certs"
        ctx.load_cert_chain(certs / "docweb.crt", certs / "docweb.key")
        open_app()
        GATE = None
        print("DocWeb is ready.", flush=True)
    except BaseException as e:      # noqa: BLE001 - a page that waits for ever helps nobody, Docker starts it again
        print(f"DocWeb could not start: {e}", flush=True)
        os._exit(1)


def setup_certs(seconds=180):
    """The certificate the worker makes at its first start, before anything is set up."""
    files = [setup_dir() / "certs" / n for n in ("docweb.crt", "docweb.key")]
    end = time.monotonic() + seconds
    while not all(p.is_file() for p in files):
        if time.monotonic() > end:
            raise SystemExit("The worker made no certificate. Look at the log of docweb-worker.")
        time.sleep(0.5)
    return files


def serve(host="0.0.0.0", port=8095):
    global GATE, TLS
    if setup_dir():
        from .setup import Gate, stay_read_only, writable_mounts
        if writable_mounts():              # never answer like this. Docker starts it again, normally that is enough
            time.sleep(5)
            raise SystemExit(f"The web page may only read the pools, but can write to {', '.join(sorted(writable_mounts().values()))}."
                             " DocWeb starts it again. If this stays, restart the app. It needs TrueNAS 24.10 or newer.")
        threading.Thread(target=stay_read_only, daemon=True).start()
        files = setup_certs()
        GATE = Gate(icon, hash_password)
    else:
        if os.environ.get("FTC_ADDRESS"):
            wait_for_worker()
        open_app()
        files = tls_files()
    httpd = Server((host, port), Handler)
    scheme = "http"
    if files:
        cert, key = files
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        # the handshake happens in the thread of each connection, so one that stays silent does not stop the others
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
        scheme, TLS = "https", True
    if GATE:
        threading.Thread(target=open_gate, args=(ctx,), daemon=True).start()
    print(f"DocWeb {VERSION} on {scheme}://{host}:{port}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    stop_cleanly()
    serve(port=int(os.environ.get("FTC_PORT", "8095")))
