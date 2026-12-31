"""Setup inside DocWeb, for an install.yaml that was pasted without any edit (FTC_SETUP is set).

/mnt of the NAS is at /host, for the web page read only. The web page asks, the worker checks again and writes.
They talk through the Docker volume at FTC_SETUP. It holds only place.json (where the settings folder is), the live
user database and the certificate of the first start. TrueNAS removes that volume with the app, so the worker keeps a copy
of the user database in the settings folder. Paths in answers and messages are those of the NAS, /mnt/<pool>/..."""
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import ssl
import threading
import time
import urllib.parse
from html import escape as E
from pathlib import Path
from zoneinfo import available_timezones

import yaml

from .common import (LIBRARY_MARK, SKIP_DIRS, config_path, host_path, host_root, is_text, load_config, on_mount,
                     read_place, setup_dir)

SYSTEM = {"ix-applications", "ix-apps", "lost+found"}
FIELDS = ("shares", "state", "library", "address", "company", "timezone", "username")
CERTS = ("docweb.crt", "docweb.key")
UNFINISHED = ".docweb-setup"       # in the settings folder while it is being made. A setup that was cut off can be done again


# ------------------------------------------------------------------ checks, used by the page and again by the worker

def folder(raw, what, make=False):
    """A folder of the NAS as (path on the NAS, path here). Raises ValueError with words for a person."""
    text = str(raw or "").strip().rstrip("/")
    if not text.startswith("/mnt/"):
        raise ValueError(f"{what}: the path must start with /mnt/ and the name of a pool, for example /mnt/tank.")
    parts = text[5:].split("/")
    if not is_text(text) or any(x in ("", ".", "..") or not x.isprintable() for x in parts):
        raise ValueError(f"{what}: this is not a folder path: {text}")
    if any(x.startswith(".") or x in SKIP_DIRS or x in SYSTEM for x in parts):
        raise ValueError(f"{what}: hidden folders and folders of the system cannot be used: {text}")
    here = found = host_root().joinpath(*parts)
    while not os.path.lexists(found):
        found = found.parent
    rel = found.relative_to(host_root())
    if os.path.realpath(found) != os.path.join(os.path.realpath(host_root()), *rel.parts):
        raise ValueError(f"{what}: links cannot be used: {text}")
    if not found.is_dir():
        raise ValueError(f"{what}: this is a file, not a folder: /mnt/{rel.as_posix()}")
    if not on_mount(found, host_root()):
        raise ValueError(f"{what}: there is no pool {parts[0]} on this NAS, or it is locked.")
    if found != here and not make:
        raise ValueError(f"{what}: this folder was not found: {text}")
    return text, here


def inside(a, b):
    return (a.casefold() + "/").startswith(b.casefold() + "/")


def settings_in(here):
    return (here / "config/ftc.yaml").is_file() and not (here / UNFINISHED).exists()


def check(f):
    """Clean answers of the form, or ValueError."""
    out = {"shares": folder(f.get("shares"), "Folder with your shares")[0]}
    pool = "/".join(out["shares"].split("/")[:3])
    if f.get("use"):
        out["use"], here = folder(f["use"], "Settings")
        if not settings_in(here):
            raise ValueError(f"No settings of DocWeb were found in {out['use']}.")
        state = out["use"]
    else:
        state, here = folder(f.get("state") or pool + "/apps/docweb", "Settings and database", make=True)
        if settings_in(here):
            raise ValueError(f"{state} already holds settings of DocWeb. To use them again, choose this folder under Settings and database.")
        if here.exists() and any(here.iterdir()) and not (here / UNFINISHED).exists():
            raise ValueError(f"Settings and database: {state} is not empty. Take a new folder, for example {state}/docweb.")
        out["state"] = state
    out["library"], _ = folder(f.get("library") or pool + "/TextLibrary", "Text Library", make=True)
    if inside(out["library"], state) or inside(state, out["library"]):
        raise ValueError("The Text Library and the settings need two separate folders.")
    for name, at in (("settings", state), ("Text Library", out["library"])):
        if inside(out["shares"], at):
            raise ValueError(f"The folder with your shares cannot lie inside the folder for the {name}.")
    if f.get("use"):
        return out
    out["address"] = str(f.get("address") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", out["address"]):
        raise ValueError("Address of the NAS: type its IP address or name, for example 192.168.1.50.")
    out["company"] = " ".join(str(f.get("company") or "").split())
    if len(out["company"]) > 60 or not out["company"].isprintable():
        raise ValueError("Company name: at most 60 characters.")
    out["timezone"] = f.get("timezone") or "UTC"
    if out["timezone"] not in available_timezones():
        raise ValueError("Time zone: choose one from the list.")
    out["username"] = str(f.get("username") or "").strip()
    if not out["username"] or len(out["username"]) > 100 or not out["username"].isprintable():
        raise ValueError("Type a user name for the administrator.")
    return out


def earlier(seconds=3.0):
    """Settings folders of DocWeb up to three folders below a pool, for a reinstall.
    ponytail: stops after a time limit. A place further inside can be typed as the settings folder."""
    end, found, todo = time.monotonic() + seconds, [], [(host_root(), 0)]
    while todo and time.monotonic() < end:
        at, depth = todo.pop(0)
        if depth and settings_in(at):
            found.append("/mnt/" + at.relative_to(host_root()).as_posix())
            continue
        if depth < 4:
            todo += [(at / d, depth + 1) for d in folders(at)]
    return found


def folders(at):
    try:
        with os.scandir(at) as it:
            return sorted((e.name for e in it if e.is_dir(follow_symlinks=False) and is_text(e.name) and not e.name.startswith(".")
                           and e.name not in SYSTEM and e.name not in SKIP_DIRS), key=str.casefold)
    except OSError:
        return []


# ------------------------------------------------------------------ worker

def write(path, text):
    from .first_start import write as put
    put(path, text, 0o600)


def copy_db(src, dst, fresh=False):
    """Copy a control database over another one, whole or not at all. fresh: everybody signs in again."""
    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = dst.with_name(dst.name + ".new")
    tmp.unlink(missing_ok=True)            # left over from a cut off copy
    a, b = sqlite3.connect(f"{src.absolute().as_uri()}?mode=ro", uri=True, timeout=60), sqlite3.connect(":memory:")
    try:
        a.backup(b)
        if fresh:
            with b:
                b.execute("DELETE FROM sessions")
                b.execute("DELETE FROM commands WHERE status='pending'")
        c = sqlite3.connect(tmp, timeout=60)
        try:
            b.backup(c)
        finally:
            c.close()
        tmp.chmod(0o600)
        os.replace(tmp, dst)
    finally:
        a.close()
        b.close()


def keep_users(state):
    """The live user database is on the Docker volume. Its copy in the settings folder survives Delete."""
    from .register import control_db
    control_db(state).close()              # makes it if this is the first start with these settings
    copy_db(setup_dir() / "control/control.db", Path(state) / "control/control.db")


def set_up(req):
    """Write everything the page asked for. It can be cut off at any line: the settings come after what they need,
    and until place.json is there, DocWeb counts as not set up."""
    from .register import CONTROL_SCHEMA, connect
    ans = check(req)
    state_name = ans.get("use") or ans["state"]
    state, library = host_path(state_name), host_path(ans["library"])
    places = {"shares_root": str(host_path(ans["shares"])), "library_root": str(library), "state_dir": str(state),
              "shares_host_root": ans["shares"]}
    kept, live, path = state / "control/control.db", setup_dir() / "control/control.db", state / "config/ftc.yaml"
    if ans.get("use"):
        load_config(path)                  # stops here if the file is damaged
        text = path.read_text("utf-8")
        old = yaml.safe_load(text) or {}
        settings = {**old, **places}
        same_library(state, library)
    else:
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        (state / UNFINISHED).touch()
        for name in ("config", "register", "logs", "control", "certs"):
            (state / name).mkdir(exist_ok=True, mode=0o700)
        kept.unlink(missing_ok=True)       # of a setup that was cut off
        con = connect(kept)
        try:
            con.executescript(CONTROL_SCHEMA)
            con.execute("INSERT INTO users (username, pw_hash, role, collections, created) VALUES (?,?,'admin','*',datetime('now'))",
                        (ans["username"], req["pw_hash"]))
            con.commit()
        finally:
            con.close()
        kept.chmod(0o600)
        old, settings = {}, {"company": ans["company"], "smb_host": ans["address"], "timezone": ans["timezone"], **places, "collections": []}
    library.mkdir(parents=True, exist_ok=True)
    (library / LIBRARY_MARK).touch()
    if not any((state / "certs" / n).exists() for n in CERTS):
        (state / "certs").mkdir(mode=0o700, exist_ok=True)
        for n in reversed(CERTS):          # the key first, a certificate without key stops the start
            tmp = state / "certs" / (n + ".new")
            shutil.copy2(setup_dir() / "certs" / n, tmp)
            tmp.chmod(0o600)
            os.replace(tmp, state / "certs" / n)
    crt, key = (state / "certs" / n for n in CERTS)
    if crt.exists():                       # without it, the worker makes a new pair
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(crt, key, password="")
        except (OSError, ValueError):      # ssl.SSLError is an OSError
            raise ValueError(f"The certificate in {state_name}/certs is damaged or does not fit its key. Move docweb.crt and docweb.key"
                             " out of that folder and try again. DocWeb then makes a new one.") from None
    live.unlink(missing_ok=True)           # of an earlier try. The copy in the settings folder is the one that counts now
    if kept.exists():
        copy_db(kept, live, fresh=True)
    if settings != old:
        if old:
            path.with_name(f"ftc.yaml.{time.strftime('%Y%m%d-%H%M%S')}.bak").write_text(text, "utf-8")
        write(path, yaml.safe_dump(settings, sort_keys=False, allow_unicode=True))
    (state / UNFINISHED).unlink(missing_ok=True)
    try:
        write(setup_dir() / "place.json", json.dumps({"state": state_name}))
    except OSError:
        if old:                            # not taken over, so the earlier installation keeps its settings
            write(path, text)
        raise


def same_library(state, library):
    """A wrong folder would make DocWeb write every text copy again. So one of the known copies must be there."""
    db = state / "register/register.db"
    if not db.exists():
        return
    con = sqlite3.connect(f"{db.absolute().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        moved = {r[0].split(":", 1)[1] for r in con.execute("SELECT key, value FROM state WHERE key LIKE 'library_at:%'") if json.loads(r[1])}
        known = [r[0] for r in con.execute("SELECT library_path, collection FROM files WHERE library_path IS NOT NULL AND library_path!=''"
                                           " AND library_path NOT LIKE '\\_Retired/%' ESCAPE '\\' AND status!='orphan'") if r[1] not in moved]
    finally:
        con.close()
    if known and not any((library / p).is_file() for p in known):
        raise ValueError("Text Library: the text copies DocWeb made earlier are not in this folder. Choose the folder it used before.")


def start():
    """Worker: wait until DocWeb is set up and its settings folder is there. Answers the page meanwhile."""
    from .first_start import make_certificate
    base, said = setup_dir(), None
    (base / "certs").mkdir(parents=True, exist_ok=True, mode=0o700)
    make_certificate(*(base / "certs" / n for n in CERTS), "DNS:docweb.local")
    (base / "answer.json").unlink(missing_ok=True)
    while True:
        place = read_place()
        if place and config_path().is_file():
            break
        if place != said:
            print(f"Waiting for the settings folder {place}. Is its pool unlocked?" if place else
                  "DocWeb is not set up yet. The log of docweb-web shows the code for the setup page.", flush=True)
            said = place
        ask = base / "request.json"
        if not place and ask.exists():
            req = json.loads(ask.read_text("utf-8"))
            ask.unlink()                   # it holds a password hash
            error = ""
            try:
                set_up(req)
            except (ValueError, SystemExit) as e:
                error = str(e)
            except Exception as e:         # noqa: BLE001 - the page must get an answer
                error = f"This could not be saved: {type(e).__name__}: {e}"
            write(base / "answer.json", json.dumps({"id": req["id"], "error": error}))
            continue
        time.sleep(0.5)
    state = config_path().parent.parent
    live, kept, restored = base / "control/control.db", state / "control/control.db", state / "control/restored"
    if kept.exists() and (restored.exists() or not live.exists()):
        copy_db(kept, live, fresh=True)
    restored.unlink(missing_ok=True)       # the web page waits for this
    use_timezone()


def use_timezone():
    os.environ["TZ"] = load_config()["timezone"]
    time.tzset()


# ------------------------------------------------------------------ web page

def writable_mounts():
    """Mounts of the NAS folder this container could write to, as {number: place}. Empty for the web page if all is well.
    Below .ix-apps TrueNAS mounts something for every app that starts. All of it is covered by the empty file system there."""
    out, top = {}, str(host_root())
    for line in Path("/proc/self/mountinfo").read_text("utf-8", "replace").rstrip("\n").split("\n"):
        part = line.split(" ")
        place = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), part[4])
        if f"{place}/".startswith(f"{top}/") and "rw" in part[5].split(",") and not f"{place}/".startswith(f"{top}/.ix-apps/"):
            out[part[0]] = place
    return out


def stay_read_only():
    """Docker makes only the pools read only that are mounted when the container starts. A pool that is mounted or unlocked
    later comes in writable. So the web page then stops, Docker starts it again, and it is read only."""
    try:
        while not writable_mounts():
            time.sleep(1)
        print("A pool was mounted. The web page starts again to open it read only.", flush=True)
    except BaseException as e:             # noqa: BLE001 - without this check the page must not run
        print(f"The mounts could not be checked: {e}", flush=True)
    os._exit(0)


class Gate:
    """All answers of the web page until DocWeb is set up and running."""

    def __init__(self, icon, hash_password):
        self.icon, self.hash = icon, hash_password
        self.lock, self.fails, self.sessions = threading.Lock(), (0, 0.0), {}
        self.code = ""
        if not read_place():
            code = secrets.token_hex(6)
            self.code = f"{code[:4]}-{code[4:8]}-{code[8:]}"
            print(f"DocWeb is not set up yet. Open the web page and type this code: {self.code}", flush=True)

    def token(self, h):
        c = re.search(r"(?:^|;)\s*ftc_setup=([\w-]+)", h.headers.get("Cookie", ""))
        s = self.sessions.get(c[1]) if c else None
        return s[1] if s and s[0] > time.monotonic() else None

    def get(self, h, url, q):
        if url.path == "/healthz":
            return h.send(json.dumps({"status": "waiting" if read_place() else "setup"}), 503 if read_place() else 200, "application/json")
        if read_place():
            return self.waiting(h)
        if url.path == "/setup/folders":
            return self.list(h, q.get("at", "/mnt"))
        if not self.token(h):
            return self.code_form(h)
        if url.path != "/setup":
            return h.redirect("/setup")
        return self.form(h, {"use": q["use"]} if q.get("use") else {})

    def post(self, h, url, f):
        if read_place():
            return h.redirect("/login")
        if url.path == "/setup/code":
            return self.enter(h, f)
        token = self.token(h)
        if url.path != "/setup" or not token:
            return self.code_form(h, "Type the code first. It is valid for one hour.", 403)
        if not hmac.compare_digest(f.get("token", "").encode(), token.encode()):
            return self.form(h, {}, "This form was out of date. Fill it in again.", 403)
        if not f.get("use"):
            try:                           # somebody typed the place of earlier settings that the search did not find
                here = folder(f.get("state"), "", make=True)[1]
                for at in (here, *here.relative_to(host_root()).parents):      # never new settings inside earlier ones
                    if settings_in(host_root() / at):
                        return h.redirect("/setup?use=" + urllib.parse.quote("/mnt/" + (host_root() / at).relative_to(host_root()).as_posix()))
            except ValueError:
                pass                       # check says it better
        try:
            ans = check(f)
            if not f.get("use"):
                if len(f.get("password", "")) < 10 or f["password"] != f.get("again"):
                    raise ValueError("The passwords must be the same and have at least 10 characters.")
                ans["pw_hash"] = self.hash(f["password"])
            error = self.ask_worker(ans)
        except ValueError as e:
            error = str(e)
        if error:
            return self.form(h, f, error, 400)
        self.sessions.clear()
        self.waiting(h, 200)

    def ask_worker(self, ans):
        with self.lock:
            if read_place():
                return ""
            ans["id"] = secrets.token_hex(8)
            write(setup_dir() / "request.json", json.dumps(ans))
            end = time.monotonic() + 60
            while time.monotonic() < end:
                try:
                    got = json.loads((setup_dir() / "answer.json").read_text("utf-8"))
                    if got["id"] == ans["id"]:
                        return got["error"]
                except (OSError, ValueError):
                    pass
                time.sleep(0.2)
            (setup_dir() / "request.json").unlink(missing_ok=True)
        return "The worker does not answer. Look at the log of docweb-worker, then try again."

    def enter(self, h, f):
        with self.lock:
            count, first = self.fails
            if time.monotonic() - first >= 300:
                count, first = 0, time.monotonic()
            code = re.sub(r"[^0-9a-z]", "", f.get("code", "").lower())
            good = count < 10 and hmac.compare_digest(code.encode(), self.code.replace("-", "").encode())
            if not good:
                self.fails = (min(count + 1, 10), time.monotonic() if count == 9 else first)      # the tenth starts the 5 minutes
        if count >= 10:
            return self.code_form(h, "Too many attempts. Wait 5 minutes.", 429)
        if not good:
            return self.code_form(h, "This code is not right. Look at the newest lines of the log.", 403)
        cookie, token = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.sessions[cookie] = (time.monotonic() + 3600, token)
        h.redirect("/setup", {"Set-Cookie": f"ftc_setup={cookie}; Path=/; Max-Age=3600; HttpOnly; Secure; SameSite=Strict"})

    def list(self, h, at):
        if not self.token(h):
            return h.send("{}", 403, "application/json")
        here = host_root()
        if at.rstrip("/") != "/mnt":
            try:
                at, here = folder(at, "Folder")
            except ValueError as e:
                return h.send(json.dumps({"error": str(e)}), 400, "application/json")
        names = [n for n in folders(here) if here != host_root() or on_mount(here / n, here)]
        h.send(json.dumps({"at": at.rstrip("/"), "folders": names, "settings": settings_in(here)}), ctype="application/json")

    # -------------------------------------------------------------- pages

    def frame(self, h, title, body, status=200, form="", refresh=False):
        brand = f"<p class='brand'>{self.icon('web')}<b>DocWeb</b><span>{E(title)}</span></p>"
        h.page(None, title, f"<form class='login{' setup' if 'setup' in form else ''}' method='post' {form}>{brand}{body}</form>" if form
               else f"<div class='login'>{brand}{body}</div>", status, headers={"Refresh": "3; url=/login"} if refresh else None)

    def code_form(self, h, msg="", status=200):
        self.frame(h, "Setup", note(msg) + "<p>DocWeb is installed. The code shows that you manage this NAS.</p>"
                   "<label for='c'>Code from the log</label><input id='c' name='code' autocomplete='off' aria-describedby='ch' required autofocus>"
                   "<p class='hint' id='ch'>In TrueNAS: Apps, docweb, Workloads, the log of docweb-web. Every restart makes a new code.</p>"
                   "<button class='primary'>Continue</button>", status, "action='/setup/code'")

    def waiting(self, h, status=503):
        place = read_place()
        text = ("<p>DocWeb is starting. The sign in page opens by itself in a moment.</p>" if config_path().is_file() else
                f"<p>Waiting for the settings folder <code>{E(place)}</code>.</p><p>Its pool may be locked or not imported. Open it in TrueNAS under"
                " Storage. DocWeb goes on by itself, nothing is lost.</p>")
        self.frame(h, "Starting", f"<div role='status'>{text}</div><p><a href='/login'>Go to the sign in page</a></p>", status, refresh=True)

    def form(self, h, f, msg="", status=200):
        use, old = f.get("use", ""), {}
        if use:
            try:
                old = yaml.safe_load((folder(use, "Settings")[1] / "config/ftc.yaml").read_text("utf-8")) or {}
                if not isinstance(old, dict):
                    raise ValueError(f"The settings in {use} cannot be read.")
            except (ValueError, OSError, yaml.YAMLError) as e:
                use, msg, status = "", str(e), 400
        host = h.headers.get("Host", "")
        shares = f.get("shares") or old.get("shares_host_root", "")
        library = str(old.get("library_root", ""))
        library = "/mnt" + library[len(str(host_root())):] if library.startswith(f"{host_root()}/") else ""
        values = {"address": host.rsplit(":", 1)[0] if not host.startswith("[") else "", "timezone": "UTC",
                  **{k: f[k] for k in FIELDS if k in f}, "shares": shares,
                  "library": f.get("library") or library or (f"{shares}/TextLibrary" if use else "")}

        def box(name, label, hint="", kind="", more=""):
            about = f"<p class='hint' id='h-{name}'>{hint}</p>" if hint else ""
            pick = (f"<button type='button' data-folder='f-{name}' hidden>Choose<span class='sr'> {label}</span></button>" if kind == "folder" else "")
            return (f"<label for='f-{name}'>{label}</label><div class='pick'><input id='f-{name}' name='{name}' value='{E(str(values.get(name, '')))}'"
                    f"{f' aria-describedby=h-{name}' if hint else ''} {more}>{pick}</div>{about}")

        token = f"<input type='hidden' name='token' value='{E(self.token(h))}'>"
        warn = ("<div class='note warn'><p><b>DocWeb can reach every pool of this NAS.</b> It has access to <code>/mnt</code>, whatever the"
                " permissions of a share say, so that you can choose folders here and never edit the YAML. It reads documents only in folders"
                " you choose and writes only text copies and its own files. The part that writes has no network. The data TrueNAS keeps for other apps in"
                " <code>/mnt/.ix-apps</code> is hidden from it, app data in ordinary folders is not.</p>"
                "<p>Too much? Delete the app and install it with <code>install-limited.yaml</code> from the same release.</p></div>")
        places = box("shares", "Folder with your shares", "The folder that holds your shared folders, often the pool itself: /mnt/tank."
                     " Nothing is converted yet. You choose the folders after signing in.", "folder", "required placeholder='/mnt/tank'")
        lib = box("library", "Text Library", "Every text copy is also kept here, sorted by collection. Best a folder that is shared in the office."
                  " It is made if it does not exist.", "folder", "placeholder='/mnt/tank/TextLibrary'")
        if use:
            return self.frame(h, "Use the earlier settings", f"{note(msg)}{warn}{token}<input type='hidden' name='use' value='{E(use)}'>"
                              f"<p>Settings, users and collections come from <code>{E(use)}</code>. Check the two folders.</p>{places}{lib}"
                              "<button class='primary'>Use these settings</button><p><a href='/setup'>Start new instead</a></p>",
                              status, "action='/setup'")
        found = "".join(f"<li><code>{E(p)}</code> <a href='/setup?use={urllib.parse.quote(p)}'>Use these settings</a></li>" for p in earlier())
        if found:
            found = f"<div class='note ok'><p><b>DocWeb was here before.</b> Its settings, users and collections can be used again.</p><ul>{found}</ul></div>"
        zones = "".join(f"<option{' selected' if z == values['timezone'] else ''}>{z}</option>" for z in sorted(available_timezones()))
        self.frame(h, "Setup", f"{note(msg)}{found}{warn}{token}<h2>Folders</h2>{places}"
                   + box("state", "Settings and database", "An empty or new folder, best on an SSD pool. Empty means apps/docweb on the pool above."
                         " It stays when you delete the app. To go on with an earlier installation, choose its settings folder.", "folder", "placeholder='/mnt/tank/apps/docweb'") + lib
                   + "<h2>Office</h2>" + box("company", "Company name", "Shown on the sign in page. May stay empty.", more="maxlength='60'")
                   + box("address", "Address of this NAS", "As the computers in the office reach it. Used for the Windows paths.", more="required")
                   + f"<label for='f-timezone'>Time zone</label><select id='f-timezone' name='timezone'{'' if 'timezone' in f else ' data-zone'}>{zones}</select>"
                   "<h2>First administrator</h2>" + box("username", "User name", more="required maxlength='100' autocomplete='username'")
                   + "<label for='p'>Password, at least 10 characters</label><input id='p' name='password' type='password' minlength='10' autocomplete='new-password' required>"
                   "<label for='p2'>The same password again</label><input id='p2' name='again' type='password' autocomplete='new-password' required>"
                   "<button class='primary'>Save and start DocWeb</button>", status, "action='/setup'")


def note(msg):
    return f"<p class='note bad' role='alert'>{E(msg)}</p>" if msg else ""
