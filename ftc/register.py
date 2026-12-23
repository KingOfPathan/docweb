"""SQLite register of every source file, run and event, plus per-collection search indexes.

The register uses rollback-journal mode (not WAL) so the web container can read it from a
read-only mount. It holds paths, hashes and statuses only. Document text lives in the
per-collection search databases, so each collection's text stays separate.
"""
import json
import re
import sqlite3
from pathlib import Path

from .common import ARABIC_DIGITS, ASCII_DIGITS, iso, normalise_for_search, setup_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    collection TEXT NOT NULL,
    rel_path TEXT NOT NULL,              -- path relative to the collection folder
    share_rel TEXT NOT NULL,             -- path relative to the shares root (for SMB links)
    ext TEXT,
    size INTEGER,
    mtime REAL,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    engine TEXT,
    processor TEXT,
    pages INTEGER,
    ocr_pages TEXT,                      -- JSON list
    languages TEXT,                      -- JSON list
    warnings TEXT,                       -- JSON list
    out_sha256 TEXT,
    beside_path TEXT,                    -- share_rel of the beside copy
    library_path TEXT,                   -- path relative to the library root
    output_origin TEXT,                  -- 'ftc' or 'manual'
    duration REAL,
    attempts INTEGER DEFAULT 0,
    next_try TEXT,
    last_error TEXT,
    last_success TEXT,
    first_seen TEXT,
    updated TEXT,
    duplicate_of INTEGER,
    validation TEXT,                     -- JSON
    UNIQUE(collection, rel_path)
);
CREATE INDEX IF NOT EXISTS files_status ON files(status);
CREATE INDEX IF NOT EXISTS files_sha ON files(sha256);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    mode TEXT, started TEXT, finished TEXT,
    counts TEXT, processor TEXT, settings TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts TEXT, level TEXT, collection TEXT, file_id INTEGER, action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""

CONTROL_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'viewer',
    collections TEXT NOT NULL DEFAULT '*', created TEXT, disabled INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, username TEXT, csrf TEXT, created TEXT, expires TEXT
);
CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY, created TEXT, username TEXT, command TEXT, args TEXT,
    status TEXT DEFAULT 'pending', handled TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts TEXT, username TEXT, ip TEXT, action TEXT, detail TEXT
);
"""


def connect(path, readonly=False):
    path = Path(path)
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=30)
        con.execute("PRAGMA journal_mode=DELETE")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


class Register:
    def __init__(self, state_dir, readonly=False):
        self.path = Path(state_dir) / "register" / "register.db"
        self.con = connect(self.path, readonly)
        if not readonly:
            self.con.executescript(SCHEMA)
            self.con.commit()

    # files
    def get(self, collection, rel_path):
        return self.con.execute("SELECT * FROM files WHERE collection=? AND rel_path=?",
                                (collection, rel_path)).fetchone()

    def by_id(self, fid):
        return self.con.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()

    def upsert(self, collection, rel_path, **fields):
        fields["updated"] = iso()
        row = self.get(collection, rel_path)
        for k in ("ocr_pages", "languages", "warnings", "validation"):
            if k in fields and not isinstance(fields[k], (str, type(None))):
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        if row is None:
            fields.setdefault("first_seen", iso())
            cols = ["collection", "rel_path"] + list(fields)
            self.con.execute(f"INSERT INTO files ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                             [collection, rel_path] + list(fields.values()))
        else:
            sets = ",".join(f"{k}=?" for k in fields)
            self.con.execute(f"UPDATE files SET {sets} WHERE id=?", list(fields.values()) + [row["id"]])
        self.con.commit()
        return self.get(collection, rel_path)

    def update_id(self, fid, **fields):
        fields["updated"] = iso()
        for k in ("ocr_pages", "languages", "warnings", "validation"):
            if k in fields and not isinstance(fields[k], (str, type(None))):
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        sets = ",".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE files SET {sets} WHERE id=?", list(fields.values()) + [fid])
        self.con.commit()

    def files(self, collection=None, status=None):
        q, a = "SELECT * FROM files WHERE 1=1", []
        if collection:
            q += " AND collection=?"
            a.append(collection)
        if status:
            q += " AND status=?"
            a.append(status)
        return self.con.execute(q + " ORDER BY collection, rel_path", a).fetchall()

    def find_sha(self, sha, exclude_id=None):
        return self.con.execute("SELECT * FROM files WHERE sha256=? AND id IS NOT ? ORDER BY id",
                                (sha, exclude_id)).fetchall()

    def counts(self, collection=None):
        q, a = "SELECT status, COUNT(*) n FROM files", []
        if collection:
            q += " WHERE collection=?"
            a.append(collection)
        return {r["status"]: r["n"] for r in self.con.execute(q + " GROUP BY status", a)}

    # events and runs
    def event(self, action, detail="", level="INFO", collection=None, file_id=None):
        self.con.execute("INSERT INTO events (ts,level,collection,file_id,action,detail) VALUES (?,?,?,?,?,?)",
                         (iso(), level, collection, file_id, action, detail))
        self.con.commit()

    def start_run(self, mode, settings):
        cur = self.con.execute("INSERT INTO runs (mode, started, processor, settings) VALUES (?,?,?,?)",
                               (mode, iso(), "ftc", json.dumps(settings, ensure_ascii=False)))
        self.con.commit()
        return cur.lastrowid

    def finish_run(self, run_id, counts):
        self.con.execute("UPDATE runs SET finished=?, counts=? WHERE id=?", (iso(), json.dumps(counts), run_id))
        self.con.commit()

    def set_state(self, key, value):
        self.con.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?,?)", (key, json.dumps(value)))
        self.con.commit()

    def forget_state(self, key):
        self.con.execute("DELETE FROM state WHERE key=?", (key,))
        self.con.commit()

    def get_state(self, key, default=None):
        r = self.con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default


class SearchIndex:
    """One FTS5 database per collection. Stores the normalised page text and an original snippet."""

    def __init__(self, state_dir, slug, readonly=False):
        self.path = Path(state_dir) / "register" / "search" / f"{slug}.db"
        self.readonly = readonly
        if readonly and not self.path.exists():
            self.con = None
            return
        self.con = connect(self.path, readonly)
        if not readonly:
            self.con.executescript(
                "CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5("
                "norm, original UNINDEXED, file_id UNINDEXED, page UNINDEXED, rel_path UNINDEXED,"
                "tokenize='unicode61 remove_diacritics 2')")
            self.con.commit()

    def replace_file(self, file_id, rel_path, pages):
        """pages: list of (page_number, text)."""
        with self.con:
            self.con.execute("DELETE FROM pages WHERE file_id=?", (file_id,))
            self.con.executemany(
                "INSERT INTO pages (norm, original, file_id, page, rel_path) VALUES (?,?,?,?,?)",
                [(normalise_for_search(t), t, file_id, n, rel_path) for n, t in pages if t.strip()])

    def remove_file(self, file_id):
        self.con.execute("DELETE FROM pages WHERE file_id=?", (file_id,))
        self.con.commit()

    def search(self, query, limit=50, file_id=None, offset=0, types=()):
        if self.con is None:
            raise sqlite3.OperationalError("Search index unavailable")
        q = to_fts_query(query)
        if not q:
            return []
        scope = " AND file_id=?" if file_id is not None else ""
        order = "page, rowid" if scope else "score, file_id, page, rowid"
        args = [q, file_id] if scope else [q]
        if types:                # here and not afterwards, because the limit would cut matches off. LIKE takes capitals as equal
            scope += " AND (" + " OR ".join(["rel_path LIKE ?"] * len(types)) + ")"
            args += ["%" + t for t in types]
        return self.con.execute(
            "SELECT file_id, page, rel_path, original, snippet(pages, 0, '[', ']', ' ... ', 24) AS snip,"
            " bm25(pages) AS score FROM pages WHERE pages MATCH ?"
            f"{scope} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()


# ------------------------------------------------------------------ what a person types

OPERATORS = ("AND", "OR", "NOT")
QUOTES = str.maketrans({**dict.fromkeys("“”„«»", '"'), "\0": " "})
GROUP_RE = re.compile(r"""\(((?:"[^"]*"|[^()"])*\s(?:AND|OR|NOT)\s(?:"[^"]*"|[^()"])*)\)""")


def query_tokens(query):
    """Words, "phrases" and operators. -word is read as NOT word."""
    out = []
    for t in re.findall(r'"[^"]+"|[^\s"]+', query):
        out += ["NOT", t[1:]] if out and re.match(r"-[^\W\d]", t) else [t]
    return out


def bare(token):
    """The token without punctuation around it, so that leave? and (20) are the words they hold."""
    return re.sub(r"^\W+|\W+$", "", token)


def forms(term):
    """The same term as it may be written: 3500 and 3,500, Western and Arabic digits."""
    t = term.translate(ASCII_DIGITS)
    out = [t]
    if re.fullmatch(r"[1-9]\d{3,14}|[1-9]\d{0,2}(?:,\d{3}){1,4}", t):
        n = t.replace(",", "")
        out = [n, f"{int(n):,}"]
    return list(dict.fromkeys(out + [x.translate(ARABIC_DIGITS) for x in out]))


def query_terms(query, trim=bare):
    """The words and phrases that are looked for, without operators and without what follows NOT."""
    out, previous = [], ""
    for t in query_tokens(query.translate(QUOTES)):
        if t not in OPERATORS and previous != "NOT" and trim(t):
            out.append(trim(t))
        previous = t
    return list(dict.fromkeys(out))


def make_snippet(original, user_query, width=3):
    """A readable excerpt from the original text: the lines around the first matching term."""
    terms = [normalise_for_search(f) for t in query_terms(user_query) for f in forms(t)]
    lines = [l for l in original.splitlines() if l.strip()]
    for i, l in enumerate(lines):
        nl = normalise_for_search(l)
        if any(t in nl for t in terms):
            return " / ".join(x.strip() for x in lines[max(0, i - 1):i + width])
    return " / ".join(x.strip() for x in lines[:width])


def to_fts_query(user_query):
    """Turn what a person types into a safe FTS5 query, or "" when there is nothing to look for.

    Supports "exact phrases", AND, OR, NOT, brackets around words with operators, word* for word beginnings, and
    plain words (all words required by default). Everything else is quoted, so punctuation such as 16.4.9 or 7310/2026 cannot break
    the query. AND is always written out, because FTS5 reads a b after NOT as one group."""
    groups = []

    def build(text):
        out, op = [], None
        for t in query_tokens(text):
            if t in OPERATORS:
                op = "NOT" if "NOT" in (t, op) else t
                continue
            if t[0] == "\0":
                piece = groups[int(t[1:])]
            else:
                star = "*" if t.endswith("*") else ""            # maint* finds maintenance
                ways = [f'"{normalise_for_search(f)}"{star}' for f in forms(bare(t))] if bare(t) else []
                piece = f"({' OR '.join(ways)})" if len(ways) > 1 else "".join(ways)
            if not piece:
                continue
            if out:
                out.append(op or "AND")
            elif op == "NOT":
                return ""                   # NOT alone has nothing to take away from
            out.append(piece)
            op = None
        return " ".join(out)

    def group(m):
        inner = build(m[1])
        groups.append(f"({inner})" if inner else "")
        return f" \0{len(groups) - 1} "

    q, n = user_query.translate(QUOTES), 1
    while n:
        q, n = GROUP_RE.subn(group, q)
    return build(q)


def control_db(state_dir, readonly=False):
    path = (setup_dir() or Path(state_dir)) / "control" / "control.db"      # the web page may write only there
    con = connect(path, readonly)
    if not readonly:
        con.executescript(CONTROL_SCHEMA)
        con.commit()
    return con
