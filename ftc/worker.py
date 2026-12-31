"""Scanning, processing queue, scheduling, commands and reports.

The worker container runs with no network. It reads the shares, writes Full Text copies beside
originals (only files ending in ' - Full Text.md') and into the Text Library, and keeps the register.
"""
import concurrent.futures as cf
import contextlib
import datetime
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import errorlog, extract as ex, output
from .common import open_regular, regular_bytes
from .common import (OUT_SUFFIX, SKIP_DIRS, SKIP_FILE_PREFIXES, SUPPORTED, UNSUPPORTED, VERSION,
                     config_errors, contained, exists_exact, expected_share_rel, in_window, is_text, iso,
                     LIBRARY_MARK, host_root, library_places, library_ready, library_root, load_config, log, setup_dir,
                     inside_own, is_own, now, on_mount, own_ids, rel_for_share_rel, save_config, sha256_bytes, sha256_file, smb_path,
                     source_for_rel, validate_collections)
from .output import support_owned, write_support
from .output import (UnsafePath, atomic_write, is_ftc_file, location_issues, output_name,
                     pages_from_markdown, read_front_matter, render, retire, retire_file, rewrite_location,
                     safe_move, write_catalog, write_readme)
from .register import Register, SearchIndex, control_db

QUEUE_STATES = ("queued", "queued_force")
DONE_STATES = ("success", "success_with_warnings", "skipped_existing")
ZIP_TYPES = {".docx", ".xlsx", ".xlsm", ".pptx", ".odt"}
TMP_HEADROOM = 256 * 1048576     # OCR page images and a repaired PDF beside the snapshot


class TmpFull(OSError):
    """Not enough temporary space now. The file waits for the running ones (the next batch), it has not failed."""


class ScanStopped(Exception):
    """A request waits, for example other collections. The reading ends here and is taken up again right after it. What is
    in the register already is not read again."""


class Worker:
    READ_SLICE = 20                   # while a collection is read: look for requests and waiting documents after so many seconds
    changed = 0                       # documents handled since the lists were written
    _beside_due = 0
    _stops, _stop_from = 0, 0         # readings in a row that a request ended, and from when the next may be ended
    looping, reading, _turn = False, False, None     # reading: loop() reads collections, documents are converted beside it
    _beside, _ending = None, False    # the batch that runs beside the reading, and whether it takes no more documents
    _log_due = 0
    phase, phase_coll, phase_since, moved = "idle", None, None, None      # what the pages show, see tell()
    _tmp_lock = threading.Lock()      # one worker process, so one lock for all its threads
    _tmp_reserved = {}
    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        output.LIBRARY = Path(self.cfg["library_root"]) if setup_dir() else None
        self.state_dir = Path(self.cfg["state_dir"])
        self.reg = Register(self.state_dir)
        self.ctl = control_db(self.state_dir)
        self.tools = ex.tool_versions()
        self.indexes = {}
        self.current = None
        self.running, self.read = {}, {}      # documents being converted, collections being read
        self.trial = None                     # the live trial of the test report: number of the request, result
        self.held = None          # collections whose library copies are out of reach, worked out before every scan

    # ------------------------------------------------------------ helpers

    def collections(self):
        """Configured collections with their effective source folders. A folder inside (or equal to)
        a folder that another entry already covers is processed only once, by the first."""
        cols = self.cfg["collections"]
        allsrc = [(i, s_) for i, c in enumerate(cols) for s_ in c["sources"]]
        out = []
        for i, c in enumerate(cols):
            keep = []
            for s_ in c["sources"]:
                sp = s_["path"].casefold() + "/"
                cover = next(((j, o) for j, o in allsrc if o is not s_ and (
                    (sp.startswith(o["path"].casefold() + "/") and sp != o["path"].casefold() + "/")
                    or (sp == o["path"].casefold() + "/" and j < i))), None)
                if cover:
                    log.info("Folder %s of %s is already covered by %s", s_["path"], c["name"], cover[1]["path"])
                    continue
                keep.append(s_)
            if keep:
                out.append(dict(c, sources=keep))
        return out

    def coll(self, name):
        return next((c for c in self.collections() if c["name"] == name), None)

    def index(self, coll):
        if coll["slug"] not in self.indexes:
            self.indexes[coll["slug"]] = SearchIndex(self.state_dir, coll["slug"])
        return self.indexes[coll["slug"]]

    def src_of(self, coll, rel):
        """(source folder path, source file path) for a register path, or (None, None)."""
        s_, rest = source_for_rel(coll, rel)
        if s_ is None:
            return None, None
        base = Path(self.cfg["shares_root"]) / s_["path"]
        return base, base / rest

    @property
    def shares(self):
        return Path(self.cfg["shares_root"])

    def lib_of(self, coll):
        """Folder the library copies of a collection are in now. The setting library_at is a wish until they were moved."""
        return library_places(self.cfg, self.reg, coll["name"])[0]

    def library_away(self, coll):
        """A pool can be locked at any time, also between two scans or during a long conversion.
        A collection without library copies needs the library too: replaced and edited copies go to its _Retired."""
        return bool(self.place_problem(self.reg.get_state(f"library_at:{coll['name']}") or "", coll["name"]))

    # ------------------------------------------------------------ place of the library copies

    def place_problem(self, at, name=None):
        """Why library copies of a collection cannot be written to this folder of the shares, or None. "" is the Text Library."""
        if not at:
            return None if library_ready(self.cfg) else (
                f"the Text Library was not found: {self.cfg['library_root'].replace(str(host_root()), '/mnt', 1)}. Is its pool unlocked? If its hidden file"
                f" {LIBRARY_MARK} was deleted, make an empty file with this name")
        inner, base, name = name or "", self.shares / at, smb_path(self.cfg, at)
        if not base.is_dir():
            return f"the folder for the text copies was not found: {name}. Bring it back. If its copies are gone for good, make an empty folder with this name"
        if not contained(base, self.shares):
            return f"the folder for the text copies leads outside the shares (symbolic link?): {name}"
        if self.cfg.get("require_mounts", True) and not on_mount(base, self.shares):
            return f"the folder for the text copies is not on a mounted share or folder: {name}"
        if inside_own(base / inner, self.shares, own_ids(self.cfg)):
            return f"the folder for the text copies belongs to DocWeb itself: {name}"
        if not os.access(base, os.W_OK):
            return f"DocWeb may only read the folder for the text copies: {name}. Its worker line must not end in :ro"
        return None

    def settle_libraries(self):
        """Move library copies to the places set for them. A collection is left alone while its copies are out of reach."""
        held, names = set(), {c["name"] for c in self.collections()}
        for r in self.reg.con.execute("SELECT key FROM state WHERE key LIKE 'library_problem:%' AND value!='null'").fetchall():
            if r["key"].split(":", 1)[1] not in names:
                self.reg.set_state(r["key"], None)        # the collection was removed
        for c in self.collections():
            name = c["name"]
            have, moving = self.reg.get_state(f"library_at:{name}") or "", self.reg.get_state(f"library_moving:{name}") or []
            try:
                if c["library_at"] != have or moving:
                    self.step("Moving the text copies", name)
                    problem = self.move_library(c, [have] + moving, c["library_at"])
                else:
                    problem = self.place_problem(have, name)
            except Exception as e:      # noqa: BLE001 - one collection must not stop the others
                log.exception("text copies of %s", name)
                problem = f"moving the text copies stopped: {e}. It is tried again at the next scan"
            if problem:
                # copies that were not touched yet stay in use where they are
                now_at = self.reg.get_state(f"library_at:{name}") or ""
                stuck = self.reg.get_state(f"library_moving:{name}") or self.place_problem(now_at, name)
                if stuck:
                    held.add(name)
                    problem += ". Nothing in this collection is converted until then"
                else:
                    problem += ". Until then the text copies stay where they are"
            if problem != self.reg.get_state(f"library_problem:{name}"):
                self.reg.set_state(f"library_problem:{name}", problem)
                if problem:
                    self.reg.event("library_problem", f"{name}: {problem}", "ERROR", name)
        self.held = held

    def move_library(self, coll, places, want):
        """Move every library copy the register lists from the places it may be in to the one wanted. Returns the
        reason if that is not possible. Looks at everything first, so a refusal leaves all files where they are.
        Copies in _Retired and files the register does not know stay."""
        name = coll["name"]
        for at in dict.fromkeys([want, *places]):
            problem = self.place_problem(at, name)
            if problem:
                return problem
        new = library_root(self.cfg, want)
        olds = [library_root(self.cfg, at) for at in dict.fromkeys(places) if at != want]
        todo, lost, clash, save = [], [], [], []
        heading = f"# Catalog: {name}"
        rows = [(r["library_path"], r) for r in self.reg.files(collection=name)
                if r["library_path"] and r["status"] != "orphan" and not r["library_path"].startswith("_Retired/")]
        for rel, r in rows + [(f"{name}/_CATALOG.md", None)]:
            dst = new / rel
            old = next((o for o in olds if (o / rel).is_file() and not (dst.exists() and (o / rel).samefile(dst))), None)
            if r is None:
                expected = sha256_file(dst) if os.path.lexists(dst) else None
                if expected and not support_owned(dst, heading):
                    save.append((new, dst))
                if old and not support_owned(old / rel, heading):
                    save.append((old, old / rel))
                    continue
                if old:
                    todo.append((old, rel, expected))
                continue
            if old is None:
                if not dst.exists():
                    lost.append(r)
                continue
            if dst.exists() or dst.is_symlink():
                expected = sha256_file(dst) if dst.is_file() and not dst.is_symlink() else None
                mine = expected == sha256_file(old / rel)
                if not mine:
                    clash.append(rel)
            else:
                expected = None
            todo.append((old, rel, expected))
        if clash:
            return (f"the text copies were not moved to {smb_path(self.cfg, want) if want else 'the Text Library'}, because another"
                    f" file is already there ({len(clash)}, for example {clash[0]}). Nothing was overwritten")
        self.reg.set_state(f"library_moving:{name}", sorted({*places, want}))     # a move that is cut off goes on later
        for base, path in save:
            retire_file(base, path, base, name, "", "saved")
        for old, rel, expected in todo:
            safe_move(old / rel, new / rel, old, new, replace=True, expected=expected,
                      save=lambda p: retire_file(new, p, new, name, Path(rel).relative_to(name).parent,
                                                 "edited copy", Path(rel).name))
            self.pulse()
        self.reg.set_state(f"library_at:{name}", want)
        self.reg.set_state(f"library_past:{name}", sorted({*places, *(self.reg.get_state(f"library_past:{name}") or [])} - {want}))
        self.reg.set_state(f"library_moving:{name}", None)
        for r in lost:
            if r["status"] in DONE_STATES:           # its copy is in none of the places, so it is made again
                self.reg.update_id(r["id"], status="queued", attempts=0)
        if rows:
            self.reg.event("library_moved", f"{name}: {sum(rel != f'{name}/_CATALOG.md' for _, rel, _ in todo)} text copies are now in "
                           f"{smb_path(self.cfg, want) if want else 'the Text Library'}", collection=name)
            if coll["library"]:
                write_catalog(self.cfg, self.reg, coll)
        return None

    def source_problem(self, coll, s_):
        """Why one source folder must not be scanned now, or None. Protects against a missing,
        unmounted or redirected folder being read as 'every file was deleted'."""
        base = self.shares / s_["path"]
        if not base.is_dir():
            return f"folder not found: {base}"
        if not contained(base, self.shares):
            return f"folder resolves outside the shares (symbolic link?): {base}"
        if self.cfg.get("require_mounts", True) and not on_mount(base, self.shares):
            return f"folder is not on a mounted share or folder: {base}"
        if inside_own(base, self.shares, own_ids(self.cfg)):
            return f"folder belongs to DocWeb itself: {base}"
        try:
            with os.scandir(base) as it:
                empty = next(it, None) is None
        except OSError as e:
            return f"folder cannot be read: {e}"
        if empty:
            like = s_["path"].replace("%", "\\%").replace("_", "\\_") + "/%"
            if self.reg.con.execute("SELECT 1 FROM files WHERE collection=? AND status NOT IN ('orphan','detached')"
                                    " AND share_rel LIKE ? ESCAPE '\\' LIMIT 1", (coll["name"], like)).fetchone():
                return f"folder is empty but the register lists documents in it: {base}"
        return None

    def identity_mismatches(self, coll):
        """Active register entries whose stored source path does not match the path their register
        identity gives under the current settings (FTC-F26, F27, F29). While any exist, the collection
        is not scanned, so nothing can be retired by mistake. 'migrate-register' resolves them."""
        bad = []
        for r in self.reg.con.execute("SELECT id, rel_path, share_rel FROM files WHERE collection=?"
                                      " AND status NOT IN ('orphan','detached')", (coll["name"],)):
            if expected_share_rel(coll, r["rel_path"]) != r["share_rel"]:
                bad.append(r)
        return bad

    def paused(self):
        return self.reg.get_state("paused", False) or (self.state_dir / "PAUSE").exists()

    def excluded(self, coll, rel):
        name = rel.rsplit("/", 1)[-1]
        return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in coll.get("exclude") or [])

    def walk(self, coll, sources=None, errors=None, unnamed=None, mounts=None):
        """Yield (full path, register path, extension, source) for every candidate file.
        Folders that cannot be read are reported through errors[label], so the scan of that source
        is known to be incomplete (FTC-F30). Names that are not valid text go to unnamed (FTC-F38).
        Mounted folders (datasets) on the way to a source or inside it are added to mounts[label]."""
        own = own_ids(self.cfg)
        for s_ in (sources if sources is not None else coll["sources"]):
            base = self.shares / s_["path"]

            def onerror(e, label=s_["label"]):
                if errors is not None:
                    errors.setdefault(label, []).append(str(e))

            if mounts is not None:
                mounts[s_["label"]] = [p.relative_to(self.shares).as_posix() for p in (base, *base.parents)
                                       if self.shares in p.parents and os.path.ismount(p)]
            for dirpath, dirnames, filenames in os.walk(base, onerror=onerror):   # does not follow symlinks
                if errors is not None:
                    self.pulse()
                bad = [n for n in dirnames + filenames if not is_text(n)]        # cannot be written to the register
                if bad and unnamed is not None:
                    unnamed += [os.path.join(dirpath, n).encode("utf-8", "replace").decode() for n in bad]
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") and d not in bad
                               and not os.path.islink(os.path.join(dirpath, d)) and not is_own(os.path.join(dirpath, d), own)]
                if mounts is not None:
                    mounts[s_["label"]] += [(Path(dirpath) / d).relative_to(self.shares).as_posix() for d in dirnames
                                            if os.path.ismount(os.path.join(dirpath, d))]
                for fn in filenames:
                    if errors is not None:
                        self.pulse()
                    if fn in bad:
                        continue
                    if fn.endswith(OUT_SUFFIX) or fn.startswith(SKIP_FILE_PREFIXES) or fn.startswith("."):
                        continue
                    if os.path.islink(os.path.join(dirpath, fn)) or not os.path.isfile(os.path.join(dirpath, fn)):
                        continue
                    ext = os.path.splitext(fn)[1].lower()
                    if ext not in SUPPORTED and ext not in UNSUPPORTED:
                        continue
                    full = Path(dirpath) / fn
                    inner = full.relative_to(base).as_posix()
                    rel = f"{s_['label']}/{inner}" if coll["labelled"] else inner
                    if self.excluded(coll, rel):
                        continue
                    yield full, rel, ext, s_

    # ------------------------------------------------------------ scan

    def step(self, phase, coll=None):
        """Name what the worker does now. Every step that can take long needs one."""
        if (phase, coll) != (self.phase, self.phase_coll):
            self.phase, self.phase_coll, self.phase_since = phase, coll, iso()
        if phase != "idle":
            self.moved = iso()
        self.tell(phase == "idle")

    def tell(self, at_once=False):
        """Write the state 'progress' for the web page, at most every 3 seconds. 'moved' is the last real progress,
        so a page can tell 'alive' (heartbeat) from 'getting on'. Only the main thread calls this."""
        if not at_once and time.monotonic() < getattr(self, "_tell_due", 0):
            return
        self._tell_due = time.monotonic() + 3
        state = {
            "ts": iso(), "moved": self.moved, "phase": self.phase, "since": self.phase_since,
            "collection": self.phase_coll,
            "reading": {n: {"files": r["files"], "since": r["since"]} for n, r in self.read.items()
                        if time.monotonic() - r["start"] >= 5},      # the short look every 15 minutes is no news
            "running": [{k: v for k, v in r.items() if v is not None} for r in list(self.running.values())]}
        try:
            if self.phase == "idle" and self.paused():
                state["phase"] = "paused"
            self.reg.set_state("progress", state)
        except sqlite3.Error:          # only a display: the work goes on
            log.exception("progress not written")
            self.reg.con.rollback()

    def log_counts(self):
        """Every 10 minutes of work one line per collection in the log, counts only, never a document name."""
        if time.monotonic() < self._log_due:
            return
        self._log_due = time.monotonic() + 600
        for c in self.collections():
            n = self.reg.counts(c["name"])
            log.info("%s: %d ready, %d waiting, %d for the night, %d failed", c["name"], sum(n.get(s, 0) for s in DONE_STATES),
                     sum(n.get(s, 0) for s in (*QUEUE_STATES, "retry")), n.get("deferred", 0), n.get("failed", 0) + n.get("corrupt", 0))

    def pulse(self):
        """Called after each small piece of real work."""
        self.moved = iso()
        self.beat()

    def beat(self):
        self.tell()
        if self.looping:
            self.look_after_trial()
        if time.monotonic() >= getattr(self, "_pulse_due", 0):
            self.heartbeat()
            self._pulse_due = time.monotonic() + 45
            if self.looping:
                self.log_counts()

    def record_scan(self, source, error):
        key = "scan:" + source["path"]
        info = self.reg.get_state(key) or {"since": iso()}
        if not error:
            info["complete"] = iso()
        info["error"] = error
        self.reg.set_state(key, info)

    def scan(self, coll):
        errors = {source["label"]: "Scan interrupted" for source in coll["sources"]}
        for source in coll["sources"]:
            self.record_scan(source, errors[source["label"]])
        self.read[coll["name"]] = {"files": 0, "since": iso(), "start": time.monotonic()}
        self.step("reading", coll["name"])
        try:
            self._scan(coll, errors)
        except ScanStopped:
            raise
        except Exception as exc:
            for source in coll["sources"]:
                self.record_scan(source, str(exc) or "Scan failed")
            raise
        finally:
            try:
                self.end_beside()
            finally:
                self.read.pop(coll["name"], None)
        for source in coll["sources"]:
            self.record_scan(source, errors[source["label"]])

    def between_files(self, coll, may_stop):
        """During a long reading: keep the conversion of waiting documents going, follow pause, resume and new settings.
        Everything here and in the batch runs in the main thread, only the extraction has threads of its own."""
        self.read[coll["name"]]["files"] += 1
        if not self.reading:
            return
        if time.monotonic() >= self._slice_due:
            self._slice_due = time.monotonic() + self.READ_SLICE
            self.handle_commands(only=("pause", "resume", "retry_failed"))
            if may_stop and (self.command_waits("set_collections")
                             or time.monotonic() >= self._stop_from and self.command_waits()):
                raise ScanStopped()
            if self._beside is None and (rows := self.due_rows()):
                self._beside = self.batch(rows, between=True)
        start = time.monotonic()
        if self._beside is not None and start >= self._beside_due:
            if next(self._beside, None) is None:
                self._beside = None
                self._slice_due = start + min(self.READ_SLICE, 1)      # the next batch soon, not after each file
            end = time.monotonic()
            self._beside_due = end + (end - start)      # many quick documents get half of the time, the reading the other half

    def end_beside(self):
        """No further document. Wait for the ones that run: what follows may move or retire the same documents."""
        if self._beside is not None:
            batch, self._beside, self._ending = self._beside, None, True
            try:
                while next(batch, None):
                    time.sleep(0.2)
            finally:
                self._ending = False

    def command_waits(self, name=None):
        """A waiting test report ends nothing, it runs beside the work."""
        return self.ctl.execute("SELECT 1 FROM commands WHERE status='pending' AND command=COALESCE(?, command)"
                                " AND command!='self_test' LIMIT 1", (name,)).fetchone()

    def _scan(self, coll, errors):
        name = coll["name"]
        bad = self.identity_mismatches(coll)
        if bad:
            errors.update(dict.fromkeys(errors, "Folder identity mismatch"))
            self.reg.set_state(f"identity_block:{name}", {"count": len(bad), "ts": iso()})
            self.reg.event("scan_error", f"{len(bad)} register entries do not match the configured folders"
                           " (for example after folders were added to or removed from this collection)."
                           f" Nothing was scanned. Run 'python3 -m ftc migrate-register' (dry run first).",
                           "ERROR", name)
            return
        self.reg.set_state(f"identity_block:{name}", None)
        # A release counts for this scan only, used or not, so it can never reach a later loss (FTC-F33).
        allowed = self.reg.get_state(f"retire_allow:{name}", False)
        if allowed:
            self.reg.set_state(f"retire_allow:{name}", False)
        problems = {}
        for s_ in coll["sources"]:
            p = self.source_problem(coll, s_)
            if p:
                problems[s_["label"]] = p
                self.reg.event("scan_error", p + ". Nothing was changed for this folder.", "ERROR", name)
                log.error("%s: %s", name, p)
        errors.update(problems)
        ok_sources = [s_ for s_ in coll["sources"] if s_["label"] not in problems]
        rows = [r for r in self.reg.files(collection=name) if r["status"] not in ("orphan", "detached")]
        for r in [r for r in rows if self.excluded(coll, r["rel_path"])]:
            # excluded after it was read: out of search now, copies stay where they are (nothing is deleted).
            # Done from the register, so it also works while the folder cannot be read
            self.index(coll).remove_file(r["id"])
            self.reg.update_id(r["id"], status="detached")
            self.reg.event("excluded", f"{r['rel_path']} matches an exclude pattern, removed from search", collection=name, file_id=r["id"])
        if not ok_sources:
            return
        settle = self.cfg["settle_seconds"]
        max_bytes = self.cfg["max_file_mb"] * 1024 * 1024
        seen, new_files, walk_errors, unnamed, mounts = set(), [], {}, [], {}
        known_sha = {r["sha256"] for r in rows}
        # Documents up to this id were there at the last finished scan. Kept in the register, because a reading can be
        # interrupted after it registered many new ones, and those must not hide that many old ones are gone.
        base = {}
        for s_ in ok_sources:
            base[s_["label"]] = self.reg.get_state(f"scanned_id:{name}:{s_['path']}")
            if base[s_["label"]] is None:
                base[s_["label"]] = max((r["id"] for r in rows), default=0)
                self.reg.set_state(f"scanned_id:{name}:{s_['path']}", base[s_["label"]])
        saved_mounts = {}

        def remember_mounts():
            """Before anything in a dataset is written to the register. The end of the scan writes the exact list."""
            for s_ in ok_sources:
                now_ = mounts.get(s_["label"], [])
                if len(now_) > saved_mounts.get(s_["label"], 0):
                    saved_mounts[s_["label"]] = len(now_)
                    before = self.reg.get_state("mounts:" + s_["path"]) or []
                    if set(now_) - set(before):
                        self.reg.set_state("mounts:" + s_["path"], sorted({*before, *now_}))

        def register_new(rel, share_rel, ext, st, sha):
            r = self.reg.upsert(name, rel, share_rel=share_rel, ext=ext, size=st.st_size,
                                mtime=st.st_mtime, sha256=sha, status="queued", attempts=0)
            self.reg.event("new", rel, collection=name, file_id=r["id"])

        for full, rel, ext, s_ in self.walk(coll, ok_sources, walk_errors, unnamed, mounts):
            seen.add(rel)
            remember_mounts()
            self.between_files(coll, not allowed)
            try:
                st = full.stat()
            except OSError as exc:
                walk_errors.setdefault(s_["label"], []).append(str(exc))
                continue
            row = self.reg.get(name, rel)
            reusable = row is not None and row["status"] not in ("orphan", "detached", "too_large")
            if reusable and row["size"] == st.st_size and row["mtime"] == st.st_mtime and st.st_size <= max_bytes:
                continue
            if abs(time.time() - st.st_mtime) < settle:
                continue          # still being copied, pick it up next scan (a date in the future is a wrong clock, FTC-F39)
            share_rel = f"{s_['path']}/{full.relative_to(self.shares / s_['path']).as_posix()}"
            if st.st_size > max_bytes:
                self.reg.upsert(name, rel, share_rel=share_rel, ext=ext, size=st.st_size,
                                mtime=st.st_mtime, sha256=None, status="too_large")
                continue
            try:
                sha = sha256_file(full, expected=st, progress=self.pulse)
            except OSError as e:
                walk_errors.setdefault(s_["label"], []).append(str(e))
                self.reg.event("read_error", str(e), "ERROR", name)
                continue
            if row is None and sha not in known_sha:      # certainly not a moved document: it can be converted already
                register_new(rel, share_rel, ext, st, sha)
                known_sha.add(sha)
            elif row is None:
                new_files.append((rel, share_rel, ext, st, sha))
            elif reusable and row["sha256"] == sha:
                self.reg.update_id(row["id"], size=st.st_size, mtime=st.st_mtime)
            else:
                self.reg.update_id(row["id"], share_rel=share_rel, size=st.st_size, mtime=st.st_mtime, sha256=sha,
                                   status="queued", attempts=0, last_error=None)
                self.reg.event("changed", rel, collection=name, file_id=row["id"])

        if unnamed != self.reg.get_state(f"unnamed:{name}", []):
            self.reg.set_state(f"unnamed:{name}", unnamed)
            if unnamed:
                self.reg.event("name_unreadable", f"{len(unnamed)} files or folders have a name that is not valid text,"
                               f" for example {unnamed[0]}. They are skipped until they are renamed.", "WARN", name)

        self.end_beside()
        # Reconcile only folders that were scanned completely. A row is missing only if its file is
        # absent both under its register path and under the source path recorded for it (FTC-F29).
        complete = {s_["label"] for s_ in ok_sources if s_["label"] not in walk_errors}
        for label in complete:
            errors[label] = None
        for label, errs in walk_errors.items():
            errors[label] = errs[-1]
            self.reg.event("scan_incomplete", f"{label}: {len(errs)} folders could not be read, for example"
                           f" {errs[0]}. Deletions in this folder are not processed.", "ERROR", name)
        rows = [r for r in self.reg.files(collection=name) if r["status"] not in ("orphan", "detached")]
        missing, considered = [], 0

        def confirmed_missing(row):
            source, _ = source_for_rel(coll, row["rel_path"])
            if source["label"] not in complete:
                return False
            _, src = self.src_of(coll, row["rel_path"])
            try:
                return not exists_exact(src) and not exists_exact(self.shares / row["share_rel"])
            except OSError as exc:
                complete.discard(source["label"])
                errors[source["label"]] = str(exc)
                self.reg.event("scan_incomplete", f"{source['label']}: {exc}. Retirement skipped.", "ERROR", name)
                return False

        again = {n[4] for n in new_files}      # the same content at a new place: look again, it may have moved during the walk
        for r in rows:
            s_, _ = source_for_rel(coll, r["rel_path"])
            if s_ is None or s_["label"] not in complete:
                continue
            considered += r["id"] <= base[s_["label"]]
            if (r["rel_path"] not in seen or r["sha256"] in again) and confirmed_missing(r):
                missing.append(r)
        missing = [r for r in missing if source_for_rel(coll, r["rel_path"])[0]["label"] in complete]
        # A dataset that is locked or not mounted looks like a folder without its files. Files that vanished together with
        # a dataset seen before are held, however few they are. Checked now, not from the walk, and before moves are matched.
        # ponytail: the number shown is from the folders checked last. Keep one per folder if two are out of reach in turn.
        done = [s_ for s_ in ok_sources if s_["label"] in complete]
        known = {m for s_ in done for m in (self.reg.get_state("mounts:" + s_["path"]) or []) + mounts.get(s_["label"], [])}
        lost = [m + "/" for m in sorted(known) if not os.path.ismount(self.shares / m)]
        held = [] if allowed else [r for r in missing if r["share_rel"].startswith(tuple(lost))]
        if held:
            missing = [r for r in missing if r not in held]
            self.reg.set_state(f"retire_hold:{name}", {"count": len(held), "ts": iso()})
            self.reg.event("retire_held", f"{len(held)} sources disappeared together with a dataset that is not mounted"
                           f" ({', '.join(m for m in lost if any(r['share_rel'].startswith(m) for r in held))}). Their copies stay."
                           " Unlock or mount it and restart the app. If it is gone for good, allow it on the start page or with"
                           f" 'python3 -m ftc allow-retire \"{name}\"'.", "ERROR", name)
        for s_ in done:      # a lost one stays known as long as files of it are out of reach, also if the walk still saw them
            old = [m for m in self.reg.get_state("mounts:" + s_["path"]) or [] if m + "/" in lost
                   and any(r["share_rel"].startswith(m + "/") and (r in held or not (self.shares / r["share_rel"]).exists())
                           for r in rows)]
            self.reg.set_state("mounts:" + s_["path"], sorted({*old, *mounts.get(s_["label"], [])}))
        missing_by_sha = {}
        for r in missing:
            missing_by_sha.setdefault(r["sha256"], []).append(r)

        for rel, share_rel, ext, st, sha in new_files:
            self.pulse()
            if not (self.shares / share_rel).exists():
                continue          # moved on or deleted since the walk was there
            old = (missing_by_sha.get(sha) or [None]).pop(0) if missing_by_sha.get(sha) else None
            if old is not None and confirmed_missing(old):
                self.follow_move(coll, old, rel, share_rel, st)
                missing.remove(old)
                continue
            register_new(rel, share_rel, ext, st, sha)

        missing = [r for r in missing if r["rel_path"] not in seen]      # it was there a moment ago: the next reading decides
        if missing:
            big = (len(missing) > int(self.cfg.get("retire_guard_min", 10))
                   and len(missing) > float(self.cfg.get("retire_guard_ratio", 0.2)) * max(considered, 1)
                   or len(missing) > int(self.cfg.get("retire_guard_max", 25)))
            if big and not allowed:
                self.reg.set_state(f"retire_hold:{name}", {"count": len(missing) + len(held), "ts": iso()})
                self.reg.event("retire_held", f"{len(missing)} of {considered} sources disappeared at once. Nothing"
                               " was retired. Check the folder, then allow it on the start page or with"
                               f" 'python3 -m ftc allow-retire \"{name}\"'.", "ERROR", name)
                return
            if not held and len(complete) == len(coll["sources"]):
                self.reg.set_state(f"retire_hold:{name}", None)
            for r in missing:
                try:
                    if confirmed_missing(r):
                        self.orphan(coll, r)
                except Exception as e:      # noqa: BLE001
                    self.reg.event("retire_error", f"{r['rel_path']}: {e}", "ERROR", name, r["id"])
        elif not held and len(complete) == len(coll["sources"]):
            self.reg.set_state(f"retire_hold:{name}", None)      # every folder checked, nothing missing (FTC-F36)
        newest = self.reg.con.execute("SELECT MAX(id) FROM files").fetchone()[0] or 0
        away = {source_for_rel(coll, r["rel_path"])[0]["label"] for r in held}
        for s_ in done:
            if s_["label"] not in away:
                self.reg.set_state(f"scanned_id:{name}:{s_['path']}", newest)

    def follow_move(self, coll, row, new_rel, new_share_rel, st):
        """A known document appeared under a new path or name. Move both copies and update their
        location header (FTC-F22). The extracted text, source hash and processing time are kept."""
        shares, lib = self.shares, self.lib_of(coll)
        base, new_src = self.src_of(coll, new_rel)
        old_base, _ = self.src_of(coll, row["rel_path"])
        old_base = old_base or base
        detail = f"{row['rel_path']} -> {new_rel}"
        moved = dict(row)
        moved.update(rel_path=new_rel, share_rel=new_share_rel)
        out_name = self.choose_name(coll, moved, new_src, keep_existing=False)
        old_b = shares / row["beside_path"] if row["beside_path"] else None
        old_l = lib / row["library_path"] if row["library_path"] else None
        new_beside, new_lib, new_out = None, None, row["out_sha256"]

        if row["output_origin"] == "ftc":
            for p in (old_l, old_b):
                if p and is_ftc_file(p):
                    self.keep_version(coll, row, p, row["out_sha256"])      # a person edited it. The unchanged copy goes on
            source = next((p for p in (old_l, old_b) if p and exists_exact(p) and is_ftc_file(p)), None)
            if source is None:
                self.reg.con.execute("UPDATE files SET rel_path=?, share_rel=?, size=?, mtime=?, status='queued',"
                                     " attempts=0, beside_path=NULL, library_path=NULL, updated=? WHERE id=?",
                                     (new_rel, new_share_rel, st.st_size, st.st_mtime, iso(), row["id"]))
                self.reg.con.commit()
                self.reg.event("moved", detail + " (copies not found, converting again)", "WARNING",
                               coll["name"], row["id"])
                return
            data = rewrite_location(regular_bytes(source), self.cfg, coll, new_share_rel, new_src,
                                    st.st_size, st.st_mtime)
            new_out = sha256_bytes(data)
            if coll.get("beside", True):
                nb = new_src.parent / out_name
                if nb.exists() and not is_ftc_file(nb):
                    raise UnsafePath(f"a file that DocWeb did not make is at {nb.name}; not overwritten")
                if old_b and exists_exact(old_b) and is_ftc_file(old_b) and old_b != nb:
                    self.make_room(coll, row, nb, old_b)
                    safe_move(old_b, nb, old_base, base)      # also handles a change of letter case only
                else:
                    self.keep_version(coll, row, nb, row["out_sha256"] if old_b == nb else None)
                self.write_copy(coll, row, nb, data, base, row["out_sha256"])
                new_beside = nb.relative_to(shares).as_posix()
            if coll.get("library", True):
                nl = lib / coll["name"] / Path(new_rel).parent / out_name
                if old_l and exists_exact(old_l) and is_ftc_file(old_l) and old_l != nl:
                    self.make_room(coll, row, nl, old_l)
                    safe_move(old_l, nl, lib, lib)
                else:
                    self.keep_version(coll, row, nl, row["out_sha256"] if old_l == nl else None)
                self.write_copy(coll, row, nl, data, lib, row["out_sha256"])
                new_lib = nl.relative_to(lib).as_posix()
        else:
            new_beside = row["beside_path"]          # hand-made copy: never moved or edited by ftc
            hand = self.find_moved_manual(coll, row, old_b, new_src)
            if hand is not None:
                new_beside, new_out = hand.relative_to(shares).as_posix(), sha256_file(hand)
            if row["library_path"] and old_l and old_l.exists():
                nl = lib / coll["name"] / Path(new_rel).parent / out_name
                if old_l != nl:
                    self.make_room(coll, row, nl, old_l)
                    safe_move(old_l, nl, lib, lib)
                if hand is not None and new_out != row["out_sha256"]:
                    self.keep_version(coll, row, nl, row["out_sha256"])
                    self.write_copy(coll, row, nl, regular_bytes(hand), lib, row["out_sha256"])
                new_lib = nl.relative_to(lib).as_posix()
        self.reg.con.execute("UPDATE files SET rel_path=?, share_rel=?, beside_path=?, library_path=?,"
                             " out_sha256=?, size=?, mtime=?, updated=? WHERE id=?",
                             (new_rel, new_share_rel, new_beside, new_lib, new_out, st.st_size, st.st_mtime,
                              iso(), row["id"]))
        self.reg.con.commit()
        copy = lib / new_lib if new_lib else (shares / new_beside if new_beside else None)
        if copy and copy.exists():
            self.index(coll).replace_file(row["id"], new_rel, self.copy_pages(regular_bytes(copy).decode("utf-8", "replace"), row["output_origin"]))
        self.reg.event("moved", detail, collection=coll["name"], file_id=row["id"])

    def find_moved_manual(self, coll, row, old_b, new_src):
        """The hand-made copy that a person moved together with its document, or None (FTC-F35).
        A copy named after the document is accepted, as in a normal scan. A copy that kept its old
        name is accepted only if its content is the one recorded."""
        if old_b is None or exists_exact(old_b):
            return None                               # left where it was: it stays the recorded copy
        named = [output_name(new_src, self.same_stem(new_src)), output_name(new_src, False)]
        for name in named + [old_b.name]:
            p = new_src.parent / name
            if (exists_exact(p) and not p.is_symlink() and not is_ftc_file(p)
                    and not self.owner_of(coll, row["id"], p.relative_to(self.shares).as_posix())
                    and (name in named or sha256_file(p) == row["out_sha256"])):
                return p
        return None

    def orphan(self, coll, row):
        """The source was deleted. The library copy goes to _Retired/<date>/. A generated beside copy
        goes there too, named '(beside copy) ...' (FTC-F23), unless orphan_beside is 'keep'.
        Hand-made or edited beside copies are never moved. Nothing is deleted."""
        retired = None
        if row["library_path"]:
            retired = retire(self.lib_of(coll), row["library_path"])
        beside_path, note = row["beside_path"], ""
        if row["beside_path"]:
            b = self.shares / row["beside_path"]
            if (row["output_origin"] == "ftc" and self.cfg.get("orphan_beside", "retire") == "retire"
                    and exists_exact(b) and is_ftc_file(b)):
                if row["out_sha256"] and sha256_file(b) != row["out_sha256"]:
                    note = "; beside copy was edited, left in place"
                else:
                    rb = retire_file(self.lib_of(coll), b, self.shares, coll["name"], Path(row["rel_path"]).parent.as_posix(), "beside copy")
                    beside_path, note = None, f"; beside copy retired to {rb}"
            elif exists_exact(b):
                note = "; beside copy left in place"
        self.index(coll).remove_file(row["id"])
        self.reg.update_id(row["id"], status="orphan", library_path=retired, beside_path=beside_path)
        self.reg.event("source_deleted", f"{row['rel_path']} (library copy retired to {retired}{note})",
                       collection=coll["name"], file_id=row["id"])

    def same_stem(self, src: Path):
        try:
            for p in src.parent.iterdir():
                if p != src and p.stem == src.stem and p.suffix.lower() in SUPPORTED:
                    return True
        except OSError:
            pass
        return False

    # ------------------------------------------------------------ process one file

    def owner_of(self, coll, row_id, beside_rel=None, library_rel=None):
        """Another register entry that already uses this output path (compared without letter case,
        because SMB shares and the Text Library are case-insensitive)."""
        for col, val in (("beside_path", beside_rel), ("library_path", library_rel)):
            if val is None:
                continue
            r = self.reg.con.execute(f"SELECT id FROM files WHERE id!=? AND status!='orphan' AND lower({col})=lower(?)",
                                     (row_id, val)).fetchone()
            if r:
                return r["id"]
        return None

    def choose_name(self, coll, row, src, keep_existing=True):
        """Output file name for a source. Keeps the name already in use, so a same-name file that
        appears later does not rename existing copies. Avoids names owned by another document."""
        parent = Path(row["rel_path"]).parent
        if keep_existing and row.get("output_origin") == "ftc":
            for col in ("library_path", "beside_path"):
                cur = row.get(col)
                if cur:
                    want = (Path(coll["name"]) / parent) if col == "library_path" else Path(row["share_rel"]).parent
                    if Path(cur).parent == want:
                        return Path(cur).name
        candidates = [output_name(src, self.same_stem(src)), output_name(src, True),
                      output_name(src, True, sha256_bytes(row["rel_path"].encode("utf-8"))[:8])]
        for name in candidates:
            b_rel = (Path(row["share_rel"]).parent / name).as_posix() if coll.get("beside", True) else None
            l_rel = (Path(coll["name"]) / parent / name).as_posix() if coll.get("library", True) else None
            if self.owner_of(coll, row["id"], b_rel, l_rel):
                continue
            claimed = getattr(self, "_claimed", None)
            keys = {k.casefold() for k in (f"b:{b_rel}" if b_rel else "", f"l:{l_rel}" if l_rel else "") if k}
            if claimed is not None and keys & claimed:
                continue          # another document in this batch takes that name
            lp = self.lib_of(coll) / l_rel if l_rel else None
            if lp is not None and lp.exists() and not is_ftc_file(lp) and row.get("library_path") != l_rel:
                bp = self.shares / b_rel if b_rel else None
                if not (bp and bp.is_file() and sha256_file(bp) == sha256_file(lp)):
                    continue  # something else is already stored under that name in the library
                # otherwise it is the library copy of the hand-made copy beside the original, known to an earlier register (FTC-F41)
            if not keep_existing and row.get("output_origin") == "ftc" and b_rel:
                bp = self.shares / b_rel
                if bp.exists() and not is_ftc_file(bp):
                    continue      # a hand-made copy already has that name in the folder moved to (FTC-F32)
            if claimed is not None:
                claimed |= keys
            return name
        raise UnsafePath("no free name for the text copy: other documents or files that DocWeb did not make use all of them. Nothing was overwritten")

    def set_aside(self, coll, row, path, original=None):
        """Move a version that a person wrote to _Retired, before DocWeb writes a file of that name. Nothing is ever lost."""
        lib = self.lib_of(coll)
        kept = retire_file(lib, path, lib if path.is_relative_to(lib) else self.shares, coll["name"],
                           Path(row["rel_path"]).parent.as_posix(), "edited copy", original)
        self.reg.event("version_kept", f"{row['rel_path']} (the edited text copy is now {kept})", "WARNING", coll["name"], row["id"])

    def make_room(self, coll, row, dst, src):
        """Set aside whatever stands where the copy src is moved to."""
        if os.path.lexists(dst) and not (src.exists() and os.path.samefile(src, dst)):
            self.set_aside(coll, row, dst)

    def keep_version(self, coll, row, path, known):
        """Only a recorded hash proves this version can be replaced."""
        try:
            path.lstat()  # Also catches a different spelling on a case-insensitive share.
        except FileNotFoundError:
            return
        if not known or sha256_file(path) != known:
            self.set_aside(coll, row, path)

    def write_copy(self, coll, row, path, data, root, known):
        atomic_write(path, data, root, known, lambda p: self.set_aside(coll, row, p, path.name))

    def plan(self, row):
        """Decide what to do with a queued row. Runs in the main thread."""
        coll = self.coll(row["collection"])
        root, src = self.src_of(coll, row["rel_path"])
        if src is None:
            raise UnsafePath(f"{row['rel_path']} is not under a configured folder of {coll['name']}")
        out_name = self.choose_name(coll, dict(row), src)
        beside = src.parent / out_name
        lib = self.lib_of(coll) / coll["name"] / Path(row["rel_path"]).parent / out_name
        force = row["status"] == "queued_force"
        return coll, src, beside, lib, force

    def convert(self, row, src, ocr_allowed):
        """Runs in a worker thread. Pure extraction, no register or share writes."""
        # External readers reopen paths. Give them only a private, bounded snapshot.
        with open_regular(src) as stream:
            st = os.fstat(stream.fileno())
            if st.st_size > self.cfg["max_file_mb"] * 1048576:
                raise ex.ExtractionError("too_large", "Source exceeds the size limit")
            if (st.st_size, st.st_mtime) != (row["size"], row["mtime"]):
                raise OSError("Source changed before conversion")
            # the reservation ends only after the folder and its snapshot are gone
            with self.tmp_room(object(), st.st_size), tempfile.TemporaryDirectory() as folder:
                return self.convert_in(row, stream, st, folder, src, ocr_allowed)

    @contextlib.contextmanager
    def tmp_room(self, key, size):
        """The snapshot, OCR images and repaired copies all live in the worker's /tmp, which is memory.
        A file starts only when its share fits beside what the running ones reserved, else it waits."""
        need = size + TMP_HEADROOM
        with self._tmp_lock:
            usage = shutil.disk_usage(tempfile.gettempdir())
            if need > usage.total:
                raise ex.ExtractionError("too_large", f"needs {need // 1048576} MB of temporary space, the worker has {usage.total // 1048576} MB")
            if usage.free - sum(self._tmp_reserved.values()) < need:
                if not self._tmp_reserved:          # nothing of ours is running: waiting would not help, a normal try failed
                    raise OSError(f"needs {need // 1048576} MB of temporary space, only {usage.free // 1048576} MB is free")
                raise TmpFull(f"waits for {need // 1048576} MB of temporary space")
            self._tmp_reserved[key] = need
        try:
            yield
        finally:
            with self._tmp_lock:
                self._tmp_reserved.pop(key, None)

    def convert_in(self, row, stream, st, folder, src, ocr_allowed):
            snapshot = Path(folder) / src.name
            with snapshot.open("xb") as output:
                remaining = st.st_size
                while remaining:
                    chunk = stream.read(min(remaining, 1048576))
                    if not chunk:
                        raise OSError("Source shortened during conversion")
                    output.write(chunk)
                    remaining -= len(chunk)
            if stream.read(1) or sha256_file(snapshot) != row["sha256"]:
                raise OSError("Source changed during conversion")
            return self.extract_snapshot(row, snapshot, ocr_allowed)

    def extract_snapshot(self, row, src, ocr_allowed):
        """All tool calls for one document, the daytime page count included, share per_document_timeout."""
        running = self.running.get(dict(row).get("id"), {})

        def on_page(page, pages):
            running.update(page=page, pages=pages, page_since=iso())
            self.moved = iso()

        ex.start_deadline(int(self.cfg.get("per_document_timeout", 7200)), on_page)
        try:
            return self._extract_snapshot(row, src, ocr_allowed)
        finally:
            ex.start_deadline(None)

    def _extract_snapshot(self, row, src, ocr_allowed):
        if row["ext"] in UNSUPPORTED:
            raise ex.ExtractionError("unsupported", f"{row['ext']} files are not converted")
        ocr_allowed = ocr_allowed and in_window(self.cfg["ocr_window"])      # the night may have ended since the batch was made
        cfg = self.cfg if ocr_allowed else dict(self.cfg, _remaining=int(self.cfg["ocr_daytime_max_pages"]))
        ext = row["ext"]
        if ext in (".doc", ".ppt") and (real := ex.real_type(src)):
            src, ext = src.rename(src.with_suffix(real)), real          # src is the private snapshot, never the original
        kind = SUPPORTED[ext]
        if kind == "pdf" and not ocr_allowed:
            try:
                need = ex.estimate_ocr_pages(src, self.cfg["per_file_timeout"], int(self.cfg["ocr"]["min_chars"]))
            except ex.ExtractionError as exc:
                if "no page count" not in str(exc):
                    raise
                need = None
            if need is None:
                raise ex.ExtractionError("deferred", "Unknown page count")
            ocr_allowed = need <= int(self.cfg["ocr_daytime_max_pages"])
            if not ocr_allowed:
                raise ex.ExtractionError("deferred", f"{need} pages need OCR, deferred to {self.cfg['ocr_window']}")
        if kind == "image" and not ocr_allowed:
            ocr_allowed = int(self.cfg["ocr_daytime_max_pages"]) >= 1     # 0 means no OCR at all by day
        if ext in ZIP_TYPES:
            try:
                with zipfile.ZipFile(src) as z:
                    total = sum(i.file_size for i in z.infolist())
            except zipfile.BadZipFile as e:
                raise ex.ExtractionError("corrupt", f"not a valid Office file: {e}")
            if total > int(self.cfg.get("max_unzipped_mb", 500)) * 1024 * 1024:
                raise ex.ExtractionError("too_large", f"expands to {total // 1048576} MB, over max_unzipped_mb")
            need = 0 if ocr_allowed else ex.picture_count(src)
            if need > int(self.cfg["ocr_daytime_max_pages"]):
                raise ex.ExtractionError("deferred", f"{need} pictures need OCR, deferred to {self.cfg['ocr_window']}")
        t0 = time.time()
        result = ex.extract(src, kind, cfg, ocr_allowed)
        result["duration"] = round(time.time() - t0, 1)
        return result

    def source_changed(self, row, src):
        """True if the source changed while it was being read (FTC regression case). The row is
        re-hashed and retried after the settle time, and nothing is written."""
        with open_regular(src) as stream:
            st = os.fstat(stream.fileno())
        if st.st_size > self.cfg["max_file_mb"] * 1048576:
            self.reg.update_id(row["id"], size=st.st_size, mtime=st.st_mtime, sha256=None, status="too_large")
            return True
        if row["sha256"] and (st.st_size, st.st_mtime) == (row["size"], row["mtime"]):
            return False
        nxt = now() + datetime.timedelta(seconds=int(self.cfg["settle_seconds"]) + 1)
        sha = sha256_file(src, expected=st, progress=self.pulse)
        self.reg.update_id(row["id"], size=st.st_size, mtime=st.st_mtime, sha256=sha, status="retry",
                           next_try=nxt.isoformat(timespec="seconds"))
        self.reg.event("changed_during_conversion", row["rel_path"], "WARNING", row["collection"], row["id"])
        return True

    @staticmethod
    def copy_pages(text, origin):
        pages = pages_from_markdown(text)
        if origin == "ftc" and len(pages) > 1 and pages[0][0] is None:
            pages = pages[1:]   # generated title
        return pages

    def publish_index(self, coll, row, pages):
        try:
            self.index(coll).replace_file(row["id"], row["rel_path"], pages)
        except Exception:
            log.exception("Search index pending for %s", row["id"])
            self.reg.event("index_error", row["rel_path"], "ERROR", coll["name"], row["id"])
            return
        self.reg.set_state(f"revision:{row['id']}", row["sha256"])
        self.reg.set_state(f"pending:{row['id']}", None)

    def replay_pending(self):
        keys = self.reg.con.execute("SELECT key FROM state WHERE key LIKE 'pending:%' AND value!='null'").fetchall()
        for key, in keys:
            r = self.reg.by_id(int(key.split(":")[1]))
            if not r or r["status"] not in DONE_STATES or self.reg.get_state(key) != r["sha256"]:
                continue
            coll = self.coll(r["collection"])
            if not coll or self.identity_mismatches(coll):
                continue
            try:
                for root, rel in ((self.lib_of(coll), r["library_path"]), (self.shares, r["beside_path"])):
                    if rel and contained(root / rel, root) and exists_exact(root / rel):
                        data = regular_bytes(root / rel)
                        if sha256_bytes(data) == r["out_sha256"]:
                            self.publish_index(coll, r, self.copy_pages(data.decode("utf-8", "replace"), r["output_origin"]))
                            break
            except Exception:
                log.exception("Could not restore index for %s", r["id"])

    def copies_of(self, row, coll):
        return [root / rel for root, rel in ((self.shares, row["beside_path"]), (self.lib_of(coll), row["library_path"])) if rel]

    def edited(self, row, coll):
        """A person changed one of the copies DocWeb made."""
        return any(p.is_file() and sha256_file(p) != row["out_sha256"] for p in self.copies_of(row, coll))

    def half_written(self, row):
        """A writing stopped after the first copy, so the old text is no longer whole. Also when nobody can tell."""
        again = self.reg.get_state(f"again:{row['id']}") or {}
        try:
            return again.get("new", row["out_sha256"]) != row["out_sha256"] and any(
                Path(p).is_file() and sha256_file(Path(p)) == again["new"] for p in again["places"])
        except OSError:
            return True

    def old_text_stays(self, row, why=None):
        """A document that is read once more only because of an update keeps what it has, if a person edited the copy or
        the new reading failed. Without why: only look whether it is such a document."""
        again = row["status"] != "queued_force" and self.reg.get_state(f"again:{row['id']}")
        if not again or again["sha256"] != row["sha256"]:
            return False
        if why:
            self.reg.update_id(row["id"], status=again["status"], attempts=0, last_error=None)
            self.reg.forget_state(f"again:{row['id']}")
            self.reg.event("read_again", f"{row['rel_path']}: {why}, the old text stays", "WARNING", row["collection"], row["id"])
        return True

    def finish(self, row, coll, src, beside, lib, result):
        if self.source_changed(row, src) or self.library_away(coll):      # stays in the queue
            return
        if self.old_text_stays(row) and not self.half_written(row) and self.edited(row, coll):
            self.old_text_stays(row, "a person edited the text copy")
            return
        status = "success_with_warnings" if result["warnings"] else "success"
        data = render(self.cfg, coll, row["share_rel"], src, row["sha256"], row["size"], row["mtime"],
                      result, status, self.tools)
        self.reg.set_state(f"pending:{row['id']}", row["sha256"])
        out_sha = sha256_bytes(data)
        if self.old_text_stays(row):
            if self.half_written(row):         # the old text is no longer whole, so this is an ordinary document now
                self.reg.forget_state(f"again:{row['id']}")
            else:
                self.reg.set_state(f"again:{row['id']}", {
                    **self.reg.get_state(f"again:{row['id']}"), "new": out_sha, "places": [str(beside), str(lib)]})
        beside_rel = None
        if coll.get("beside", True):
            if exists_exact(beside) and not is_ftc_file(beside) and row["status"] != "queued_force":
                raise UnsafePath(f"a file that DocWeb did not make appeared at {beside.name}; not overwritten")
            known = self.written(row, "beside_path", beside.relative_to(self.shares))
            self.keep_version(coll, row, beside, known)
            self.write_copy(coll, row, beside, data, self.src_of(coll, row["rel_path"])[0], known)
            self.reg.forget_state(f"again:{row['id']}")        # half_written is only for a stop between these two lines
            beside_rel = beside.relative_to(self.cfg["shares_root"]).as_posix()
        lib_rel = None
        if coll.get("library", True):
            known = self.written(row, "library_path", lib.relative_to(self.lib_of(coll)))
            self.keep_version(coll, row, lib, known)
            self.write_copy(coll, row, lib, data, self.lib_of(coll), known)
            lib_rel = lib.relative_to(self.lib_of(coll)).as_posix()
        dups = self.reg.find_sha(row["sha256"], exclude_id=row["id"])
        self.reg.update_id(row["id"], status=status, engine=result["engine"], processor=f"ftc {VERSION}",
                           pages=result["page_count"], ocr_pages=result["ocr_pages"],
                           languages=result["languages"], warnings=result["warnings"], out_sha256=out_sha,
                           beside_path=beside_rel, library_path=lib_rel, output_origin="ftc",
                           duration=result.get("duration"), last_success=iso(), last_error=None,
                           next_try=None, duplicate_of=dups[0]["id"] if dups else None)
        self.reg.forget_state(f"again:{row['id']}")
        self.publish_index(coll, row, [(p["n"], p["plain"]) for p in result["pages"]])
        self.reg.event("converted", f"{row['rel_path']} ({status}, {result.get('duration')} s)",
                       collection=coll["name"], file_id=row["id"])

    @staticmethod
    def written(row, column, rel):
        """Hash of what DocWeb wrote last at this place. A hand-made copy beside the original was never written by DocWeb."""
        if row[column] != rel.as_posix() or (column == "beside_path" and row["output_origin"] == "manual"):
            return None
        return row["out_sha256"]

    def adopt_manual(self, row, coll, beside, lib):
        """A Full Text copy made earlier by hand exists. Keep it, copy it to the library, index it."""
        limit = int(self.cfg["max_file_mb"] * 1048576)
        with open_regular(beside) as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > limit:
                raise ex.ExtractionError("too_large", "Hand-made copy exceeds the size limit")
            data = stream.read(size + 1)
        if len(data) != size:
            raise OSError("Hand-made copy changed while reading")
        self.reg.set_state(f"pending:{row['id']}", row["sha256"])
        lib_rel = None
        if coll.get("library", True):
            if not exists_exact(lib) or sha256_file(lib) != sha256_bytes(data):
                known = self.written(row, "library_path", lib.relative_to(self.lib_of(coll)))
                self.keep_version(coll, row, lib, known)
                self.write_copy(coll, row, lib, data, self.lib_of(coll), known)
            lib_rel = lib.relative_to(self.lib_of(coll)).as_posix()
        text = data.decode("utf-8", "replace")
        self.reg.update_id(row["id"], status="skipped_existing", output_origin="manual",
                           beside_path=beside.relative_to(self.cfg["shares_root"]).as_posix(),
                           library_path=lib_rel, out_sha256=sha256_bytes(data), last_success=iso())
        self.publish_index(coll, row, pages_from_markdown(text))
        self.reg.forget_state(f"again:{row['id']}")
        self.reg.event("kept_existing", row["rel_path"], collection=coll["name"], file_id=row["id"])

    def note_error(self, exc, **facts):
        return errorlog.record(self.state_dir / "logs", "worker", exc, **facts)

    def fail(self, row, exc, step="convert"):
        new = self.reg.con.execute("SELECT sha256, status FROM files WHERE id=?", (row["id"],)).fetchone()
        if new and new["sha256"] != row["sha256"]:          # the reading found a newer version meanwhile, which waits already
            return
        if new and new["status"] in DONE_STATES and row["status"] not in DONE_STATES:   # copies and register are written, search follows by itself
            self.note_error(exc, step=step, collection=row["collection"], document=row["id"], path=row["rel_path"])
            return
        if isinstance(exc, (TmpFull, output.LibraryAway)):          # waiting is not a failed try: same status, taken again by the next batch
            self.reg.update_id(row["id"], last_error=str(exc))
            return
        attempts = (row["attempts"] or 0) + 1
        if isinstance(exc, ex.ExtractionError) and exc.status == "deferred":
            self.reg.update_id(row["id"], status="deferred", last_error=str(exc))
            return
        final = isinstance(exc, ex.ExtractionError) or attempts >= int(self.cfg["max_attempts"])
        at = self.running.get(row["id"], {})
        self.note_error(exc, step=step, collection=row["collection"], document=row["id"], path=row["rel_path"], type=row["ext"],
                        size=row["size"], engine=SUPPORTED.get(row["ext"]), page=at.get("page"), pages=at.get("pages") or row["pages"],
                        since=at.get("since"), attempt=attempts, limits={k: self.cfg.get(k) for k in (
                            "max_attempts", "per_file_timeout", "per_document_timeout", "max_file_mb", "max_unzipped_mb", "workers")},
                        next="given up" if final else "tried again later")
        if final and not self.half_written(row) and self.old_text_stays(row, f"could not be read again ({str(exc)[:300]})"):
            return
        if isinstance(exc, ex.ExtractionError):
            self.reg.update_id(row["id"], status=exc.status, last_error=str(exc), attempts=attempts)
            self.reg.event(exc.status, f"{row['rel_path']}: {exc}", "WARNING", row["collection"], row["id"])
            return
        msg = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, subprocess.CalledProcessError):
            msg += " " + (exc.stderr or b"").decode("utf-8", "replace")[:300]
        if attempts < int(self.cfg["max_attempts"]):
            nxt = now() + datetime.timedelta(minutes=10 * 2 ** (attempts - 1))
            self.reg.update_id(row["id"], status="retry", attempts=attempts, last_error=msg[:1000],
                               next_try=nxt.isoformat(timespec="seconds"))
        else:
            self.reg.update_id(row["id"], status="failed", attempts=attempts, last_error=msg[:1000])
        self.reg.event("error", f"{row['rel_path']}: {msg[:500]}", "ERROR", row["collection"], row["id"])

    # ------------------------------------------------------------ queue

    def due_rows(self, limit=40, only_new=False):
        night = in_window(self.cfg["ocr_window"])
        if self.held is None:
            self.settle_libraries()
        cols = {c["name"]: c for c in self.collections() if c["name"] not in self.held and not self.identity_mismatches(c)
                and not self.library_away(c)}
        names = list(cols)
        if self._turn in names:          # begin after the collection that came last
            names = names[names.index(self._turn) + 1:] + names[:names.index(self._turn) + 1]
        q = ("SELECT * FROM files WHERE collection=? AND (status IN ('queued','queued_force')"
             " OR (status='retry' AND next_try <= ?)" + (" OR status='deferred'" if night else "") + ")")
        due = now().isoformat(timespec="seconds")
        if only_new:
            q += " AND output_origin IS NULL"

        def ready(coll, order):
            for r in self.reg.con.execute(q + " ORDER BY " + order, (coll["name"], due)):
                if self.excluded(coll, r["rel_path"]):
                    continue          # taken out of search at the next scan, never converted again
                src = self.src_of(coll, r["rel_path"])[1]
                if src is None or src.exists():
                    yield r

        # The collections take turns. Within each, the oldest and the newest waiting document take turns too.
        lines = [(ready(cols[n], order), n) for order in ("updated ASC, id ASC", "updated DESC, id DESC") for n in names]
        out = {}
        while lines and len(out) < limit:
            for line in list(lines):
                row = next((r for r in line[0] if r["id"] not in out), None)
                if row is None:
                    lines.remove(line)
                    continue
                out[row["id"]] = row
                if len(out) == limit:
                    break
        for line in lines:
            line[0].close()          # an open read would keep the register locked
        return list(out.values())

    def pause_requested(self):
        return self.paused() or self.ctl.execute(
            "SELECT 1 FROM commands WHERE status='pending' AND command='pause' LIMIT 1").fetchone()

    def hold_back(self):
        """Start no further document: a pause, or a request or scan that is due as soon as the running ones are done."""
        return self._ending or self.pause_requested() or (self.looping and not self.reading and (
            self.command_waits() or time.time() >= self.reg.get_state("next_scan", 0)))

    def process_batch(self, only_new=False, limit=40):
        return self.drive(self.batch(self.due_rows(limit, only_new=only_new)))

    @staticmethod
    def drive(batch):
        """Run a batch to its end and return how many documents it handled."""
        while True:
            try:
                next(batch)
            except StopIteration as end:
                return end.value

    def batch(self, rows, between=False):
        """Convert these documents. between: give the control back (yield True) instead of waiting."""
        if not rows:
            return 0
        if not between:
            self.step("converting")
        try:
            return (yield from self._batch(rows, between))
        finally:
            self.current = self._claimed = None
            self.running.clear()

    def _batch(self, rows, between):
        night = in_window(self.cfg["ocr_window"])
        done = 0
        self._claimed = set()          # output names taken by documents planned in this batch
        with cf.ThreadPoolExecutor(max_workers=int(self.cfg["workers"])) as pool:
            futures = {}
            waiting = iter(rows)
            while True:
                while len(futures) < int(self.cfg["workers"]):
                    if self.hold_back():
                        break
                    row = next(waiting, None)
                    if row is None:
                        break
                    self._turn = row["collection"]
                    try:
                        coll, src, beside, lib, force = self.plan(row)
                        if self.source_changed(row, src):
                            continue
                    except Exception as e:      # noqa: BLE001
                        self.fail(row, e, "plan the copy")
                        continue
                    if not src.exists():
                        continue
                    if self.pause_requested():
                        break
                    try:
                        if self.old_text_stays(row) and not self.half_written(row) and self.edited(row, coll):
                            self.old_text_stays(row, "a person edited the text copy")
                            done += 1
                            continue
                    except Exception as e:      # noqa: BLE001
                        self.fail(row, e, "look at the text copy")
                        continue
                    if coll.get("beside", True) and beside.exists() and not is_ftc_file(beside) and not force:
                        try:
                            self.adopt_manual(row, coll, beside, lib)
                        except Exception as e:
                            self.fail(row, e, "take over a hand-made copy")
                        done += 1
                        self.changed += 1
                        continue
                    self.current = {"collection": row["collection"], "path": row["rel_path"]}    # what the dashboard shows during long OCR
                    self.running[row["id"]] = {"id": row["id"], "collection": row["collection"], "path": row["rel_path"],
                                               "since": iso(), "page": None, "pages": None}
                    self.moved = iso()
                    futures[pool.submit(self.convert, row, src, night)] = (row, coll, src, beside, lib)
                if not futures:
                    break
                self.heartbeat()
                self.tell()
                while not (finished := cf.wait(futures, timeout=0 if between else 3, return_when=cf.FIRST_COMPLETED)[0]):
                    self.beat()          # page numbers, and a sign of life during long OCR jobs
                    if between:
                        yield True
                for fut in finished:
                    row, coll, src, beside, lib = futures.pop(fut)
                    step = "read the document"
                    try:
                        result = fut.result()
                        step = "write the copies and the search index"
                        self.finish(row, coll, src, beside, lib, result)
                    except Exception as e:      # noqa: BLE001 - every failure is recorded, never fatal
                        self.fail(row, e, step)
                    self.running.pop(row["id"], None)
                    self.moved = iso()
                    done += 1
                    self.changed += 1
                running = next(iter(futures.values()), None)
                self.current = {"collection": running[0]["collection"], "path": running[0]["rel_path"]} if running else None
                self.heartbeat()
                if between:
                    yield True
        return done

    # ------------------------------------------------------------ commands, reports, validation

    def unfinished(self, move=False):
        previous = self.reg.get_state("unfinished") or {}
        found, roots = {}, {}
        for coll in [*self.collections(), {"name": "_Support", "sources": []}]:
            lib = self.lib_of(coll)
            for root in library_places(self.cfg, self.reg, coll["name"]):
                roots.setdefault(root, (root, {"name": "_Support"}))
            for source in coll["sources"]:
                roots[self.shares / source["path"]] = (lib, coll)
        for root, (lib, coll) in roots.items():
            if root.is_symlink():
                continue
            for folder, dirs, files in os.walk(root):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS or d == "_Reports"]
                for name in files:
                    if not name.startswith(".ftc-tmp-"):
                        continue
                    path = Path(folder) / name
                    try:
                        st = path.lstat()
                        if path.is_symlink() or not path.is_file() or st.st_mtime >= time.time() - 86400:
                            continue
                        identity = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
                        found[str(path)] = identity          # stays known if it cannot be moved now
                        if move and previous.get(str(path)) == identity and not self.library_away(coll):
                            retire_file(lib, path, root, coll["name"], "", "unfinished")
                            del found[str(path)]
                    except (OSError, UnsafePath) as e:
                        log.warning("Cannot check unfinished file %s: %s", path, e)
        self.reg.set_state("unfinished", found)

    def requeue(self, row, state, again=False):
        """Queue one register row again. Deleted, detached and excluded documents are left alone."""
        coll = row and next((x for x in self.collections() if x["name"] == row["collection"]), None)
        if not coll or row["status"] in ("orphan", "detached") or self.excluded(coll, row["rel_path"]):
            return False
        if not again:
            self.reg.forget_state(f"again:{row['id']}")
        self.reg.update_id(row["id"], status=state, attempts=0)
        return True

    def look_after_trial(self, first=False):
        """The live trial of the test report runs in a thread of its own, so a long document cannot hold it up.
        The request is marked before the start: a trial that ends the worker is never started again."""
        if not first and time.monotonic() < getattr(self, "_trial_due", 0):
            return
        self._trial_due = time.monotonic() + 3
        done = "UPDATE commands SET status=?, handled=?, result=? WHERE id=?"
        if first:
            self.ctl.execute("UPDATE commands SET status='error', handled=?, result='the worker ended during the trial'"
                             " WHERE status='running' AND command='self_test'", (iso(),))
        elif self.trial:
            if "files" not in self.trial:
                if time.monotonic() > self.trial["end"]:        # it hangs and keeps its room, so no other one starts beside it
                    self.trial["given_up"] = True
                    self.ctl.execute("UPDATE commands SET status='error', handled=?, result='a trial hangs since ' || ? || '. Restart the app'"
                                     " WHERE status IN ('pending','running') AND command='self_test'", (iso(), self.trial["since"][:16].replace("T", " ")))
                    self.ctl.commit()
                return
            if self.trial.get("given_up"):          # it ended after all, nobody waits for it any more
                self.trial = None
                return
            result = self.trial
            self.reg.set_state("trial", {k: v for k, v in result.items() if k != "end"})
            good = sum(f["ok"] for f in result["files"])
            self.ctl.execute(done, ("done", iso(), f"{good} of {len(result['files'])} trial documents read correctly", result["id"]))
            self.ctl.commit()
            self.trial = None           # only now, so that a locked database is tried again
            return
        elif row := self.ctl.execute("SELECT id FROM commands WHERE status='pending' AND command='self_test' ORDER BY id LIMIT 1").fetchone():
            self.ctl.execute(done, ("running", None, None, row["id"]))
            self.ctl.commit()           # before the start, or a trial that ends the worker would start again
            self.trial = {"id": row["id"], "since": iso(), "end": time.monotonic() + 600}
            threading.Thread(target=self.run_trial, args=(self.trial,), daemon=True).start()
        self.ctl.commit()

    def run_trial(self, trial):
        """In its own thread: fills the dictionary only, the main thread writes it down."""
        files = []
        try:
            from .trial import run
            with self.tmp_room(object(), 0), tempfile.TemporaryDirectory() as folder:
                files = run(self.cfg, Path(folder))
        except TmpFull:
            trial["skipped"] = "The temporary space is in use by documents that are being read"
        except Exception as e:      # noqa: BLE001
            self.note_error(e, step="live trial", next="trial ended")
            files = [{"name": "All trial documents", "ok": False, "seconds": 0, "problem": f"{type(e).__name__}: {e}"[:300]}]
        try:
            killed = Path("/sys/fs/cgroup/memory.events")
            trial.update(room=errorlog.room(), ts=iso(),
                         memory_kills=int((re.search(r"^oom_kill (\d+)", killed.read_text(), re.M) or [0, 0])[1]) if killed.is_file() else None)
        except Exception as e:      # noqa: BLE001 - facts beside the trial
            self.note_error(e, step="live trial", next="without the facts about memory")
        finally:
            trial["files"] = files      # last, the main thread waits for it

    def handle_commands(self, only=None):
        self.look_after_trial()
        rows = self.ctl.execute("SELECT * FROM commands WHERE status='pending' AND command!='self_test' ORDER BY id").fetchall()
        for c in rows:
            if only and c["command"] not in only:
                continue
            args = json.loads(c["args"] or "{}")
            result = "ok"
            try:
                cmd = c["command"]
                if cmd == "pause":
                    self.reg.set_state("paused", True)
                elif cmd == "resume":
                    self.reg.set_state("paused", False)
                elif cmd == "rescan":
                    self.reg.set_state("next_scan", 0)
                elif cmd == "unfinished":
                    self.unfinished(move=True)
                elif cmd == "retry_failed":
                    n = self.reg.con.execute("UPDATE files SET status='queued', attempts=0, updated=? WHERE status IN"
                                             " ('failed','retry','corrupt')", (iso(),)).rowcount
                    self.reg.con.commit()
                    result = f"{n} files queued"
                elif cmd == "reprocess":
                    ids = [int(i) for i in args.get("ids", [])]
                    state = "queued_force" if args.get("include_manual") else "queued"
                    n = sum(self.requeue(self.reg.con.execute("SELECT * FROM files WHERE id=?", (i,)).fetchone(), state)
                            for i in ids)
                    result = f"{n} files queued" + (f", {len(ids) - n} deleted, detached or excluded left alone" if n < len(ids) else "")
                elif cmd == "validate":
                    result = self.validate()[0]
                elif cmd == "set_collections":
                    cols, messages = validate_collections(args["collections"])
                    errors = config_errors(messages)
                    bad = [s_["path"] for c in cols for s_ in c["sources"]
                           if not contained(self.shares / s_["path"], self.shares)]
                    if errors or bad:
                        raise ValueError("; ".join(errors + [f"outside the shares: {b}" for b in bad]))
                    self.cfg["collections"] = cols
                    save_config(self.cfg)
                    write_readme(self.cfg)
                    self.reg.set_state("next_scan", 0)
                elif cmd == "allow_retire":
                    self.reg.set_state(f"retire_allow:{args['collection']}", True)
                    self.reg.set_state("next_scan", 0)
                    result = f"retirement allowed once for {args['collection']}"
                else:
                    result = f"unknown command {cmd}"
                self.reg.event("command", f"{cmd} by {c['username']}: {result}")
                status = "done"
            except Exception as e:      # noqa: BLE001
                result, status = f"error: {e}", "error"
                self.note_error(e, step=f"request {c['command']}", next="request ended")
            self.ctl.execute("UPDATE commands SET status=?, handled=?, result=? WHERE id=?",
                             (status, iso(), str(result)[:1000], c["id"]))
            self.ctl.commit()

    def keep_users(self):
        """Copy the user database to the settings folder when the web page or a command changed it."""
        if setup_dir():
            seen = self.ctl.execute("PRAGMA data_version").fetchone()[0]
            if seen != getattr(self, "users_seen", None):
                from .setup import keep_users
                keep_users(self.state_dir)
                self.users_seen = seen

    def heartbeat(self):
        self.keep_users()
        if not self.reg.get_state("monitor_since"):
            self.reg.set_state("monitor_since", iso())
        self.reg.set_state("heartbeat", {
            "ts": iso(), "current": self.current, "paused": self.paused(),
            "queue": self.reg.con.execute("SELECT COUNT(*) FROM files WHERE status IN"
                                          " ('queued','queued_force','retry','deferred')").fetchone()[0],
            "version": VERSION, "tools": self.tools, "last_cycle": self.reg.get_state("last_cycle"),
            "config_errors": self.cfg.get("config_errors", []) + [json.loads(r["value"]) for r in self.reg.con.execute(
                "SELECT value FROM state WHERE key LIKE 'library_problem:%' AND value!='null'")],
            "retire_holds": [r["key"].split(":", 1)[1] for r in self.reg.con.execute(
                "SELECT key FROM state WHERE key LIKE 'retire_hold:%' AND value!='null'")],
            "identity_blocks": [r["key"].split(":", 1)[1] for r in self.reg.con.execute(
                "SELECT key FROM state WHERE key LIKE 'identity_block:%' AND value!='null'")],
        })

    def validate(self, deep=False):
        """Check every current copy against the register and its source (FTC-F24). Writes only the
        findings to the register. Never changes a copy. Returns (summary, findings)."""
        checked, findings = 0, []
        counts = {}
        self.step("Checking all copies")
        for r in self.reg.files():
            self.pulse()
            if r["status"] not in DONE_STATES:
                continue
            coll = self.coll(r["collection"])
            if coll is None:
                continue
            issues = []
            parent_share = Path(r["share_rel"]).parent
            parent_lib = Path(coll["name"]) / Path(r["rel_path"]).parent
            bp = self.shares / r["beside_path"] if r["beside_path"] else None
            lp = self.lib_of(coll) / r["library_path"] if r["library_path"] else None
            if coll.get("beside", True) or r["output_origin"] == "manual":
                if bp is None:
                    issues.append("beside copy not recorded")
                elif not exists_exact(bp):
                    issues.append("beside copy missing")
                elif r["output_origin"] == "ftc" and Path(r["beside_path"]).parent != parent_share:
                    issues.append("beside copy is not next to its source")
            if coll.get("library", True):
                if lp is None:
                    issues.append("library copy not recorded")
                elif not exists_exact(lp):
                    issues.append("library copy missing")
                elif Path(r["library_path"]).parent != parent_lib:
                    issues.append("library copy is not in the folder that matches its source")
            b_data = regular_bytes(bp) if bp is not None and exists_exact(bp) else None
            l_data = regular_bytes(lp) if lp is not None and exists_exact(lp) else None
            if b_data is not None and l_data is not None and b_data != l_data:
                issues.append("library copy differs from beside copy")
            data = l_data if l_data is not None else b_data
            if data is not None:
                text = data.decode("utf-8", "replace")
                if r["output_origin"] == "ftc":
                    issues += location_issues(text, self.cfg, r)
                    if r["out_sha256"] and sha256_bytes(data) != r["out_sha256"]:
                        issues.append("copy was edited after conversion")
                if coll["slug"] not in counts:
                    db = SearchIndex(self.state_dir, coll["slug"], readonly=True).con
                    counts[coll["slug"]] = dict(db.execute(
                        "SELECT file_id, COUNT(*) FROM pages GROUP BY file_id")) if db else {}
                indexed = counts[coll["slug"]].get(r["id"], 0)
                expected = sum(bool(t.strip()) for _, t in self.copy_pages(text, r["output_origin"]))
                if indexed != expected:
                    issues.append(f"search index has {indexed} pages, copy has {expected}")
                pages = [p for p in pages_from_markdown(text) if p[0] is not None]
                if r["ext"] == ".pdf" and r["pages"] and len(pages) != r["pages"]:
                    issues.append(f"{len(pages)} page sections for {r['pages']} pages")
                if r["ext"] == ".pdf":
                    empty = [n for n, t in pages if len(t.strip()) < 20]
                    if empty:
                        issues.append(f"near-empty pages {empty[:10]}")
                if "\ufffd" in text:
                    issues.append(f"{text.count(chr(0xFFFD))} unreadable characters")
            root, src = self.src_of(coll, r["rel_path"])
            if src is None:
                issues.append("source folder is no longer configured for this collection")
            try:
                if src is None:
                    raise OSError("no source folder")
                st = src.stat()
                if st.st_size != r["size"] or st.st_mtime != r["mtime"]:
                    issues.append("source changed since conversion (next scan queues it)")
                elif deep and sha256_file(src) != r["sha256"]:
                    issues.append("source hash differs from register")
            except OSError:
                issues.append("source missing (next scan retires the copies)")
            checked += 1
            if issues:
                findings.append({"id": r["id"], "collection": r["collection"], "path": r["rel_path"],
                                 "origin": r["output_origin"], "issues": issues})
            self.reg.update_id(r["id"], validation={"checked": iso(), "issues": issues})
        self.reg.event("validate", f"{checked} copies checked, {len(findings)} with issues")
        return f"{checked} copies checked, {len(findings)} with issues", findings

    def repair_metadata(self, confirm=False):
        """Rewrite stale location headers of ftc copies from the register, without extracting again.
        Dry run unless confirm is True. Hand-made copies and copies edited after conversion are skipped."""
        planned = []
        for r in self.reg.files():
            if r["status"] not in DONE_STATES or r["output_origin"] != "ftc":
                continue
            coll = self.coll(r["collection"])
            if coll is None:
                continue
            paths = [p for p in ((self.shares / r["beside_path"]) if r["beside_path"] else None,
                                 (self.lib_of(coll) / r["library_path"]) if r["library_path"] else None) if p and exists_exact(p)]
            if not paths:
                continue
            datas = {regular_bytes(p) for p in paths}
            if len(datas) != 1:
                planned.append((r, "skipped: copies differ"))
                continue
            data = datas.pop()
            if sha256_bytes(data) != r["out_sha256"]:
                planned.append((r, "skipped: edited after conversion"))
                continue
            issues = [i for i in location_issues(data.decode("utf-8", "replace"), self.cfg, r)
                      if not i.startswith("stale source_sha256")]
            if not issues:
                continue
            root, src = self.src_of(coll, r["rel_path"])
            if src is None:
                planned.append((r, "skipped: source folder not configured"))
                continue
            if not confirm:
                planned.append((r, "would update: " + "; ".join(issues)))
                continue
            new = rewrite_location(data, self.cfg, coll, r["share_rel"], src, r["size"], r["mtime"])
            for p in paths:
                known = r["out_sha256"]
                self.keep_version(coll, r, p, known)
                self.write_copy(coll, r, p, new, root if p.is_relative_to(root) else self.lib_of(coll), known)
            self.reg.update_id(r["id"], out_sha256=sha256_bytes(new))
            self.reg.event("metadata_repaired", r["rel_path"], collection=r["collection"], file_id=r["id"])
            planned.append((r, "updated"))
        return planned

    def migrate_register(self, confirm=False):
        """Non-destructive register recovery (FTC-F25, F27, F31).

        Each entry is matched to the configured folders through the source path recorded when it was
        registered (share_rel), never through its register path alone:
          - rekey:   the register path is rewritten to the identity the current settings give,
                     and an ftc library copy is moved to the matching library folder;
          - restore: an entry wrongly marked 'source deleted' whose source file is present is queued
                     again (retired copies stay in _Retired untouched);
          - detach:  an active entry whose source path is under no configured folder is marked
                     'detached' (nothing is retired, nothing is deleted).
        A dry run lists everything. With confirm, the register and search databases are backed up
        first, and the changes are made in one transaction. Originals are never opened for writing."""
        cols = {c["name"]: c for c in self.collections()}
        rows = self.reg.files()
        plan = []
        for r in rows:
            coll = cols.get(r["collection"])
            if coll is None:
                continue
            new_rel = rel_for_share_rel(coll, r["share_rel"])
            present = exists_exact(self.shares / r["share_rel"])
            if new_rel is None:
                if r["status"] not in ("orphan", "detached"):
                    plan.append([r, r["rel_path"], "detach"])
                continue
            if r["status"] in ("orphan", "detached") and present:
                if not self.excluded(coll, new_rel):          # excluded stays detached
                    plan.append([r, new_rel, "restore"])
                continue
            changed = False
            if present and r["status"] not in ("orphan", "detached"):
                try:
                    st = (self.shares / r["share_rel"]).stat()
                    changed = st.st_size != r["size"] or st.st_mtime != r["mtime"]
                except OSError:
                    changed = False
            if changed:
                # 1.0.0 could store the hash of a different file with the same relative name under the
                # recorded path. The entry keeps its recorded path and is converted again from it.
                plan.append([r, new_rel, "requeue"])
            elif new_rel != r["rel_path"]:
                plan.append([r, new_rel, "rekey"])
        planned_ids = {r["id"] for r, _, _ in plan}
        taken = {(r["collection"], r["rel_path"]) for r in rows if r["id"] not in planned_ids}
        final = []
        for item in plan:
            r, new_rel, action = item
            key = (r["collection"], new_rel)
            if key in taken:
                item[2] = "conflict"
            else:
                taken.add(key)
            final.append(item)
        lines = [f"{a:8} {r['collection']} / {r['rel_path']}" + (f"  ->  {n}" if n != r["rel_path"] else "")
                 + f"  [{r['status']}]" for r, n, a in final]
        summary = {a: sum(1 for _, _, x in final if x == a)
                   for a in ("rekey", "restore", "requeue", "detach", "conflict")}
        # inventory: files in the configured folders that have no register entry (registered at the next scan)
        known = {(r["collection"], r["share_rel"]) for r in rows}
        unregistered = 0
        for c in cols.values():
            present_sources = [s_ for s_ in c["sources"] if (self.shares / s_["path"]).is_dir()]
            for full, rel, ext, s_ in self.walk(c, present_sources):
                if (c["name"], f"{s_['path']}/{full.relative_to(self.shares / s_['path']).as_posix()}") not in known:
                    unregistered += 1
        summary["unregistered_files_found"] = unregistered
        lines.append(f"inventory: {unregistered} files in the configured folders have no register entry yet"
                     " (they are registered as new at the next scan)")
        if not confirm or not any(a != "conflict" for _, _, a in final):
            return summary, lines, None

        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        bdir = self.state_dir / "register" / "backups" / f"pre-migrate-{stamp}"
        bdir.mkdir(parents=True, exist_ok=False)
        import sqlite3
        dbs = [self.reg.path] + sorted((self.state_dir / "register" / "search").glob("*.db"))
        for db in dbs:
            src = sqlite3.connect(db)
            dst = sqlite3.connect(bdir / db.name)
            src.backup(dst)
            dst.close()
            src.close()
        con = self.reg.con
        moves = []
        try:
            con.execute("BEGIN")
            for r, new_rel, action in final:
                if action in ("rekey", "restore", "requeue"):
                    con.execute("UPDATE files SET rel_path=? WHERE id=?", (f"::migrating::/{r['id']}", r["id"]))
            for r, new_rel, action in final:
                if action == "rekey":
                    con.execute("UPDATE files SET rel_path=?, updated=? WHERE id=?", (new_rel, iso(), r["id"]))
                    lp = r["library_path"]
                    if lp and not lp.startswith("_Retired/") and r["output_origin"] in ("ftc", "manual"):
                        moves.append((r, new_rel))
                elif action == "requeue":
                    src = self.shares / r["share_rel"]
                    st = src.stat()
                    con.execute("UPDATE files SET rel_path=?, status='queued', attempts=0, last_error=NULL, next_try=NULL,"
                                " size=?, mtime=?, sha256=?, updated=? WHERE id=?",
                                (new_rel, st.st_size, st.st_mtime, sha256_file(src, expected=st), iso(), r["id"]))
                    lp = r["library_path"]
                    if lp and not lp.startswith("_Retired/") and r["output_origin"] in ("ftc", "manual"):
                        moves.append((r, new_rel))
                elif action == "restore":
                    src = self.shares / r["share_rel"]
                    st = src.stat()
                    sha = r["sha256"]
                    if st.st_size != r["size"] or st.st_mtime != r["mtime"]:
                        sha = sha256_file(src, expected=st)
                    lib_path = r["library_path"] if r["library_path"] and not r["library_path"].startswith("_Retired/") else None
                    con.execute("UPDATE files SET rel_path=?, status='queued', attempts=0, last_error=NULL, next_try=NULL,"
                                " size=?, mtime=?, sha256=?, library_path=?, beside_path=NULL, output_origin=NULL,"
                                " updated=? WHERE id=?",
                                (new_rel, st.st_size, st.st_mtime, sha, lib_path, iso(), r["id"]))
                elif action == "detach":
                    con.execute("UPDATE files SET status='detached', updated=? WHERE id=?", (iso(), r["id"]))
                if action != "conflict":
                    con.execute("INSERT INTO events (ts,level,collection,file_id,action,detail) VALUES (?,?,?,?,?,?)",
                                (iso(), "INFO", r["collection"], r["id"], f"migrate_{action}",
                                 f"{r['rel_path']} -> {new_rel} (was {r['status']})"))
            con.commit()
        except Exception:
            con.rollback()
            raise
        for r, new_rel, action in final:
            if action in ("rekey", "restore", "requeue"):
                coll = cols[r["collection"]]
                self.index(coll).con.execute("UPDATE pages SET rel_path=? WHERE file_id=?", (new_rel, r["id"]))
                self.index(coll).con.commit()
        todo = []
        for r, new_rel in moves:
            coll = cols[r["collection"]]
            lib = self.lib_of(coll)
            old = lib / r["library_path"]
            todo.append([r, new_rel, lib, old, lib / coll["name"] / Path(new_rel).parent / old.name])
        leaving = {old for _, _, _, old, new in todo if old != new}
        for item in todo:                     # a copy that stands where another one goes steps aside first
            r, _, lib, old, new = item
            if old != new and new in leaving and exists_exact(old):
                item[3] = old.with_name(f".ftc-tmp-move-{r['id']}")
                safe_move(old, item[3], lib, lib)
                self.reg.update_id(r["id"], library_path=item[3].relative_to(lib).as_posix())      # still found after a power cut
        for r, new_rel, lib, old, new in todo:
            try:
                if exists_exact(old) and old != new:
                    self.make_room(cols[r["collection"]], r, new, old)
                    safe_move(old, new, lib, lib)
                self.reg.update_id(r["id"], library_path=new.relative_to(lib).as_posix())
            except Exception as e:      # noqa: BLE001
                self.reg.event("migrate_error", f"library copy of {new_rel}: {e}", "ERROR", r["collection"], r["id"])
        report = ["# migrate-register " + stamp, "", f"Backup: {bdir}", "", "Summary: " + json.dumps(summary), ""] + \
            ["- " + l for l in lines]
        atomic_write(self.state_dir / "logs" / f"{stamp} migrate-register.md", ("\n".join(report) + "\n").encode("utf-8"))
        self.reg.event("migrate_register", json.dumps(summary) + f", backup {bdir.name}")
        for c in cols:
            self.reg.set_state(f"identity_block:{c}", None)
        self.reg.set_state("next_scan", 0)
        return summary, lines, bdir

    def daily_report(self):
        today = datetime.date.today().isoformat()
        if self.reg.get_state("last_report") == today:
            return
        hh, mm = map(int, self.cfg["report_time"].split(":"))
        if now().time() < datetime.time(hh, mm):
            return
        since = (now() - datetime.timedelta(days=1)).isoformat(timespec="seconds")
        lines = [f"# DocWeb daily report {today}", "", f"DocWeb {VERSION}. Tools: "
                 + ", ".join(f"{k} {v}" for k, v in self.tools.items()) + ".", ""]
        lines += ["## Status by collection", "", "| Collection | Status | Files |", "|---|---|---|"]
        for c in self.collections():
            for st, n in sorted(self.reg.counts(c["name"]).items()):
                lines.append(f"| {c['name']} | {st} | {n} |")
        conv = self.reg.con.execute("SELECT COUNT(*) FROM events WHERE action='converted' AND ts>=?",
                                    (since,)).fetchone()[0]
        lines += ["", f"Converted in the last 24 hours: {conv}.", "", "## Needs attention", ""]
        probs = self.reg.con.execute(
            "SELECT collection, rel_path, status, last_error FROM files WHERE status IN"
            " ('failed','encrypted','corrupt','unsupported','too_large') ORDER BY collection, rel_path").fetchall()
        if not probs:
            lines.append("Nothing.")
        for p in probs:
            lines.append(f"- {p['collection']} / {p['rel_path']}: {p['status']}. {p['last_error'] or ''}")
        lines += ["", "## Warnings (latest 200)", ""]
        warn = self.reg.con.execute("SELECT collection, rel_path, warnings FROM files WHERE"
                                    " status='success_with_warnings' ORDER BY updated DESC LIMIT 200").fetchall()
        for w in warn:
            lines.append(f"- {w['collection']} / {w['rel_path']}: {', '.join(json.loads(w['warnings'] or '[]'))}")
        data = ("\n".join(lines) + "\n").encode("utf-8")
        if library_ready(self.cfg):
            write_support(Path(self.cfg["library_root"]) / "_Reports" / f"{today} DocWeb report.md", data, self.cfg["library_root"])
        write_support(self.state_dir / "logs" / f"{today} DocWeb report.md", data, self.state_dir)
        self.reg.set_state("last_report", today)

    def refresh_catalogs(self):
        self.step("Updating the lists")
        for c in self.collections():
            self.pulse()
            if c.get("library", True) and c["name"] not in (self.held or ()):
                write_catalog(self.cfg, self.reg, c)

    # ------------------------------------------------------------ main loops

    def scan_all(self):
        self.settle_libraries()
        for c in self.collections():
            if c["name"] in self.held:
                for source in c["sources"]:
                    self.record_scan(source, "Library unavailable")
                continue
            try:
                self._slice_due = time.monotonic() + self.READ_SLICE
                self.scan(c)
            except ScanStopped:
                return False
            except Exception as e:      # noqa: BLE001
                self.reg.event("scan_error", f"{c['name']}: {e}", "ERROR", c["name"])
                log.exception("scan failed for %s", c["name"])
                self.note_error(e, step="read the folders", collection=c["name"], next="tried again at the next scan")
        return True

    def run_once(self, only_new=False):
        self.replay_pending()
        run_id = self.reg.start_run("missing" if only_new else "run", {"collections": [c["name"] for c in self.collections()]})
        write_readme(self.cfg)
        self.scan_all()
        total = 0
        while True:
            n = self.process_batch(only_new=only_new)
            total += n
            if n == 0:
                break
        self.refresh_catalogs()
        self.reg.finish_run(run_id, {"processed": total})
        self.reg.set_state("last_cycle", iso())
        return total

    def read_all(self):
        """scan_all for the loop: waiting documents are converted in between."""
        # After each reading that a request ended, the next one gets longer before it can be ended too: 10 minutes, 20, 40
        # and so on. So it is finished some time, however many requests come. Only changed collections do not wait.
        self.reading, whole = True, True
        self._stop_from = time.monotonic() + (300 * 2 ** self._stops if self._stops else 0)
        try:
            whole = self.scan_all()
        finally:
            self.reading = False
        self._stops = min(self._stops + 1, 12) if whole is False else 0
        self.reg.set_state("next_scan", 0 if whole is False else time.time() + 60 * int(self.cfg["scan_minutes"]))

    # Types whose text got better in this version, and the version. Raise it only when old copies should be read again.
    READ_AGAIN = "1.15.0", (".docx", ".xlsx", ".xlsm", ".xls", ".pptx"), (".doc", ".ppt")

    def read_again(self):
        """Once after an update: queue the copies this version reads better, and types it could not read before.
        Copies made by hand or edited by a person are left alone. The old text stays in search until the new one is there."""
        version, better, new = self.READ_AGAIN
        if self.reg.get_state("read_again") == version:
            return
        marks = ",".join("?" * len(better)), ",".join("?" * len(new))
        rows = self.reg.con.execute(
            "SELECT id FROM files WHERE output_origin='ftc' AND status IN ('success','success_with_warnings')"
            f" AND processor!=? AND ext IN ({marks[0]}) OR status='unsupported' AND ext IN ({marks[1]})",
            (f"ftc {VERSION}", *better, *new)).fetchall()
        count = edited = 0
        for r in rows:
            self.pulse()
            row = self.reg.con.execute("SELECT * FROM files WHERE id=?", (r["id"],)).fetchone()
            coll = self.coll(row["collection"])
            if coll is None:
                continue
            old = row["status"] != "unsupported"
            try:
                if old and self.edited(row, coll):
                    edited += 1
                    continue
            except (OSError, UnsafePath) as e:          # looked at again before anything is written
                log.warning("text copy not checked yet: %s", e)
            if old:            # first, so that a stop in between loses nothing
                self.reg.set_state(f"again:{row['id']}", {"sha256": row["sha256"], "status": row["status"]})
            count += self.requeue(row, "queued", again=old)
        self.reg.set_state("read_again", version)
        if count or edited:
            self.reg.event("read_again", f"{count} documents are read once more, because DocWeb {VERSION} finds more in them"
                           + (f". {edited} with an edited text copy are left alone" if edited else ""))

    def loop(self):
        self.looping = True
        self.step("idle")          # what the last run was doing is over
        log.info("DocWeb %s worker started. Tools: %s", VERSION, self.tools)
        missing = ex.check_tools()
        if missing:
            log.error("Missing tools: %s", missing)
        for err in self.cfg.get("config_errors", []):
            self.reg.event("config_error", err, "ERROR")
            log.error("Collection refused: %s", err)
        write_readme(self.cfg)
        self.look_after_trial(first=True)
        self.unfinished()
        self.replay_pending()
        self.read_again()
        started = False
        while True:
            try:
                self.handle_commands()
                self.heartbeat()
                if not started and (os.environ.get("FTC_ADDRESS") or setup_dir()):
                    from .first_start import healthy
                    healthy()
                    started = True
                if not self.paused():
                    nxt = self.reg.get_state("next_scan", 0)
                    if time.time() >= nxt:
                        self.read_all()
                    changed = 0
                    while not self.paused():
                        n = self.process_batch()
                        changed += n
                        self.handle_commands()
                        if time.time() >= self.reg.get_state("next_scan", 0) and not self.paused():
                            self.read_all()
                            continue
                        if n == 0:
                            break
                    if changed or self.changed:
                        self.changed = 0
                        self.refresh_catalogs()
                    self.reg.set_state("last_cycle", iso())
                self.daily_report()
            except Exception as e:      # noqa: BLE001 - the loop must survive anything
                log.exception("worker loop error")
                self.note_error(e, step=self.phase, next="goes on after 20 seconds")
            self.step("idle")
            time.sleep(2 if self.trial and not self.trial.get("given_up") else 20)


def audit(cfg):
    """Dry run: what would happen, without writing anything anywhere."""
    reg_path = Path(cfg["state_dir"]) / "register" / "register.db"
    reg = Register(cfg["state_dir"], readonly=True) if reg_path.exists() else None
    w = Worker.__new__(Worker)
    w.cfg = cfg
    w.reg = reg
    report = []
    for c in Worker.collections(w):
        counts = {"new": 0, "changed": 0, "unchanged": 0, "existing_manual_copy": 0, "unsupported": 0}
        if reg is not None:
            bad = Worker.identity_mismatches(w, c)
            if bad:
                report.append(f"{c['name']}: {len(bad)} register entries do not match the configured folders."
                              " Run migrate-register (dry run) before anything else.")
                continue
        missing = [s_["path"] for s_ in c["sources"] if not (Path(cfg["shares_root"]) / s_["path"]).is_dir()]
        for m in missing:
            report.append(f"{c['name']}: folder not found ({m})")
        sources = [s_ for s_ in c["sources"] if s_["path"] not in missing]
        for full, rel, ext, s_ in Worker.walk(w, c, sources):
            if ext in UNSUPPORTED:
                counts["unsupported"] += 1
                continue
            row = reg.get(c["name"], rel) if reg else None
            st = full.stat()
            if row is None:
                beside = full.parent / (full.stem + OUT_SUFFIX)
                if beside.exists() and not is_ftc_file(beside):
                    counts["existing_manual_copy"] += 1
                else:
                    counts["new"] += 1
            elif row["size"] != st.st_size or row["mtime"] != st.st_mtime:
                counts["changed"] += 1
            else:
                counts["unchanged"] += 1
        report.append(f"{c['name']} ({len(c['sources'])} folders): " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    for m in cfg.get("config_errors", []) + cfg.get("config_notices", []):
        report.append(f"settings: {m}")
    return "\n".join(report)
