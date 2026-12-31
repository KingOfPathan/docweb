"""The test report: how DocWeb is doing, what is slow and where it is stuck, with a verdict for each part.

look() reads everything once and changes nothing. A name of a file, folder or collection is put into a text only through
mark(), and every message of a program through said(). So the page can show the names, and the file to pass on has codes.
"""
import contextlib
import datetime
import json
import os
import platform
import re
import shutil
import sqlite3
import statistics
import time
from collections import Counter
from pathlib import Path

from . import errorlog
from .common import PROBLEMS, READY, VERSION, WAITING, iso, library_places
from .health import _age, overdue
from .register import Register, SearchIndex

OK, LOOK, STUCK = "ok", "warn", "bad"
WORDS = {OK: "OK", LOOK: "Needs attention", STUCK: "Stuck or broken"}
MARK = re.compile("\x01(\\w+)\x02([^\x03]*)\x03")
DAY = 86400
# When something counts as slow or stuck, in seconds
SILENT, PAGE_LONG, PAGE_SLOW, SEARCH_SLOW = 180, 900, 2, 3


def mark(kind, value):
    clean = re.sub("[\x00-\x1f]", " ", str(value))
    return f"\x01{kind}\x02{clean}\x03"


def said(message, length=300):
    """What a program or an error said. It can hold names, and it can be cut in the middle of one."""
    return mark("text", " ".join(str(message or "no message").split())[:length])


def private(message):
    """A message about a setting or a place. It can hold a name that no list knows, so only the page shows it."""
    return mark("page", " ".join(str(message).split())[:300])


def document(row):
    return mark("doc", f"{row['id']}|{row['rel_path']}")


def many(n, one):
    return f"{n:,} {one}{'' if n == 1 else 's'}"


def long(seconds):
    minutes = int(seconds) // 60
    if minutes >= 2880:
        return f"{minutes // 1440} days"
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min" if minutes else f"{int(seconds)} s"


class Part:
    """One part of the report. The worst thing found decides its verdict and its headline."""

    def __init__(self, name):
        self.name, self.state, self.short, self.lines = name, OK, "", []

    def say(self, line):
        self.lines.append(line)

    def find(self, state, short, *advice):
        if (OK, LOOK, STUCK).index(state) > (OK, LOOK, STUCK).index(self.state):
            self.state, self.short = state, short
        self.lines.append(short + "".join(f". {a}" for a in advice))


# ---------------------------------------------------------------- the parts

def service(p, cfg, reg, trial):
    hb = reg.get_state("heartbeat") or {}
    age = _age(hb.get("ts"))
    if age is None or age > SILENT:
        p.find(STUCK, "The reading service gives no sign of life" + (f" for {long(age)}" if age is not None else ""),
               "Look in TrueNAS if docweb-worker runs, and at its log")
    else:
        p.short = f"last sign of life {long(age)} ago"
    if hb.get("version") and hb["version"] != VERSION:
        p.find(LOOK, f"The reading service is DocWeb {hb['version']}, the web page is {VERSION}", "The update is not finished. Restart the app in TrueNAS")
    if hb.get("paused"):
        p.find(LOOK, "DocWeb is paused, so nothing is converted", "Press Resume under System")
    for error in hb.get("config_errors") or []:
        p.find(LOOK, "A setting was refused", private(error))
    if missing := [t for t, v in (hb.get("tools") or {}).items() if v == "missing"]:
        p.find(STUCK, "Programs are missing in the image: " + ", ".join(missing))
    starts = []
    for file in sorted((Path(cfg["state_dir"]) / "logs").glob("ftc-*.log"))[-2:]:
        starts += [m[1] for line in errorlog.tail(file) if (m := re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d):\d\d\S* INFO DocWeb \S+ worker started", line))]
    week = f"{datetime.datetime.now() - datetime.timedelta(days=7):%Y-%m-%d %H:%M}"
    starts = [s for s in starts if s >= week]
    text = f"Started {many(len(starts), 'time')} in the last 7 days" + (f", newest {', '.join(starts[-5:])}" if starts else "")
    if len(starts) > 7:
        p.find(LOOK, text, "An app that starts again and again is stopped from outside or runs out of memory")
    else:
        p.say(text)
    if trial and trial.get("memory_kills"):
        p.find(LOOK, f"The system ended a program {many(trial['memory_kills'], 'time')} for lack of memory since the last start")
    if trial and trial.get("room"):
        p.say("Memory and temporary space of the reading service, in MB: " + ", ".join(f"{k} {v:,}" for k, v in trial["room"].items()))


def live_trial(p, trial, why):
    if not trial:
        return p.find(*why)
    if not trial["files"]:
        return p.find(LOOK, "The made-up documents were not tried", trial.get("skipped") or "no reason was given", "Run the test again later")
    bad = [f for f in trial["files"] if not f["ok"]]
    for f in trial["files"]:
        p.say(f"{f['name']}: " + (f"read correctly in {f['seconds']} s" if f["ok"] and not f["problem"] else said(f["problem"])))
    if bad:
        p.find(STUCK if len(bad) == len(trial["files"]) else LOOK, f"{len(bad)} of {len(trial['files'])} made-up documents were not read correctly")
    else:
        p.short = f"{len(trial['files'])} made-up documents read correctly"


def web_page(p, cfg, reg, pages, busy, since):
    slow = 0
    for route, times in sorted(pages.items()):
        middle = statistics.median(times)
        text = f"{route}: {many(len(times), 'time')}, usually {middle:.1f} s, slowest {max(times):.1f} s"
        if middle > PAGE_SLOW:
            slow += 1
            p.find(LOOK, f"The page {route} is slow", text)
        else:
            p.say(text)
    p.say(f"Measured since the web page started, {since[:16].replace('T', ' ')}")
    if busy:
        p.find(LOOK, f"{many(busy, 'request')} turned away because too many came at once")
    for c in cfg["collections"]:
        start = time.monotonic()
        try:
            index = SearchIndex(cfg["state_dir"], c["slug"], readonly=True)
            if index.con is None and reg and not any(reg.counts(c["name"]).get(s) for s in READY):
                p.say(f"Search in {mark('collection', c['name'])}: nothing to search yet")
                continue
            index.search("the", 101)
            index.con.close()
        except sqlite3.Error as e:
            p.find(LOOK, f"Search does not work in {mark('collection', c['name'])}", said(e))
            continue
        took = time.monotonic() - start
        if took > SEARCH_SLOW:
            slow += 1
            p.find(LOOK, f"Search in {mark('collection', c['name'])} is slow, {took:.1f} s")
        else:
            p.say(f"Search in {mark('collection', c['name'])}: {took:.1f} s")
    if p.state == OK:
        p.short = "pages and search answer quickly"


def window(cfg):
    """The hours for long scans. Nobody checks this setting when it is read, so anything could stand there."""
    try:
        start, end = (datetime.time.fromisoformat(x.strip()) for x in cfg["ocr_window"].split("-"))
    except (ValueError, AttributeError):
        return "not valid"
    return f"{start:%H:%M}-{end:%H:%M}"


def conversion(p, cfg, reg):
    con, progress = reg.con, reg.get_state("progress") or {}
    paused = progress.get("phase") == "paused" or (reg.get_state("heartbeat") or {}).get("paused")
    counts = reg.counts()
    waiting = sum(counts.get(s, 0) for s in WAITING)
    day, week = (con.execute("SELECT COUNT(*) FROM files WHERE output_origin='ftc' AND unixepoch(last_success)>?", (time.time() - n * DAY,)).fetchone()[0]
                 for n in (1, 7))
    p.short = f"{waiting:,} waiting, {day:,} converted in the last 24 hours" if waiting else "nothing is waiting"
    p.say("All documents by state: " + (", ".join(f"{k} {v:,}" for k, v in sorted(counts.items())) or "none"))
    p.say(f"Documents converted: {day:,} in the last 24 hours, {week:,} in the last 7 days")
    if waiting and day:
        p.say(f"At this speed the {many(waiting, 'waiting document')} would take about {long(waiting / day * DAY)}. Long scans are slower than this")
    phase, quiet = progress.get("phase", "idle"), _age(progress.get("moved"))
    p.say(f"Doing now: {phase}" + (f", last progress {long(quiet)} ago" if quiet is not None else ""))
    limit = int(cfg["per_document_timeout"])
    if phase != "idle" and not paused and quiet is not None and quiet > 600:
        p.find(STUCK if quiet > limit else LOOK, f"No progress at all for {long(quiet)}", f"One document may take up to {long(limit)}")
    for r in progress.get("running", []):
        age, on_page = _age(r["since"]) or 0, _age(r.get("page_since"))
        text = f"{document({'id': r['id'], 'rel_path': r['path']})} runs for {long(age)}" + (f", page {r['page']} of {r['pages']}" if r.get("page") else "")
        if on_page is not None and on_page > PAGE_LONG:
            p.find(STUCK, "One page takes very long", f"{text}, on this page for {long(on_page)}")
        elif age > limit / 2:
            p.find(LOOK, "A document takes very long", text)
        else:
            p.say(text)
    # updated is the time it came into the queue. Each try that finds no room renews it, but leaves its message. A long scan may wait for the night, a later try has its own time
    queued = "status IN ('queued','queued_force')"
    old, no_room, nights, tries = (con.execute(f"SELECT COUNT(*) FROM files WHERE {which} AND unixepoch({since})<?", (time.time() - n * DAY,)).fetchone()[0]
                          for which, since, n in ((queued, "updated", 1), (f"{queued} AND (last_error LIKE 'waits for % of temporary space' OR last_error LIKE 'the Text Library is not there%')", "first_seen", 1), ("status='deferred'", "updated", 2),
                                                  ("status='retry'", "next_try", 1)))
    if not paused and not day:
        if no_room:
            p.find(STUCK, f"{many(no_room, 'document')} cannot start for more than a day, because there is no temporary space or no Text Library")
        elif old:
            p.find(STUCK, f"{many(old, 'document')} waiting for more than a day, and nothing was converted in the last 24 hours")
        if nights:
            p.find(LOOK, f"{many(nights, 'long scan')} waiting for more than two nights", "Look at the hours for long scans in the settings")
    if tries and not paused:
        p.find(LOOK, f"{many(tries, 'document')} should have been tried again more than a day ago")
    if night := counts.get("deferred"):
        p.say(f"{many(night, 'long scan')} left for the night, {window(cfg)}")
    ends = [r[0] for r in con.execute("SELECT unixepoch(ts) FROM events WHERE action='converted' AND unixepoch(ts)>? ORDER BY id", (time.time() - 7 * DAY,))]
    if len(ends) > 1:
        gap, at = max((b - a, a) for a, b in zip(ends, ends[1:]))
        p.say(f"Longest time without a finished document in 7 days: {long(gap)}, from {datetime.datetime.fromtimestamp(at):%Y-%m-%d %H:%M}."
              " That is normal when nothing was waiting")
    for r in con.execute("SELECT id, rel_path, duration, pages, engine FROM files WHERE duration IS NOT NULL AND unixepoch(last_success)>?"
                         " ORDER BY duration DESC LIMIT 5", (time.time() - 7 * DAY,)):
        p.say(f"Slowest in 7 days: {document(r)}, {long(r['duration'])}" + (f", {many(r['pages'], 'page')}" if r["pages"] else "") + (f", {r['engine']}" if r["engine"] else ""))


def collections(p, cfg, reg):
    paused = (reg.get_state("heartbeat") or {}).get("paused")
    late = set() if paused else {path for path, _ in overdue(cfg, reg)}
    for c in cfg["collections"]:
        name, counts = mark("collection", c["name"]), reg.counts(c["name"])
        ready, waiting, problems = (sum(counts.get(s, 0) for s in states) for states in (READY, WAITING, PROBLEMS))
        p.say(f"{name}: {ready:,} ready, {waiting:,} waiting, {problems:,} with a problem")
        failed = counts.get("failed", 0) + counts.get("corrupt", 0)
        if failed >= 100 or failed >= 3 and failed > 0.05 * (ready + waiting + problems):
            p.find(LOOK, f"Many documents of {name} could not be read: {failed:,}", "The reasons are under Failures")
        for key, text in (("retire_hold", "Deletions are on hold, because many files vanished at once"),
                          ("identity_block", "The folder does not hold what DocWeb knows from it, so it is not read")):
            if held := reg.get_state(f"{key}:{c['name']}"):
                p.find(LOOK, f"{name}: {text}", f"{many(held.get('count', 0), 'file')}, since {str(held.get('ts'))[:16]}. Look at the start page")
        if problem := reg.get_state(f"library_problem:{c['name']}"):
            p.find(LOOK, f"{name}: the place of the text copies cannot be used", private(problem))
        for source in c["sources"]:
            folder, info = mark("path", source["path"]), reg.get_state("scan:" + source["path"]) or {}
            if not (Path(cfg["shares_root"]) / source["path"]).is_dir():
                p.find(STUCK, f"The folder {folder} of {name} cannot be reached", "Is its pool or dataset unlocked?")
            elif source["path"] in late:
                p.find(LOOK, f"The folder {folder} of {name} was not read completely for too long")
            seen = _age(info.get("complete"))
            p.say(f"Folder {folder}: " + (f"last read completely {long(seen)} ago" if seen is not None else "never read completely yet")
                  + (f", last problem: {said(info['error'])}" if info.get("error") else ""))
    if not cfg["collections"]:
        p.find(LOOK, "No folder is chosen yet", "Choose one under Folders")
    if p.state == OK:
        p.short = f"{many(len(cfg['collections']), 'collection')}, all folders reachable"


def failures(p, cfg, reg, control):
    kinds, first = Counter(), {}
    for r in reg.con.execute(f"SELECT id, rel_path, ext, status, attempts, last_error FROM files WHERE status IN ({','.join('?' * len(PROBLEMS))}, 'retry')"
                             " ORDER BY id DESC", PROBLEMS):
        reason = r["last_error"] or "no message"
        for own in (r["rel_path"], Path(r["rel_path"]).name, Path(r["rel_path"]).stem):
            if len(own) > 3:            # a file named 1.pdf must not change every 1. Whole words only, or a longer name is cut
                reason = re.sub(rf"(?<!\w){re.escape(own)}(?!\w)", "(document)", reason)
        key = r["status"], r["ext"], re.sub(r"\d+", "#", reason)[:160]
        kinds[key] += 1
        first.setdefault(key, (r, reason))
    for key, n in kinds.most_common(12):
        row, reason = first[key]
        p.say(f"{n:,} x {key[0]}, {key[1]}: {said(reason)}. For example {document(row)}")
    again = sum(n for k, n in kinds.items() if k[0] == "retry")
    if again:
        p.say(f"{many(again, 'document')} will be tried again")
    errors, recent = Counter(), iso(time.time() - DAY)
    for folder, who in ((Path(cfg["state_dir"]) / "logs", "worker"), (control, "web")):
        file = folder / f"{who}-errors.jsonl"
        for line in errorlog.tail(file) if file.is_file() else ():
            with contextlib.suppress(ValueError, KeyError, TypeError):
                entry = json.loads(line)
                if _age(entry["time"]) < DAY:
                    errors[f"{entry['part']}: {entry['kind']}"] += 1
    for kind, n in errors.most_common(8):
        p.say(f"Error in the last 24 hours, {many(n, 'time')}: {said(kind)}")
    if sum(errors.values()) >= 20:
        p.find(LOOK, f"{sum(errors.values()):,} errors in the last 24 hours", "The error log under System has all of them")
    elif p.state == OK:
        p.short = f"{many(sum(kinds.values()), 'document')} with a problem, {many(sum(errors.values()), 'error')} in the last 24 hours"


def storage(p, cfg, reg):
    places, copies = {}, {library_places(cfg, reg, c["name"])[0] for c in cfg["collections"]}
    for path, what in ((cfg["state_dir"], "settings and search"), *((c, "text copies") for c in sorted(copies)), (cfg["shares_root"], "documents")):
        try:
            u = shutil.disk_usage(path)
        except OSError as e:
            p.find(LOOK, f"The place of the {what} cannot be read", said(e.strerror))
            continue
        places.setdefault((u.total, u.free), []).append(what)          # often the same pool
    for (total, free), what in places.items():
        what = ", ".join(dict.fromkeys(what))
        text = f"{free / 2**30:,.1f} of {total / 2**30:,.1f} GB free"
        if free < 2**30:
            p.find(STUCK, f"No space left for: {what}", text)
        elif free < 5 * 2**30 or free < 0.05 * total:
            p.find(LOOK, f"Little space left for: {what}", text)
        else:
            p.say(f"Space for {what}: {text}")
    result = reg.con.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        p.find(STUCK, "The register is damaged", said(result))
    size = sum(f.stat().st_size for f in (Path(cfg["state_dir"]) / "register").rglob("*.db"))
    p.say(f"Register and search: {size / 2**20:,.0f} MB, register check {'ok' if result == 'ok' else 'failed'}")
    if p.state == OK:
        p.short = "enough space, register in order"


def days(p, reg):
    p.short = "for comparison, no verdict"
    table = {}
    for r in reg.con.execute("SELECT substr(ts,1,10) day, action, COUNT(*) n FROM events WHERE unixepoch(ts)>? GROUP BY 1, 2", (time.time() - 14 * DAY,)):
        table.setdefault(r["day"], {})[r["action"]] = r["n"]
    for day, n in sorted(table.items()):
        bad = sum(v for k, v in n.items() if k in ("error", "corrupt", "read_error", "scan_error", "failed"))
        p.say(f"{day}: {n.get('new', 0):,} found, {n.get('converted', 0):,} converted, {bad:,} errors")
    if not table:
        p.say("Nothing happened in the last 14 days")


def facts(p, cfg):
    p.short = f"DocWeb {VERSION}"
    p.say(f"DocWeb {VERSION}, Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}, kernel {platform.release()}")
    p.say(f"{many(os.cpu_count() or 0, 'processor')}" + (f", load {', '.join(f'{x:.1f}' for x in os.getloadavg())}" if hasattr(os, "getloadavg") else ""))
    p.say("Memory and temporary space of the web page, in MB: " + ", ".join(f"{k} {v:,}" for k, v in errorlog.room().items()))
    p.say("Settings: " + ", ".join(f"{k} {cfg[k]}" for k in ("workers", "scan_minutes", "ocr_daytime_max_pages", "per_file_timeout",
                                                            "per_document_timeout", "max_attempts", "max_file_mb"))
          + f", hours for long scans {window(cfg)}")


# ---------------------------------------------------------------- all of it

def look(cfg, trial, why, pages, busy, since):
    """All parts. One that cannot be looked at says so, the others go on. why: verdict and reason when there is no trial."""
    reg, parts = None, []

    def part(name, fn, *args):
        p = Part(name)
        try:
            fn(p, *args)
        except Exception as e:      # noqa: BLE001 - the rest is still useful
            p.find(LOOK, "This could not be looked at", said(f"{type(e).__name__}: {e}"))
        parts.append(p)

    try:
        try:
            reg = Register(cfg["state_dir"], readonly=True)
            reg.con.execute("SELECT id, status FROM files LIMIT 1").fetchone()
        except sqlite3.Error as e:
            if reg:
                reg.con.close()
            reg = None
            broken = Part("Register")
            broken.find(STUCK, "The register cannot be opened", said(e))
            parts.append(broken)
        if reg:
            part("Reading service", service, cfg, reg, trial)
        part("Live trial", live_trial, trial, why)
        if reg:
            part("Conversion", conversion, cfg, reg)
            part("Collections and folders", collections, cfg, reg)
            part("Failures", failures, cfg, reg, errorlog.web_place(cfg["state_dir"]))
        part("Web page and search", web_page, cfg, reg, pages, busy, since)
        if reg:
            part("Storage", storage, cfg, reg)
            part("The last 14 days", days, reg)
        part("System", facts, cfg)
    finally:
        if reg:
            reg.con.close()
    return parts


def verdict(parts):
    bad, warn = (sum(p.state == s for p in parts) for s in (STUCK, LOOK))
    if bad:
        return STUCK, f"{many(bad, 'part')} stuck or broken" + (f", {warn} more to look at" if warn else "")
    return (LOOK, f"{many(warn, 'part')} to look at") if warn else (OK, "Everything works")


LIMITS = """## What this report cannot know

- TrueNAS itself, a power cut, or why the app was stopped from outside.
- Whether the text of a real document was read rightly. The trial uses made-up documents only.
"""


def report(cfg, parts, when):
    """The file to pass on, as Markdown. Every name is a code, the same one as in the error log."""
    state = Path(cfg["state_dir"])
    names, complete = errorlog.Names(False, errorlog.salt_of(state)), True
    errorlog.learn_settings(names, cfg)
    try:
        errorlog.learn_users(names, state)
        reg = Register(state, readonly=True)
        try:
            errorlog.learn_register(names, reg)
        finally:
            reg.con.close()
    except sqlite3.Error:
        complete = False

    def hide(m):
        kind, value = m[1], m[2]
        if kind == "text":
            # what stands in quotes is mostly a name. As code, so that nothing in a message is a link or a picture
            value = re.sub(r"(?<!\w)(['\"])(.+?)\1(?!\w)", lambda q: names.one(q[2]), names.text(value))
            return "`" + re.sub("[|`]", "/", value) + "`"
        if kind == "page":
            return "the page Test report shows the message, it can hold names"
        if kind == "doc":
            number, _, path = value.partition("|")
            return f"document {number} ({names.one(path.rpartition('/')[2])})"
        if kind == "path":
            return "/".join(names.one(x) for x in value.split("/"))
        return names.one(value, kind)

    def plain(text):
        return MARK.sub(hide, text)

    text = verdict(parts)[1]
    out = [f"# DocWeb test report, {when[:16].replace('T', ' ')}", "", f"**{text}.** DocWeb {VERSION}.", "",
           "Without names: every file, folder and collection has a code. A document number opens it in DocWeb: /doc?id=NUMBER.",
           "Look through this file before you pass it on. " + ("A name that DocWeb does not know can stand in a message." if complete else
           "The register could not be read, so names in messages were found by their endings and places only."), "",
           "| Part | Result | In short |", "|---|---|---|"]
    out += [f"| {p.name} | {WORDS[p.state]} | {plain(p.short)} |" for p in parts]
    for p in parts:
        out += ["", f"## {p.name}: {WORDS[p.state]}", "", *(f"- {plain(line)}" for line in p.lines)]
    return "\n".join(out) + "\n\n" + LIMITS
