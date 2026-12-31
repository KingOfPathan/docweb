"""What went wrong, in full, and one ZIP of it for a person who helps.

record() writes one line per error to a file: the worker beside its log, the web page in its own writable place.
write_zip() collects everything on request. Never inside: passwords, sessions, the setup code, keys, search words,
network addresses of people, the text of documents. Nothing is sent anywhere.
"""
import bisect
import contextlib
import csv
import hashlib
import io
import json
import logging
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import traceback
import zipfile
from collections import Counter
from pathlib import Path

import yaml

from .common import OUT_SUFFIX, SUPPORTED, UNSUPPORTED, VERSION, iso, now, setup_dir
from .health import worker_health
from .register import Register, control_db

FILE_BYTES = 5_000_000        # per file. The one before it is kept too, then the oldest goes
SAME_IN_FULL = 20             # equal errors after this many get a short line without traceback
STARTED = iso()
_LOCK = threading.Lock()
_SAME = {}                    # what the error is -> (number of the first, how many)


def web_place(state_dir):
    """The only folder the web page may write to."""
    return (setup_dir() or Path(state_dir)) / "control"


def append(path, line):
    with _LOCK:
        path.parent.mkdir(exist_ok=True)
        if path.is_file() and path.stat().st_size > FILE_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def outside_program(exc):
    """Name, end code and message of the program that failed. Not its output, which is text of the document."""
    seen = set()
    while exc and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            cmd = exc.cmd if isinstance(exc.cmd, (list, tuple)) else [exc.cmd]
            return {"program": Path(str(cmd[0])).name, "command": " ".join(map(str, cmd))[:2000],
                    "exit_code": getattr(exc, "returncode", None), "time_limit": getattr(exc, "timeout", None),
                    "message": (exc.stderr or b"").decode("utf-8", "replace")[:65536]}
        exc = exc.__cause__ or exc.__context__
    return None


def room():
    """Free memory and temporary space, in MB."""
    out = {}
    for name, path in (("memory_used", "/sys/fs/cgroup/memory.current"), ("memory_limit", "/sys/fs/cgroup/memory.max")):
        with contextlib.suppress(OSError, ValueError):
            out[name] = int(Path(path).read_text()) // 1048576
    with contextlib.suppress(OSError, StopIteration):
        out["memory_free_nas"] = next(int(line.split()[1]) // 1024 for line in open("/proc/meminfo") if line.startswith("MemAvailable"))
    with contextlib.suppress(OSError):
        out["tmp_free"] = shutil.disk_usage(tempfile.gettempdir()).free // 1048576
    return out


def record(folder, part, exc, hide=(), **facts):
    """Write one error down and return its number. Never raises: a full disk must not cause a second error.
    hide: words that must not be in the file, for example what a person searched for."""
    number = f"{part[0].upper()}{now():%y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    try:
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        program = outside_program(exc)
        last = traceback.extract_tb(exc.__traceback__)[-1:]
        kind = " ".join([type(exc).__name__, *(f"{Path(f.filename).name}:{f.lineno}" for f in last),
                         *([f"{program['program']} {program['exit_code']}"] if program else [])])
        words = sorted({w for h in hide for w in (h, *h.split()) if len(w) > 1}, key=len, reverse=True)

        def hidden(text):
            return re.sub("|".join(map(re.escape, words)), "(hidden)", text, flags=re.I) if words else text

        entry = {"number": number, "time": iso(), "version": VERSION, "part": part, "kind": kind, "error": hidden(str(exc)[:4000]), **facts}
        with _LOCK:
            first, count = _SAME.get((part, kind), (number, 0))
            if len(_SAME) > 5000:
                _SAME.clear()
            _SAME[part, kind] = first, count + 1
        if count < SAME_IN_FULL:
            entry.update(room=room(), program=program, traceback=hidden(trace[-20000:]))
        else:
            entry["same_as"] = first
        append(Path(folder) / f"{part}-errors.jsonl", json.dumps(entry, ensure_ascii=False, default=str))
    except Exception:      # noqa: BLE001
        logging.getLogger("ftc").exception("the error could not be written to the error log")
    return number


# ---------------------------------------------------------------- names

def low(text):
    """Small letters, one for one, so that positions stay the same."""
    out = text.lower()
    return out if len(out) == len(text) else "".join(c.lower() if len(c.lower()) == 1 else c for c in text)


ENDINGS = {e[1:] for e in (*SUPPORTED, *UNSUPPORTED)} | {"md"}
CODE = re.compile(r"(?:name|collection|user|office|path)-[0-9a-f]{8}")
IPV4 = re.compile(r"(?<!\d)\d{1,3}(?:\.\d{1,3}){3}(?!\d)")
COLONS = re.compile(r"[0-9a-f.:]{3,}", re.I)          # one simple run, so that long hashes cost no time


def no_addresses(text):
    """IPv6 and hardware addresses go as a whole, also after a label. A time has only two colons and stays."""
    text = COLONS.sub(lambda m: "(address)" if m[0].count(":") > 4 or ("::" in m[0] and m[0].strip(":.")) else m[0], text)
    return IPV4.sub("(address)", text)


SECRET = re.compile(r"pass|pwd|secret|token|csrf|session|cookie|credential|hash$|api.?key|_key$", re.I)
# Columns that hold only words of DocWeb itself. A document named "status" must not change them.
OWN_WORDS = {"number", "time", "version", "part", "kind", "step", "type", "engine", "status", "level", "action", "command", "ext", "processor", "ts",
             "created", "started", "finished", "first_seen", "last_success", "next_try", "updated", "since", "same_as", "next"}
PLAIN_SETTINGS = {"ocr", "ocr_window", "report_time", "orphan_beside"}


class Names:
    """Takes the names of files, folders, collections, people and the office out of texts. Each name becomes a short code
    that stays the same, so one file can be followed. With show, only people and secrets are taken out."""

    def __init__(self, show, salt):
        self.show, self.salt, self.known, self.words, self.sorted = show, salt, {}, {}, None
        self.endings = re.compile(r"[^/\\'\":\n]*\.(?:" + "|".join(ENDINGS) + r")\b", re.I)
        self.roots = re.compile(r"(?!)")

    def code(self, name, kind="name"):
        ending = re.search(r"\.(\w{1,7})$", name)
        ending = ending if ending and ending[1].lower() in ENDINGS and kind in ("name", "path") else None
        return f"{kind}-{hashlib.sha256((self.salt + name).encode()).hexdigest()[:8]}" + (f"({ending[1].lower()})" if ending else "")

    @staticmethod
    def plain(name):
        return re.sub(r"^\W+|\W+$", "", low(name))

    def one(self, name, kind="name"):
        """The code of a text that is a name as a whole, also when no list knows it."""
        return self.known.get(self.plain(name)) or self.code(name, kind)

    def add(self, name, kind="name"):
        """A name that may stand anywhere in a text. Short numbers stay, or no date could be read any more."""
        words = list(re.finditer(r"\w+", low(name or "")))
        if not words or re.fullmatch(r"[\W\d]{1,5}", name):
            return
        first = words[0][0]
        self.known.setdefault(self.plain(name), self.code(name, kind))
        self.words[first] = max(self.words.get(first, 0), len(words))
        self.sorted = None

    def add_path(self, path):
        for part in (path or "").split("/"):
            self.add(part)
            self.add(re.sub(r"\.\w{1,5}$", "", part.removesuffix(OUT_SUFFIX)))

    def text(self, text):
        small, out, at = low(text), [], 0
        words = [m.span() for m in re.finditer(r"\w+", small)]
        for i, (begin, end) in enumerate(words):
            most = self.words.get(small[begin:end]) if begin >= at else None
            if not most:
                continue
            code = None
            for _, end in reversed(words[i:i + most]):          # the longest name first
                if code := self.known.get(small[begin:end]):
                    break
            if not code and i + most >= len(words) and len(small) - begin > 3:        # a message that was cut in the middle of a name
                self.sorted = self.sorted or sorted(self.known)
                near = self.sorted[(n := bisect.bisect_left(self.sorted, small[begin:])):n + 1]
                if near and near[0].startswith(small[begin:]):
                    code, end = self.known[near[0]], len(small)
            if code:
                out += [text[at:begin], code]
                at = end
        text = no_addresses("".join(out) + text[at:])
        if self.show:
            return text
        text = self.roots.sub(lambda m: m[1] + self.code(m[2], "path"), text)
        text = self.endings.sub(lambda m: self.code(m[0].strip()), text)       # a file that no list knows
        # what else looks like folder/folder. Places of programs begin with a slash and stay readable
        return re.sub(r"(?<![\w/.)-])(?!Input/output )[^\s/:'\"(),=]+(?:/[^\s/:'\"(),]+)+", lambda m: "/".join(
            p if CODE.match(p) else self.code(p) for p in m[0].split("/")), text)

    def log(self, line):
        """A line of a log. Its time and level stay readable."""
        head = re.match(r"\d{4}-\d\d-\d\d\S*(?: \d\d:\S+)?(?: (?:DEBUG|INFO|WARNING|ERROR|CRITICAL))? ", line)
        return (head[0] if head else "") + self.text(line[head.end() if head else 0:])

    def all(self, value):
        """The same for everything inside lists and settings."""
        if isinstance(value, dict):
            return {self.text(str(k)): "(hidden)" if SECRET.search(str(k)) else self.all(v)
                    for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.all(v) for v in value]
        return self.text(value) if isinstance(value, str) else value

    def hard(self, value):
        """Settings and arguments: every text in them is a name until proved otherwise."""
        if self.show:
            return self.all(value)
        if isinstance(value, dict):
            return {k: "(hidden)" if SECRET.search(str(k)) else self.hard(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.hard(v) for v in value]
        return self.one(value) if isinstance(value, str) and value else value

    def row(self, row):
        """One error or one line of a table. The names of the columns stay."""
        out = {}
        for k, v in row.items():
            if k in OWN_WORDS or not v:
                out[k] = v
            elif k == "args":
                out[k] = json.dumps(self.hard(json.loads(v)), ensure_ascii=False)
            elif k == "username":
                out[k] = self.one(v, "user")
            elif k == "collection" and not self.show:
                out[k] = self.one(v, "collection")
            elif k in ("path", "rel_path") and not self.show:
                out[k] = "/".join(self.one(p) for p in v.split("/"))
            else:
                out[k] = self.all(v)
        return out


def salt_of(state_dir):
    """Kept beside the user list, so the codes are the same next time and nobody can work out a name from one."""
    path = web_place(state_dir) / "error-log-codes"
    with contextlib.suppress(FileExistsError), open(path, "x", encoding="ascii") as f:
        f.write(secrets.token_hex(16))
    return path.read_text("ascii")


# ---------------------------------------------------------------- the ZIP

def tail(path, size=FILE_BYTES):
    """The end of a log, as lines."""
    with open(path, "rb") as f:
        f.seek(max(0, path.stat().st_size - size))
        cut = f.tell() > 0
        return f.read().decode("utf-8", "replace").splitlines()[cut:]


LIMITS = """- TrueNAS itself, a power cut, or why the app was stopped from outside. Only the missing last line of the log shows it.
- A page that was read wrongly without an error.
- The documents and their text. A message of an outside program can quote a few letters of a document.
- Passwords, sessions, the setup code, keys, what people searched for and their network addresses.
"""


def learn_users(names, state):
    con = control_db(state, readonly=True)
    try:
        users = [r[0] for r in con.execute("SELECT username FROM users UNION SELECT username FROM commands WHERE username IS NOT NULL")]
    finally:
        con.close()
    for user in users:
        names.add(user, "user")


def learn_settings(names, cfg):
    for c in cfg["collections"]:
        names.add(c["name"], "collection")
        names.add(c["slug"], "collection")
        for source in c["sources"]:
            names.add(source["label"])
            names.add_path(source["path"])
    for value in (cfg.get("company"), cfg.get("smb_host")):
        names.add(value, "office")
    names.add_path(str(cfg.get("shares_host_root", "")).removeprefix("/mnt/"))
    roots = {str(cfg["shares_root"]), str(cfg["library_root"]), "/host", "/mnt", "/shares", "/library"}
    # what is left of a path after the known names: a file or folder that is in no list
    names.roots = re.compile("((?:" + "|".join(re.escape(r) for r in sorted(roots, key=len, reverse=True)) + r")/)([^'\"\n]+)")


def learn_register(names, reg):
    for table in ("files", "events"):
        for r in reg.con.execute(f"SELECT DISTINCT collection FROM {table} WHERE collection IS NOT NULL"):
            names.add(r[0], "collection")
    for r in reg.con.execute("SELECT rel_path, share_rel, beside_path, library_path FROM files"):
        for path in set(r):
            names.add_path(path)


def write_zip(cfg, target, show):
    """Everything known about errors, into the open file target. A part that cannot be read is named in MISSING.md."""
    state, control = Path(cfg["state_dir"]), web_place(cfg["state_dir"])
    names, missing, summary = Names(show, salt_of(state)), [], []
    z = zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED)

    @contextlib.contextmanager
    def part(what):
        try:
            yield
        except Exception as e:      # noqa: BLE001 - the rest is still useful
            missing.append(f"- {what}: {names.text(f'{type(e).__name__}: {e}')}")

    def table(name, rows):
        with z.open(name, "w") as raw, io.TextIOWrapper(raw, "utf-8", errors="replace", newline="") as out:
            w = csv.writer(out)
            w.writerow([c[0] for c in rows.description])
            for r in rows:                     # one by one, a big register does not fit into the memory
                r = dict(r)
                if not show:                   # a collection or folder that is gone from the settings and the register
                    names.add(r.get("collection"), "collection")
                    where = str(r.get("detail") or "").split(": ")[0]
                    names.add_path(where if "/" in where else "")
                # a cell that starts like a formula is not one
                w.writerow("'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in names.row(r).values())

    reg, complete = None, False
    with part("the names of the users"):
        learn_users(names, state)
    if not show:
        learn_settings(names, cfg)
    with part("the register"):
        reg = Register(state, readonly=True)
        if not show:
            learn_register(names, reg)
        complete = True
    if not show:
        summary.append("**Look through the files before you pass them on.** " + (
            "A name that DocWeb does not know can stand in a message.\n" if complete else
            "The register could not be read completely, so many names were found by their endings and places only.\n"))
    health = {"status": "unknown"}
    with part("the state of the worker"):
        health = worker_health(cfg)

    entries, kinds = [], Counter()
    with part("errors.jsonl"):
        files = [f for folder, who in ((state / "logs", "worker"), (control, "web")) for f in
                 (folder / f"{who}-errors.jsonl.1", folder / f"{who}-errors.jsonl") if f.is_file()]
        seen = {}
        with z.open("errors.jsonl", "w") as out:
            for file in files:
                for line in tail(file, 2 * FILE_BYTES):
                    try:
                        entry = json.loads(line)
                        if not show:                # a document the register does not know any more, or cannot be asked about
                            names.add(entry.get("collection"), "collection")
                            names.add_path(entry.get("path"))
                        entry = names.row(entry)
                        kind = f"{entry['part']}: {entry['kind']}"
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
                    kinds[kind] += 1
                    first = seen.setdefault(kind, [entry.get("time"), None, None])
                    first[1:] = entry.get("time"), str(entry.get("error"))[:200].replace("\n", " ")
                    out.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8", "replace"))
        entries = [f"| {n} | {kind.replace('|', '/')} | {seen[kind][0]} | {seen[kind][1]} | {seen[kind][2].replace('|', '/')} |"
                   for kind, n in kinds.most_common(30)]

    counts = {}
    if reg is not None:
        with part("documents.csv"):
            table("documents.csv", reg.con.execute(
                "SELECT id, collection, rel_path, ext, size, pages, status, attempts, engine, processor, ocr_pages, warnings, last_error,"
                " duration, first_seen, last_success, next_try, updated FROM files WHERE warnings NOT IN ('', '[]') OR status NOT IN"
                " ('success','skipped_existing','queued','queued_force','deferred','orphan','detached') ORDER BY id"))
        with part("events.csv"):
            table("events.csv", reg.con.execute("SELECT * FROM (SELECT * FROM events WHERE action NOT IN ('new','converted')"
                                                " ORDER BY id DESC LIMIT 20000) ORDER BY id"))
        with part("runs.csv"):
            table("runs.csv", reg.con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 500"))
        with part("state.json"):
            keep = {r["key"]: json.loads(r["value"]) if r["size"] < 50_000 else f"({r['size']} letters, too long)" for r in reg.con.execute(
                "SELECT key, length(value) AS size, substr(value, 1, 50000) AS value FROM state WHERE key NOT LIKE 'pending:%'"
                " AND key NOT LIKE 'revision:%' AND key NOT LIKE 'again:%'")}
            if not show:                     # names that no list knows, only how many
                for k in keep:
                    names.add_path(k.partition(":")[2])
                keep = {k: len(v or ()) if k.startswith(("unnamed", "unfinished")) else v for k, v in keep.items()}
            z.writestr("state.json", json.dumps(names.all(keep), ensure_ascii=False, indent=1))
        with part("the counts of each collection"):
            counts = {c["name"]: reg.counts(c["name"]) for c in cfg["collections"]}
        with part("the check of the register"):
            summary.append(f"Check of the register: {reg.con.execute('PRAGMA quick_check').fetchone()[0]}\n")
        reg.con.close()
    with part("commands.csv"):
        con = control_db(state, readonly=True)
        try:
            table("commands.csv", con.execute("SELECT * FROM commands ORDER BY id DESC LIMIT 1000"))
        finally:
            con.close()
    with part("worker.log"):
        logs = sorted((state / "logs").glob("ftc-*.log"))[-2:]
        if not logs:
            raise FileNotFoundError("no log yet")
        with z.open("worker.log", "w") as out:
            for file in logs:
                for line in tail(file):
                    out.write((names.log(line) + "\n").encode("utf-8", "replace"))
    with part("web.log"):
        z.writestr("web.log", "".join(names.log(line) + "\n" for line in tail(control / "web.log")))
    with part("settings.yaml"):
        z.writestr("settings.yaml", yaml.safe_dump({k: "(hidden)" if SECRET.search(k) else v if k in PLAIN_SETTINGS else names.hard(v) for k, v in json.loads(json.dumps(cfg)).items()}, allow_unicode=True, sort_keys=False))
    with part("packages.txt"):
        z.writestr("packages.txt", (Path(__file__).parents[1] / "PACKAGES.txt").read_text("utf-8"))
    with part("updates.jsonl"):
        file = state / "config" / "updates.jsonl"
        if file.is_file():
            z.writestr("updates.jsonl", "".join(names.text(line) + "\n" for line in tail(file)))
    with part("system.json"):
        space = {}
        for name in ("shares_root", "library_root", "state_dir"):
            with contextlib.suppress(OSError):
                u = shutil.disk_usage(cfg[name])
                space[name] = {"total_mb": u.total // 1048576, "free_mb": u.free // 1048576}
        search = {}
        for file in sorted((state / "register" / "search").glob("*.db")):
            try:
                con = sqlite3.connect(f"file:{file}?mode=ro", uri=True, timeout=5)
                con.execute("SELECT rowid FROM pages LIMIT 1").fetchone()
                con.close()
                search[names.text(file.stem)] = {"opens": True, "mb": file.stat().st_size // 1048576}
            except sqlite3.Error as e:
                search[names.text(file.stem)] = {"opens": False, "error": str(e)}
        killed = Path("/sys/fs/cgroup/memory.events")
        z.writestr("system.json", json.dumps({
            "docweb": VERSION, "web_page_since": STARTED, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "kernel": platform.release(), "processors": os.cpu_count(), "load": os.getloadavg() if hasattr(os, "getloadavg") else None,
            "web_page_room_mb": room(), "web_page_memory_events": killed.read_text().split("\n") if killed.is_file() else None,
            "space": space, "search_indexes": search, "health": health}, indent=1))
    if show:
        with part("mounts.txt"):
            z.writestr("mounts.txt", Path("/proc/self/mountinfo").read_text("utf-8", "replace"))
    else:
        missing.append("- mounts.txt and the lists of unreadable names: left out, because this file is without names")

    lines = [f"# DocWeb error log, {iso()}", "",
             "**Holds names of files and folders. Do not post it publicly.**" if show else
             "Without names: every file, folder, collection and user has a code. The same code is always the same name.", "",
             f"DocWeb {VERSION}. State of the worker: {health}", "", *summary]
    lines += ["## Documents by state", ""] + [f"- {names.text(c)}: " + (", ".join(f"{k} {v}" for k, v in sorted(n.items())) or "none")
                                               for c, n in counts.items()] + [""]
    lines += ["## Most frequent errors", ""] + (["| Times | What and where | First | Last | Last message |", "|---|---|---|---|---|", *entries]
                                                if entries else ["None written down since DocWeb 1.15.0."]) + [""]
    lines += ["## Files", "", f"- errors.jsonl: every error, one per line. The same error after {SAME_IN_FULL} times is short", "- documents.csv: documents that failed or need care",
              "- events.csv: what happened, without documents that were found or converted", "- worker.log, web.log: the logs",
              "- runs.csv, commands.csv, state.json, settings.yaml, system.json, packages.txt: the rest", "- MISSING.md: what is not here"]
    z.writestr("SUMMARY.md", "\n".join(lines) + "\n")
    z.writestr("MISSING.md", "# Not in this file\n\n" + ("\n".join(missing) + "\n\n" if missing else "")
               + "Never in it, or not known to DocWeb:\n\n" + LIMITS)
    z.close()
