#!/usr/bin/env python3
"""Updates an installed DocWeb to the version in this package, and takes updates back.

    python3 deploy/update.py --data /mnt/tank/apps/docweb                update to the version of this package
    python3 /mnt/tank/apps/docweb/updates/update.py undo                 back to the version before
    python3 /mnt/tank/apps/docweb/updates/update.py undo --to 1.8.0      back to an earlier version
    python3 /mnt/tank/apps/docweb/updates/update.py history              what was done so far

Runs on the NAS as root. deploy/send.cmd on a Windows PC does all of it over SSH.
An update that does not start properly is taken back by itself. Settings and databases are copied to
<DocWeb folder>/updates first. Documents and text copies are not touched, and no old version is removed.
Python standard library only.
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
BOTH = ("docweb-worker", "docweb-web")
IMAGE = re.compile(r"^(\s*image:\s*[\"']?docweb:)([0-9][\w.-]*)", re.M)
LABEL = "docweb.package"
# asked inside the containers, so no password, port or certificate is needed
WORKER = "import json; from ftc.common import load_config; from ftc.health import worker_health; print(json.dumps(worker_health(load_config())))"
WEB = "import os, socket; socket.create_connection(('127.0.0.1', int(os.environ.get('FTC_PORT', '8095'))), 5).close()"
SETTINGS = "from ftc.common import VERSION, load_config; load_config(); print(VERSION)"


class Stop(Exception):
    """A reason to stop, in words for the person at the keyboard."""


def say(text):
    try:
        print(text, flush=True)
    except OSError:      # the SSH connection is gone. Finish the work anyway
        pass


def run(*cmd, check=True, show=False):
    try:
        r = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace", timeout=3600,
                           stdin=subprocess.DEVNULL, **({} if show else {"capture_output": True}))
    except FileNotFoundError:
        raise Stop(f"{cmd[0]} was not found. Run this on the machine where DocWeb is installed.") from None
    except subprocess.TimeoutExpired:
        raise Stop(f"{' '.join(cmd[:3])} did not finish within an hour") from None
    if check and r.returncode:
        raise Stop(f"{' '.join(cmd[:3])} failed. {((r.stderr or '') + (r.stdout or '')).strip()[-600:]}")
    return r


def number(version):
    """Sorts versions. A test version such as 1.13.0-rc1 comes before 1.13.0."""
    release, _, test = version.partition("-")
    parts = lambda text: [int(x) for x in re.findall(r"\d+", text)]
    return (*parts(release), *([-1, *parts(test)] if test else [0]))


def inventory(folder, version):
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and (path.suffix in (".db", ".yaml")):
            with path.open("rb") as stream:
                checksum = hashlib.sha256()
                for block in iter(lambda: stream.read(1 << 20), b""):
                    checksum.update(block)
                digest = checksum.hexdigest()
            files[path.relative_to(folder).as_posix()] = {"size": path.stat().st_size, "sha256": digest}
    return {"version": version, "files": files, "complete": True}


def verify(folder, version):
    try:
        saved = json.loads((folder / "inventory.json").read_text("utf-8"))
        if saved == inventory(folder, version) and "register/register.db" in saved["files"]:
            say(f"Verified backup {folder} for {version}")
            return
    except (OSError, ValueError):
        pass
    raise Stop(f"Incomplete or changed backup for {version}: {folder}")


def stop_both():
    say("Stopping both containers before copying databases")
    run("docker", "stop", *BOTH)
    for name in BOTH:
        result = run("docker", "inspect", "-f", "{{json .}}", name)
        try:
            stopped = json.loads(result.stdout)["State"]["Running"] is False
        except (TypeError, ValueError, KeyError):
            stopped = False
        if not stopped:
            raise Stop(f"Cannot confirm {name} stopped. No databases will be restored.")


class Install:
    def __init__(self, data, wait):
        self.data, self.wait = Path(data), wait
        self.compose = self.data / "config" / "compose.yaml"
        self.log = self.data / "config" / "updates.jsonl"      # in config, so the web page can show it
        self.updates = self.data / "updates"
        if not self.compose.is_file():
            raise Stop(f"{self.compose} was not found. Give the DocWeb folder with --data.")

    def version(self):
        found = {v for _, v in IMAGE.findall(self.compose.read_text("utf-8"))}
        if len(found) != 1:
            raise Stop(f"{self.compose} must name one version in its image lines, found: {', '.join(sorted(found)) or 'none'}")
        return found.pop()

    # what was done

    def history(self):
        try:
            return [json.loads(x) for x in self.log.read_text("utf-8").splitlines() if x.strip()]
        except FileNotFoundError:
            return []

    def record(self, **entry):
        entry = {"time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def earlier(self):
        """[(version, backup made when it was left)], the latest last."""
        stack = []
        for e in self.history():
            if e["result"] != "ok":
                continue
            if e["action"] == "update":
                stack.append((e["from"], e["backup"]))
            else:
                while stack and stack.pop()[0] != e["to"]:
                    pass
        return stack

    # databases

    def databases(self, root=None):
        root = Path(root or self.data)
        return {p.relative_to(root).as_posix(): p for p in
                [root / "register/register.db", *sorted((root / "register/search").glob("*.db")), root / "control/control.db"]
                if p.is_file()}

    def backup(self, version):
        need = sum(p.stat().st_size for p in self.databases().values())
        if shutil.disk_usage(self.data).free < 2 * need + 50_000_000:
            raise Stop(f"Not enough free space for a copy of the databases ({need // 1_000_000} MB)")
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        target = self.updates / f"{stamp}-{version}"
        target.mkdir(mode=0o700)
        for name in ("compose.yaml", "ftc.yaml"):
            if (self.data / "config" / name).is_file():
                shutil.copy2(self.data / "config" / name, target / name)
        for rel, path in self.databases().items():
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            copy(path, target / rel)
        (target / "inventory.json").write_text(json.dumps(inventory(target, version)), "utf-8")
        verify(target, version)
        return target

    def restore(self, backup, version):
        verify(backup, version)
        say(f"Restoring {backup}. Review user access before reopening the service.")
        old = self.databases(backup)
        for rel, path in self.databases().items():
            if rel not in old:      # made by the newer version
                path.rename(path.with_name(path.name + datetime.datetime.now().strftime(".%Y%m%d-%H%M%S.unused")))
        for rel, path in old.items():
            dst = self.data / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            copy(path, dst)
            if rel == "control/control.db":
                con = sqlite3.connect(dst)
                try:
                    with con:
                        con.execute("DELETE FROM sessions")
                        con.execute("DELETE FROM commands WHERE status='pending'")
                finally:
                    con.close()

    def format_changed(self, backup):
        present, old = self.databases(), self.databases(backup)
        return any(schema(present[rel]) != schema(old[rel]) for rel in present.keys() & old.keys())

    # containers

    def check_running(self, version, undo=False):
        """The running app must be the one that compose.yaml describes, or an update would lose the difference.
        An undo also works when the containers are gone or run something else."""
        # Compose resolves YAML aliases, short and long syntax and relative paths.
        config = run("docker", "compose", "-f", str(self.compose), "config", "--format", "json")
        services = json.loads(config.stdout)["services"]
        for name in BOTH:
            r = run("docker", "inspect", "-f", "{{json .}}", name, check=False)
            if r.returncode and undo:
                continue
            if r.returncode:
                raise Stop(f"The container {name} was not found. Start DocWeb first.")
            c = json.loads(r.stdout)
            if c["Config"]["Image"] != f"docweb:{version}" and not undo:
                raise Stop(f"{name} runs {c['Config']['Image']}, but compose.yaml says docweb:{version}. Update the app from compose.yaml first.")
            service = services.get(name.removeprefix("docweb-"))
            if not service or service.get("container_name") != name:
                raise Stop(f"Check the service for {name} in compose.yaml before updating.")
            expected = {(os.path.normpath(m["source"]), os.path.normpath(m["target"]), not m.get("read_only", False))
                        for m in service.get("volumes", []) if m["type"] == "bind"}
            running = {(os.path.normpath(m["Source"]), os.path.normpath(m["Destination"]), m.get("RW"))
                       for m in c.get("Mounts", []) if m["Type"] == "bind"}
            if running != expected:
                src, dst, _ = next(iter((running - expected) or (expected - running)))
                raise Stop(f"{name}: the mount or read-only setting for {src} at {dst} differs from compose.yaml. "
                           "Match the folders and permissions before updating.")

    def start(self, version):
        text = IMAGE.sub(lambda m: m[1] + version, self.compose.read_text("utf-8"))
        tmp = self.compose.with_name("compose.yaml.tmp")
        tmp.write_text(text, "utf-8")
        shutil.copymode(self.compose, tmp)
        os.replace(tmp, self.compose)
        if shutil.which("midclt"):
            run("midclt", "call", "-j", "app.update", "docweb", json.dumps({"custom_compose_config_string": text}))
        else:
            run("docker", "compose", "-f", str(self.compose), "up", "-d")

    def healthy(self, version, since):
        """Waits until both containers run this version and work. The worker must have reported after the change."""
        why = ""
        while True:
            why = self.trouble(version, since)
            if not why:
                return
            if time.time() - since > self.wait:
                raise Stop(f"Version {version} did not start properly within {self.wait} seconds: {why}")
            time.sleep(min(5, self.wait / 5))

    def trouble(self, version, since):
        for name in BOTH:
            r = run("docker", "inspect", "-f", "{{json .}}", name, check=False)
            c = json.loads(r.stdout) if not r.returncode else None
            if not c or not c["State"]["Running"] or c["State"].get("Restarting") or c["Config"]["Image"] != f"docweb:{version}":
                log = run("docker", "logs", "--tail", "5", name, check=False)
                return f"{name} is not running. {(log.stdout + log.stderr).strip()[-400:]}"
        r = run("docker", "exec", "docweb-worker", "python3", "-c", WORKER, check=False)
        try:
            h = json.loads(r.stdout)
        except ValueError:
            return "the worker gives no state. " + r.stderr.strip()[-400:]
        if h["status"] not in ("ok", "paused", "attention") or h["version"] != version or h["heartbeat_age_s"] > time.time() - since + 1:
            return f"the worker has not reported yet ({h['status']})"
        if run("docker", "exec", "docweb-web", "python3", "-c", WEB, check=False).returncode:
            return "the web page does not answer"
        return ""

    def change(self, action, old, new, restore=None):
        """Changes the version. If the new one does not work, everything is put back as it was."""
        stop_both()
        try:
            safe = self.backup(old)
        except (Exception, KeyboardInterrupt):
            self.start(old)
            raise
        entry = {"action": action, "from": old, "to": new, "backup": safe.name}
        try:
            say(f"Changing from {old} to {new}. The web page is away for a moment")
            since = time.time()
            if restore:
                self.restore(restore, new)
            self.start(new)
            self.healthy(new, since)
        except (Exception, KeyboardInterrupt) as e:      # noqa: BLE001 - whatever went wrong, go back
            why = str(e) or type(e).__name__
            say(f"{why}\nGoing back to {old}")
            try:
                since = time.time()
                stop_both()
                if restore or self.format_changed(safe):
                    self.restore(safe, old)
                self.start(old)
                self.healthy(old, since)
            except (Exception, KeyboardInterrupt) as e2:      # noqa: BLE001
                self.record(**entry, result="failed", note=f"{why} Going back failed too: {e2}"[:1000])
                raise Stop(f"Going back failed too: {e2}\nThe settings and databases from before are in {safe}. "
                           "See docs/TECHNICAL.md, section 13.") from None
            self.record(**entry, result="taken back", note=why[:1000])
            raise Stop(f"DocWeb runs {old} again, as before.") from None
        self.record(**entry, result="ok")


def copy(src, dst):
    a, b = sqlite3.connect(src, timeout=60), sqlite3.connect(dst, timeout=60)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def schema(db):
    con = sqlite3.connect(db, timeout=60)
    try:
        return (con.execute("PRAGMA user_version").fetchone()[0],
                sorted(con.execute("SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()))
    finally:
        con.close()


def check_package(root):
    """(version, checksum of the whole package). Stops if a file is missing, changed or added."""
    listing = root / "MANIFEST.sha256"
    if not listing.is_file():
        raise Stop(f"{root} is not a complete DocWeb package")
    want = {x[66:]: x[:64] for x in listing.read_text("utf-8").splitlines()}      # sha256sum on Windows writes " *", not two spaces
    have = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*")
            if p.is_file() and p != listing and "__pycache__" not in p.parts and ".git" not in p.parts}
    wrong = sorted(k for k in want.keys() | have.keys() if want.get(k) != have.get(k))
    if wrong:
        raise Stop(f"The package is damaged or was changed: {', '.join(wrong[:5])}. Send it again.")
    version = re.search(r'^VERSION = "([\w.-]+)"', (root / "ftc/common.py").read_text("utf-8"), re.M)[1]
    return version, hashlib.sha256(listing.read_bytes()).hexdigest()


def update(i):
    new, digest = check_package(PACKAGE)
    old = i.version()
    if new == old:
        raise Stop(f"DocWeb {old} is installed already.")
    if number(new) < number(old):
        raise Stop(f"This package is {new}, older than the installed {old}. To go back, use undo.")
    i.check_running(old)
    r = run("docker", "image", "inspect", "-f", f'{{{{index .Config.Labels "{LABEL}"}}}}', f"docweb:{new}", check=False)
    if r.returncode:
        say(f"Building DocWeb {new}. This needs the internet and takes some minutes. Version {old} keeps running")
        if run("docker", "build", "-t", f"docweb:{new}", "--label", f"{LABEL}={digest}", "--no-cache", str(PACKAGE), check=False, show=True).returncode:
            raise Stop(f"Building failed, see above. Nothing was changed, DocWeb still runs {old}.")
    elif r.stdout.strip() != digest:
        raise Stop(f"Another DocWeb {new} is on this machine already. A changed package needs a new version number.")
    r = run("docker", "run", "--rm", "--network", "none", "-v", f"{i.data}/config:/state/config:ro", f"docweb:{new}", "python3", "-c", SETTINGS, check=False)
    if r.stdout.strip() != new:
        raise Stop(f"Version {new} cannot read your settings. Nothing was changed. {r.stderr.strip()[-600:]}")
    i.change("update", old, new)
    tool = i.updates / "update.py"
    shutil.copyfile(__file__, str(tool) + ".tmp")
    os.replace(str(tool) + ".tmp", tool)
    say(f"DocWeb {new} is running. To go back to {old}: python3 {tool} undo")


def undo(i, to, data):
    now, stack = i.version(), i.earlier()
    found = next((x for x in reversed(stack) if x[0] == (to or x[0])), None)
    if not found:
        raise Stop(f"There is no update{' from ' + to if to else ''} to take back." + (
            " You can go back to: " + ", ".join(dict.fromkeys(v for v, _ in reversed(stack))) if stack else ""))
    version, backup = found[0], i.updates / found[1]
    verify(backup, version)
    i.check_running(now, undo=True)
    if run("docker", "image", "inspect", f"docweb:{version}", check=False).returncode:
        raise Stop(f"The image docweb:{version} is not on this machine any more. Build it again from its package first.")
    if i.format_changed(backup):
        say(f"The databases changed their format since {version}. Going back means using the copy from {found[1][:8]}.\n"
            "Changes to users and passwords since then are lost, and a user removed since then is back. Documents, text copies and folders stay.\n"
            f"The present databases are kept in {i.updates}.")
        if not data:
            try:
                data = input("Use the older databases? Type yes: ").strip().lower() == "yes"
            except EOFError:
                data = False
        if not data:
            raise Stop("Nothing was changed.")
    else:
        backup = None
    i.change("undo", now, version, backup)
    say(f"DocWeb {version} is running again.")


def main():
    p = argparse.ArgumentParser(description="Update DocWeb, or take an update back.")
    p.add_argument("action", nargs="?", choices=("update", "undo", "history"), default="update")
    own = Path(__file__).resolve().parent
    p.add_argument("--data", default=str(own.parent) if own.name == "updates" else None, help="the DocWeb folder, for example /mnt/tank/apps/docweb")
    p.add_argument("--to", help="with undo: the version to go back to")
    p.add_argument("--old-databases", action="store_true", help="with undo: do not ask before using the older databases")
    p.add_argument("--wait", type=int, default=300, help="seconds a new version has to start (300)")
    a = p.parse_args()
    if not a.data:
        p.error("give the DocWeb folder with --data")
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)      # a lost SSH connection must not stop the work half way
    try:
        i = Install(a.data, a.wait)
        if a.action == "history":
            for e in i.history():
                say(f"{e['time'][:16].replace('T', ' ')}  {e['action']:6}  {e['from']} to {e['to']}: {e['result']}. {e.get('note', '')}".rstrip())
            say(f"Installed: {i.version()}")
            return 0
        i.updates.mkdir(mode=0o700, exist_ok=True)
        with open(i.updates / "lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop("Another update is running.") from None
            undo(i, a.to, a.old_databases) if a.action == "undo" else update(i)
        return 0
    except Stop as e:
        say(str(e))
        return 1
    except (OSError, sqlite3.Error) as e:      # only before or after the change itself, which looks after its own errors
        say(f"Stopped: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
