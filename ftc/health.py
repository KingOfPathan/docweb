"""Health and database checks. Used by the Docker health checks, the /healthz page and check-db."""
import datetime
import sqlite3
from pathlib import Path

from .common import setup_dir
from .register import Register


def _age(ts):
    if not ts:
        return None
    try:
        t = datetime.datetime.fromisoformat(ts)
    except ValueError:
        return None
    return int((datetime.datetime.now().astimezone() - t).total_seconds())


def overdue(cfg, reg):
    limit = 180 * int(cfg["scan_minutes"])
    progress = reg.get_state("progress") or {}
    reads = progress.get("reading") and (_age(progress.get("moved")) or 0) < 600      # a big collection is being read, and it gets on
    paths = {src["path"] for coll in cfg["collections"] for src in coll["sources"]}
    for path in sorted(paths):
        if any(path.casefold().startswith(other.casefold() + "/") for other in paths):
            continue
        info = reg.get_state("scan:" + path) or {}
        age = _age(info.get("complete") or info.get("since") or reg.get_state("monitor_since"))
        if reads and info.get("error") in (None, "Scan interrupted"):
            continue
        if age is not None and age > limit:
            yield path, info


def worker_health(cfg):
    """Minimal status without document names or counts, safe to show without login."""
    path = Path(cfg["state_dir"]) / "register" / "register.db"
    if not path.exists():
        return {"status": "no_register"}
    try:
        reg = Register(cfg["state_dir"], readonly=True)
        hb = dict(reg.get_state("heartbeat") or {})
        late = any(overdue(cfg, reg))
        reg.con.close()
    except (sqlite3.Error, ValueError, TypeError, AttributeError) as e:      # also a register that opens and holds nonsense
        return {"status": "register_error", "error": type(e).__name__}
    age = _age(hb.get("ts"))
    limit = int(cfg.get("health_max_age_minutes", 15)) * 60
    if age is None or age > limit:
        status = "stale"
    elif late or hb.get("retire_holds") or hb.get("config_errors") or hb.get("identity_blocks"):
        status = "attention"
    elif hb.get("paused"):
        status = "paused"
    else:
        status = "ok"
    return {"status": status, "heartbeat_age_s": age, "last_cycle_age_s": _age(hb.get("last_cycle")),
            "paused": bool(hb.get("paused")), "version": hb.get("version")}


def check_databases(cfg):
    state = Path(cfg["state_dir"])
    dbs = [state / "register" / "register.db", (setup_dir() or state) / "control" / "control.db"]
    dbs += sorted((state / "register" / "search").glob("*.db"))
    out = {}
    for db in dbs:
        if not db.exists():
            out[str(db)] = "missing"
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
            r = con.execute("PRAGMA integrity_check").fetchone()[0]
            con.close()
            out[str(db)] = "ok" if r == "ok" else r
        except sqlite3.Error as e:
            out[str(db)] = f"error: {e}"
    return out
