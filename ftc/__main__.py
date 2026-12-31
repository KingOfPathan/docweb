"""Command line: python3 -m ftc <command>

  worker                      run continuously (the container's default)
  run                         one incremental pass, then exit
  missing                     one pass that only creates copies where none exists
  audit                       dry run: report what would be done, write nothing
  validate [--deep]           check every copy against the register and its source, list findings (changes no copy)
  repair-metadata [--confirm] rewrite stale location headers of ftc copies, no extraction (dry run without --confirm)
  allow-retire "COLLECTION"   release a held mass retirement once, after checking the folder
  migrate-register [--confirm] match every register entry to the configured folders by its recorded source
                              path: re-key, restore wrongly retired entries, detach unmatched (dry run first)
  health                      exit 0 if the worker heartbeat is recent, 1 otherwise (Docker health check)
  check-db                    SQLite integrity check of the register, search and control databases
  reprocess PATH [PATH ...]   regenerate named sources (collection/relative path), --include-manual to replace hand-made copies
  rebuild --confirm           regenerate every copy ftc made
  search "query" [--collection NAME]
  pause | resume | status
  adduser NAME --role admin                         new user or new password (asks for it, ends old sessions)
  adduser NAME --role viewer --collections "A,B"    a reader. "*" stands for all collections, also later ones
  disable-user NAME | enable-user NAME              stop a user at once, or allow them again
"""
import argparse
import getpass
import json
import os
import sys
import sqlite3

from .common import config_path, load_config, log, read_place, setup_dir, setup_logging, stop_cleanly
from .register import Register, SearchIndex, control_db, make_snippet


def main(argv=None):
    p = argparse.ArgumentParser(prog="ftc", description="Full Text Converter")
    p.add_argument("command")
    p.add_argument("args", nargs="*")
    p.add_argument("--confirm", action="store_true")
    p.add_argument("--include-manual", action="store_true")
    p.add_argument("--deep", action="store_true")
    p.add_argument("--collection")
    p.add_argument("--role", default="viewer", choices=("admin", "viewer"))
    p.add_argument("--collections")
    a = p.parse_args(argv)
    if setup_dir() and a.command == "worker":
        stop_cleanly()
        from .setup import start
        start()
    elif setup_dir() and not read_place():
        print("DocWeb is not set up yet. Open its web page.")
        return 0 if a.command == "health" else 1
    elif setup_dir() and not config_path().is_file():
        print(f"The settings folder {read_place()} is not there. Is its pool unlocked?")
        return 1
    if a.command == "worker" and (os.environ.get("FTC_ADDRESS") or setup_dir()):
        from .first_start import prepare
        prepare()
    cfg = load_config()
    setup_logging(cfg["state_dir"])
    cmd = a.command

    if cmd == "health":
        from .health import worker_health
        h = worker_health(cfg)
        print(json.dumps(h))
        return 0 if h["status"] in ("ok", "paused") else 1
    if cmd == "check-db":
        from .health import check_databases
        res = check_databases(cfg)
        for k, v in res.items():
            print(f"{k}: {v}")
        return 0 if all(v == "ok" for v in res.values()) else 1
    if cmd == "audit":
        from .worker import audit
        print(audit(cfg))
        return 0
    if cmd == "search":
        failed = False
        q = " ".join(a.args)
        for c in cfg["collections"]:
            if a.collection and c["name"] != a.collection:
                continue
            try:
                hits = SearchIndex(cfg["state_dir"], c["slug"], readonly=True).search(q, 20)
            except (sqlite3.Error, OSError):
                print(f"Search index unavailable for {c['name']}", file=sys.stderr)
                failed = True
                continue
            for r in hits:
                page = f" p.{r['page']}" if r["page"] else ""
                print(f"{c['name']}/{r['rel_path']}{page}: {make_snippet(r['original'], q)}")
        return int(failed)
    if cmd == "adduser":
        from .web import hash_password
        name = a.args[0].strip() if a.args else ""
        if not name:
            print('Give the user a name: adduser NAME --role viewer --collections "A,B"')
            return 1
        known = [c["name"] for c in cfg["collections"]]
        if a.collections is None and a.role != "admin":
            print(f"Say what {name} may read: --collections \"A,B\", or --collections \"*\" for everything. There are: {', '.join(known)}.")
            return 1
        a.collections = a.collections or "*"
        unknown = [x.strip() for x in a.collections.split(",") if a.collections != "*" and x.strip() not in known]
        if unknown:
            print(f"Not a collection: {', '.join(unknown)}. There are: {', '.join(known)}.")
            return 1
        pw = getpass.getpass("Password: ")
        if len(pw) < 10 or pw != getpass.getpass("Repeat: "):
            print("Passwords must match and be at least 10 characters.")
            return 1
        con = control_db(cfg["state_dir"])
        con.execute("INSERT OR REPLACE INTO users (username, pw_hash, role, collections, created) VALUES (?,?,?,?,datetime('now'))",
                    (name, hash_password(pw), a.role, a.collections))
        con.execute("DELETE FROM sessions WHERE username=?", (name,))      # whoever knew the old password is signed out
        con.commit()
        print(f"User {name} saved with role {a.role}.")
        return 0
    if cmd in ("disable-user", "enable-user"):
        con, name = control_db(cfg["state_dir"]), " ".join(a.args)
        n = con.execute("UPDATE users SET disabled=? WHERE username=?", (int(cmd == "disable-user"), name)).rowcount
        if n and cmd == "disable-user":
            con.execute("DELETE FROM sessions WHERE username=?", (name,))
        con.commit()
        print(f"User {name} {'disabled' if cmd == 'disable-user' else 'enabled'}." if n else f"There is no user {name}. Capitals count.")
        return 0 if n else 1

    from .worker import Worker
    w = Worker(cfg)
    if cmd == "worker":
        stop_cleanly()
        try:
            w.loop()
        finally:
            log.info("DocWeb worker stopped")      # missing in the log: it was killed, or the power went
    elif cmd == "run":
        print(f"{w.run_once()} files processed")
    elif cmd == "missing":
        print(f"{w.run_once(only_new=True)} files processed")
    elif cmd == "validate":
        summary, findings = w.validate(deep=a.deep)
        for f in findings:
            print(f"[{f['origin']}] {f['collection']}/{f['path']}")
            for i in f["issues"]:
                print(f"    - {i}")
        print(summary)
        return 0 if not findings else 3
    elif cmd == "repair-metadata":
        for r, what in w.repair_metadata(confirm=a.confirm):
            print(f"{r['collection']}/{r['rel_path']}: {what}")
        if not a.confirm:
            print("Dry run. Take a ZFS snapshot, then add --confirm to apply.")
    elif cmd == "migrate-register":
        summary, lines, backup = w.migrate_register(confirm=a.confirm)
        for l in lines:
            print(l)
        print("Summary:", json.dumps(summary))
        if not a.confirm:
            print("Dry run, nothing changed. Pause the worker, take a ZFS snapshot, then add --confirm.")
        else:
            print(f"Done. Register backup: {backup}")
    elif cmd == "allow-retire":
        name = " ".join(a.args)
        if not w.coll(name):
            print(f"unknown collection: {name}")
            return 1
        w.reg.set_state(f"retire_allow:{name}", True)
        w.reg.event("command", f"allow_retire {name} (command line)")
        print(f"Retirement allowed once for {name}. It happens at the next scan.")
    elif cmd == "pause":
        w.reg.set_state("paused", True)
        print("paused")
    elif cmd == "resume":
        w.reg.set_state("paused", False)
        print("resumed")
    elif cmd == "status":
        print(json.dumps({"counts": w.reg.counts(), "heartbeat": w.reg.get_state("heartbeat")}, indent=2))
    elif cmd == "reprocess":
        state = "queued_force" if a.include_manual else "queued"
        for path in a.args:
            coll, _, rel = path.partition("/")
            row = w.reg.get(coll, rel)
            if not row:
                print(f"not in register: {path}")
                continue
            print(f"queued: {path}" if w.requeue(row, state) else f"deleted, detached or excluded, left alone: {path}")
        w.run_once()
    elif cmd == "rebuild":
        if not a.confirm:
            print("rebuild regenerates every copy ftc made. Take a ZFS snapshot, then add --confirm.")
            return 1
        n = w.reg.con.execute("UPDATE files SET status='queued', attempts=0 WHERE output_origin='ftc'"
                                 " AND status NOT IN ('orphan','detached')").rowcount
        w.reg.con.commit()
        w.reg.event("rebuild", f"{n} files queued")
        print(f"{n} queued, {w.run_once()} processed")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
