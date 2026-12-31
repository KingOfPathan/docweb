"""First start of an app installed from deploy/install.yaml: folders, settings and certificate are made here,
so nobody has to type commands on the NAS. Also keeps a copy of settings and databases when the version changes.
Runs for install-limited.yaml (FTC_ADDRESS), and after the setup page of install.yaml (FTC_SETUP). Files that exist are never overwritten."""
import datetime
import hashlib
import re
import ipaddress
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import yaml

from .common import VERSION, config_path, iso, load_config, setup_dir


def wanted(env=os.environ):
    """What the web page needs before it can start. In its container the certificate is in another place."""
    return [config_path(), config_path().parent.parent / "register/register.db", *(Path(env[k]) for k in ("FTC_TLS_CERT", "FTC_TLS_KEY") if env.get(k))]


def prepare(env=os.environ):
    state = config_path().parent.parent
    managed = bool(setup_dir())          # the setup page has made settings, users and certificate
    address = None
    if not managed:
        try:
            address = str(ipaddress.IPv4Address(env["FTC_ADDRESS"].strip()))
        except ValueError:
            raise SystemExit(f"FTC_ADDRESS must be the address of the NAS, for example 192.168.1.50, not {env['FTC_ADDRESS']!r}") from None
    for name, mode in (("config", 0o750), ("register", 0o750), ("logs", 0o750), ("control", 0o700), ("certs", 0o700)):
        (state / name).mkdir(parents=True, exist_ok=True)
        try:
            (state / name).chmod(mode)
        except OSError as e:      # some datasets keep their own permission lists
            print(f"The rights of {state / name} could not be set: {e}")
    if not config_path().exists():
        settings = {"company": env.get("FTC_COMPANY", ""), "smb_host": address, "shares_host_root": env.get("FTC_SHARES", "/mnt"),
                    "timezone": env.get("TZ", "UTC"), "collections": []}
        write(config_path(), yaml.safe_dump(settings, sort_keys=False, allow_unicode=True))
        print("Settings made:", config_path())
    crt, key = state / "certs/docweb.crt", state / "certs/docweb.key"
    name = address
    if managed:                          # used only when a person moved the old pair away
        name = load_config()["smb_host"]
    make_certificate(crt, key, f"IP:{name}" if is_ip(name) else f"DNS:{name}")
    check = subprocess.run(["openssl", "x509", "-in", str(crt), "-noout", "-ext", "subjectAltName",
                            "-checkend", str(30 * 86400)], capture_output=True, text=True)
    warnings = []
    if address and address not in re.findall(r"IP Address:([0-9.]+)", check.stdout):
        warnings.append(f"Certificate does not cover {address}.")
    if check.returncode:
        warnings.append("Certificate expires within 30 days, has expired or cannot be read.")
    if warnings:
        warnings.append("Keep both files and follow INSTALL A4 to renew the certificate.")
        print("WARNING:", *warnings, flush=True)
    write(config_path().with_name("certificate-warning.txt"), " ".join(warnings))
    if managed:
        from .setup import keep_users
        keep_users(state)                # so that the copy below holds the users of now
    keep_copy(state)


def is_ip(name):
    try:
        return bool(ipaddress.IPv4Address(name))
    except ValueError:
        return False


def make_certificate(crt, key, name):
    """A certificate that DocWeb signs itself, only if there is none. name: IP:<address> or DNS:<name>."""
    if crt.exists() and not key.exists():
        raise SystemExit("Certificate has no key. Keep the certificate and follow INSTALL A4.")
    if not (crt.exists() and key.exists()):
        for p in (crt, key):          # one without the other: the first start was cut off. Kept, in case a person put it there
            if p.exists():
                os.replace(p, p.with_name(f"{p.name}.{datetime.datetime.now():%Y%m%d-%H%M%S}.old"))
        new = [Path(str(p) + ".new") for p in (crt, key)]
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-days", "825", "-nodes", "-keyout", str(new[1]),
                        "-out", str(new[0]), "-subj", "/CN=docweb.local", "-addext", f"subjectAltName={name}"],
                       check=True, capture_output=True)
        new[1].chmod(0o600)
        os.replace(new[1], key)
        os.replace(new[0], crt)
        print("Certificate made:", crt)


def write(path, text, mode=None):
    tmp = path.with_name(path.name + ".new")
    tmp.unlink(missing_ok=True)          # left over from a cut off start. Never write through a link
    tmp.write_text(text, "utf-8")
    if mode:
        tmp.chmod(mode)
    os.replace(tmp, path)                # last, so an error always means that nothing changed


def keep_copy(state):
    """Settings and databases as the version before left them, in updates/<time>-<version>."""
    db = state / "register/register.db"
    if not db.exists():
        return
    con = sqlite3.connect(db, timeout=60)
    try:
        row = con.execute("SELECT value FROM state WHERE key='heartbeat'").fetchone()
    finally:
        con.close()
    old = json.loads(row[0]).get("version") if row else None
    attempt = config_path().with_name("upgrade.json")
    entry = json.loads(attempt.read_text("utf-8")) if attempt.exists() else {}
    if not old or old == VERSION:
        if entry.get("from") == VERSION and entry.get("result") in ("pending", "complete"):
            step(entry, "cancelled")
        return
    if entry.get("from") != old or entry.get("to") != VERSION or entry.get("result") not in ("pending", "complete"):
        name = f"{datetime.datetime.now():%Y%m%d-%H%M%S-%f}-{old}"
        number = lambda v: tuple(int(x) for x in v.split(".") if x.isdecimal())
        entry = {"action": "update" if number(VERSION) > number(old) else "undo",
                 "from": old, "to": VERSION, "backup": name}
        step(entry, "pending")
    target = state / "updates" / entry["backup"]
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    manifest = target / "inventory.json"
    if manifest.exists():
        if json.loads(manifest.read_text("utf-8")) != inventory(target, old):
            raise SystemExit(f"Backup changed: {target}")
    else:
        if entry["result"] != "pending":
            raise SystemExit(f"Missing inventory: {target}")
        for src in (config_path(), db, *(state / "register/search").glob("*.db"), state / "control/control.db"):
            dst = target / (src.name if src == config_path() else src.relative_to(state))
            if not src.exists() or dst.exists():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(".partial")
            if src == config_path():
                shutil.copy2(src, tmp)
            else:
                a, b = sqlite3.connect(src, timeout=60), sqlite3.connect(tmp)
                try:
                    a.backup(b)
                finally:
                    a.close()
                    b.close()
            os.replace(tmp, dst)
        write(manifest, json.dumps(inventory(target, old)))
    if entry["result"] == "pending":
        step(entry, "complete")
    print(f"Version changed from {old} to {VERSION}. Copy of settings and databases: {target}")


def inventory(folder, version):
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and (path.suffix in (".db", ".yaml")):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            files[path.relative_to(folder).as_posix()] = {"size": path.stat().st_size, "sha256": digest}
    return {"version": version, "files": files, "complete": True}


def step(entry, result):
    entry.update(time=iso(), result=result)
    write(config_path().with_name("upgrade.json"), json.dumps(entry))
    with open(config_path().with_name("updates.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def healthy():
    path = config_path().with_name("upgrade.json")
    if path.exists():
        entry = json.loads(path.read_text("utf-8"))
        if entry["to"] == VERSION and entry["result"] == "complete":
            step(entry, "healthy")


def restore_offline(name, version):
    """YAML recovery with both services stopped and only the state directory mounted."""
    state = config_path().parent.parent
    folder = state / "updates" / name
    if Path(name).name != name or name in ("", ".", "..") or folder.is_symlink():
        raise SystemExit("Choose a backup folder by name")
    print(f"Checking backup {folder} for {version}", flush=True)
    saved = json.loads((folder / "inventory.json").read_text("utf-8"))
    if saved != inventory(folder, version) or "register/register.db" not in saved["files"]:
        raise SystemExit(f"Incomplete or changed backup: {folder}")
    work = state / f"recovery-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}"
    work.mkdir(mode=0o700)
    for rel in saved["files"]:
        if rel.endswith(".db"):
            dst = work / "new" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / rel, dst)
    control = work / "new/control/control.db"
    if control.exists():
        con = sqlite3.connect(control)
        try:
            with con:
                con.execute("DELETE FROM sessions")
                con.execute("DELETE FROM commands WHERE status='pending'")
        finally:
            con.close()
    if control.exists():
        control.with_name("restored").touch()      # with the setup page, the live user database is elsewhere (setup.start)
    print(f"Restoring {folder}. Keeping current databases in {work}", flush=True)
    for part in ("register", "control"):
        if (state / part).exists():
            (state / part).rename(work / part)
        if (work / "new" / part).exists():
            (work / "new" / part).rename(state / part)
