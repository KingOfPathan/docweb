"""Exercise setup over HTTPS with separate web and worker processes."""
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import yaml


ROOT = Path(__file__).resolve().parents[1]
STATE = "/mnt/tank/apps/docweb"
PASSWORD = "LiftContracts27"
FIELDS = dict(shares="/mnt/tank", state=STATE, library="/mnt/tank/TextLibrary",
              address="192.168.1.50", company="Office Building", timezone="UTC",
              username="cleaning", password=PASSWORD, again=PASSWORD)


class Inputs(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.fields = {}
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        field = dict(attrs)
        if tag in ("input", "select", "textarea") and field.get("name"):
            self.fields[field["name"]] = field.get("value", "")


class InstallFile(unittest.TestCase):
    """deploy/install.yaml: nothing to fill in, and honest about what it allows."""

    def setUp(self):
        self.text = (ROOT / "deploy/install.yaml").read_text("utf8")
        self.app = yaml.safe_load(self.text)

    def test_nothing_to_edit(self):
        for word in ("NAS-ADDRESS", "/mnt/POOL", "Your Company", "FTC_ADDRESS", "FTC_SHARES", "TZ:"):
            self.assertNotIn(word, self.text)
        self.assertEqual(self.app["x-portals"][0]["host"], "0.0.0.0")
        self.assertEqual(self.app["services"]["web"]["ports"], ["8095:8095"])

    def test_access(self):
        worker, web = self.app["services"]["worker"], self.app["services"]["web"]
        self.assertEqual(worker["network_mode"], "none")
        for service, read_only in ((worker, False), (web, True)):
            nas, volume = service["volumes"]
            self.assertEqual((nas["source"], nas["target"], nas.get("read_only", False)), ("/mnt", "/host", read_only))
            self.assertEqual(nas["bind"], {"propagation": "rslave"})
            self.assertEqual(volume, "setup:/setup")
            self.assertTrue(any(x.startswith("/host/.ix-apps:") for x in service["tmpfs"]))
            self.assertEqual((service["read_only"], service["cap_drop"]), (True, ["ALL"]))
        self.assertEqual(web["cap_add"], ["DAC_READ_SEARCH"])
        limited = yaml.safe_load((ROOT / "deploy/install-limited.yaml").read_text("utf8"))["services"]
        for name in ("worker", "web"):
            self.assertEqual(self.app["services"][name]["cap_add"], limited[name]["cap_add"])
            self.assertEqual(self.app["services"][name]["deploy"], limited[name]["deploy"])

    def test_warning_everywhere(self):
        page = (ROOT / "ftc/setup.py").read_text("utf8")
        for text in (self.text.split("x-image:")[0], self.app["x-notes"], page, (ROOT / "README.md").read_text("utf8"),
                     (ROOT / "docs/INSTALL.md").read_text("utf8")):
            self.assertRegex(text.lower(), r"every\s+pool")
            self.assertIn("/mnt", text)
            self.assertIn("install-limited.yaml", text)


class SetupPage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.pool = self.base / "mnt/tank"
        (self.pool / "Contracts").mkdir(parents=True)
        self.state = self.pool / "apps/docweb"
        self.volume = self.base / "setup"
        self.processes = []
        self.logs = []
        self.secrets = {PASSWORD}
        self.addCleanup(self.check_logs)
        self.addCleanup(self.stop)
        self.start()

    def check_logs(self):
        for path in self.logs + list(self.pool.rglob("*.log")):
            self.check_private(path.read_text("utf8", errors="replace"))

    def check_private(self, text):
        for secret in self.secrets:
            self.assertFalse(secret in text, "Password exposed in response or log")

    def start(self):
        self.volume.mkdir(exist_ok=True)
        self.cookie = ""
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.startswith("FTC_")}
        env.update(FTC_SETUP=str(self.volume), FTC_HOST=str(self.pool.parent),
                   FTC_PORT=str(self.port), FTC_TEST_MOUNTS="1", PYTHONUNBUFFERED="1")
        for args in (["ftc", "worker"], ["ftc.web"]):
            log = self.base / f"process-{len(self.logs)}.log"
            self.logs.append(log)
            with log.open("wb") as output:
                self.processes.append(subprocess.Popen(
                    ["python3", "-m", *args], cwd=ROOT, env=env,
                    stdout=output, stderr=subprocess.STDOUT))
        self.wait_for(lambda: self.request("/")[0], "HTTPS startup")

    def stop(self):
        for proc in self.processes:
            if proc.poll() is None:
                proc.terminate()
        for proc in self.processes:
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        self.processes.clear()

    def wait_for(self, read, what):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            for proc in self.processes:
                self.assertIsNone(proc.poll(), f"{proc.args} exited during {what}")
            try:
                value = read()
                if value:
                    return value
            except (ConnectionError, FileNotFoundError, ssl.SSLError):
                pass
            time.sleep(0.15)
        self.fail("Timed out waiting for " + what)

    def request(self, path, data=None):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=60,
                                           context=ssl._create_unverified_context())
        headers = {"Cookie": self.cookie} if self.cookie else {}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            self.secrets.update(data[k] for k in ("password", "again") if data.get(k))
        try:
            conn.connect()
            self.cert = conn.sock.getpeercert(binary_form=True)
            conn.request("GET" if data is None else "POST", path,
                         None if data is None else urlencode(data), headers)
            response = conn.getresponse()
            body = response.read().decode("utf8")
            self.check_private(body)
            self.check_private(str(response.headers))
            return response.status, response.headers, body
        finally:
            conn.close()

    def code(self):
        def find():
            return re.search(r"DocWeb is not set up yet\. Open the web page and type this code: "
                             r"(\w{4}-\w{4}-\w{4})", self.logs[-1].read_text("utf8"))
        return self.wait_for(find, "setup code")[1]

    def unlock(self):
        status, headers, _ = self.request("/setup/code", {"code": self.code()})
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/setup")
        cookie = headers["Set-Cookie"]
        for part in ("ftc_setup=", "httponly", "samesite=strict", "secure", "max-age=3600"):
            self.assertIn(part, cookie.lower())
        self.cookie = cookie.split(";")[0]
        status, _, page = self.request("/setup")
        self.assertEqual(status, 200)
        return page

    def test_code_gate_and_block(self):
        code = self.code()
        for path in ("/", "/login", "/setup", "/folders", "/setup?use=" + STATE):
            status, _, page = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(set(Inputs(page).fields), {"code"})
            self.assertNotIn(code, page)
            self.assertNotIn("/mnt/tank", page)
        self.assertEqual(self.request("/setup/folders?at=/mnt")[0], 403)
        status, _, page = self.request("/setup", FIELDS)
        if status == 200:
            self.assertEqual(set(Inputs(page).fields), {"code"})
        else:
            self.assertIn(status, (302, 303, 400, 403))
        self.assertFalse(self.state.exists())
        wrong = ("a" if code[0].lower() != "a" else "b") + code[1:]
        for i in range(10):
            status, _, page = self.request("/setup/code", {"code": wrong})
            self.assertIn(status, (403, 429) if i == 9 else (403,))
            self.assertTrue(page.strip())
        self.assertEqual(self.request("/setup/code", {"code": code})[0], 429)

    def test_restart_invalidates_code_and_cookie(self):
        old = self.code()
        self.unlock()
        cookie = self.cookie
        self.stop()
        self.start()
        self.assertNotEqual(self.code(), old)
        self.cookie = cookie
        self.assertEqual(self.request("/setup/folders?at=/mnt")[0], 403)
        self.assertEqual(self.request("/setup/code", {"code": old})[0], 403)

    def test_folder_boundaries(self):
        self.unlock()
        outside = self.base / "Cleaning"
        outside.mkdir()
        excluded = [".hidden", ".ix-apps", "ix-apps", "ix-applications"]
        for name in excluded:
            (self.pool / name).mkdir()
        (self.pool / "Lifts").symlink_to(outside, target_is_directory=True)
        (self.pool / "Link").symlink_to(self.pool / "Contracts", target_is_directory=True)
        (self.pool / "Contracts.txt").touch()

        def browse(at):
            return self.request("/setup/folders?" + urlencode({"at": at}))

        for at, folders in (("/mnt", ["tank"]), ("/mnt/tank", ["Contracts"])):
            status, _, body = browse(at)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"at": at, "folders": folders, "settings": False})
        for at in ("/", str(outside), "/mnt/../Cleaning", "/mnt/tank/../../Cleaning"):
            self.assertEqual(browse(at)[0], 400)
        for name in excluded + ["Lifts", "Link", "../tank"]:
            self.assertIn(browse("/mnt/tank/" + name)[0], (400, 403, 404))

    def test_validation(self):
        page = self.unlock()
        self.assertIn("pool", page.lower())
        self.assertIn("install-limited.yaml", page)
        self.assertTrue(set(FIELDS) <= Inputs(page).fields.keys())
        for changes in (dict(shares="/"), dict(state="/"), dict(library="/"),
                        dict(address="https://"), dict(timezone="Office/Lifts"),
                        dict(company="Office\x00Building"), dict(username=""),
                        dict(password="Lifts1234", again="Lifts1234"), dict(again="Contracts88")):
            with self.subTest(field=next(iter(changes))):
                fields = dict(FIELDS, token=Inputs(page).fields["token"])
                status, _, result = self.request("/setup", fields | changes)
                self.assertEqual(status, 400)
                returned = Inputs(result).fields
                self.assertIn("token", returned)
                self.assertTrue(returned["token"])
                self.assertFalse(returned.get("password"))
                self.assertFalse(returned.get("again"))
                self.assertIn(FIELDS["company" if "company" not in changes else "username"], result)
                self.assertFalse(self.state.exists())
                page = self.request("/setup")[2]
        self.assertIn(self.request("/setup", dict(FIELDS, token="forged"))[0], (400, 403))
        self.assertFalse(self.state.exists())

    def sign_in(self):
        self.cookie = ""
        self.wait_for(lambda: self.request("/setup")[0] != 503, "the sign in page")      # DocWeb may still be starting
        status, headers, _ = self.request("/setup")
        self.assertIn(status, (302, 303))
        self.assertEqual(headers["Location"], "/login")
        self.assertEqual(self.request("/login")[0], 200)
        status, headers, _ = self.request("/login", dict(username=FIELDS["username"], password=PASSWORD))
        self.assertEqual(status, 303)
        self.assertIn("ftc_session=", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";")[0]
        self.assertEqual(self.request("/")[0], 200)

    def complete(self, fields):
        status, _, page = self.request("/setup", fields)
        self.assertEqual(status, 200)
        self.assertIn("/login", page)
        self.wait_for(lambda: self.request("/setup")[1].get("Location") == "/login", "login")
        self.sign_in()

    def install(self):
        page = self.unlock()
        cert = self.cert
        self.complete(dict(FIELDS, company="", token=Inputs(page).fields["token"]))
        self.assertEqual(self.cert, cert)
        self.assertTrue((self.volume / "place.json").is_file())
        self.assertTrue((self.pool / "TextLibrary/.docweb-library").is_file())
        saved = self.state / "control/control.db"
        self.wait_for(lambda: saved.stat().st_size, "saved users")

    def test_restart_and_missing_settings(self):
        self.install()
        cert = self.cert
        self.stop()
        self.start()
        self.sign_in()
        self.assertEqual(self.cert, cert)
        self.stop()
        self.state.rename(self.base / "saved")
        before = set(self.pool.rglob("*"))
        self.start()
        for path in ("/", "/setup"):
            page = self.request(path)[2]
            self.assertIn("Waiting for the settings folder " + STATE, re.sub("<[^>]*>", "", page))
            self.assertNotIn("code", Inputs(page).fields)
        self.assertEqual(before, set(self.pool.rglob("*")))
        self.assertNotIn("type this code:", self.logs[-1].read_text("utf8"))

    def recover(self, legacy):
        self.install()
        cert = self.cert
        self.stop()
        self.volume.rename(self.base / "lost")
        if legacy:
            path = self.state / "config/ftc.yaml"
            config = yaml.safe_load(path.read_text("utf8"))
            for key in ("shares_root", "library_root", "state_dir"):
                config.pop(key, None)
            path.write_text(yaml.safe_dump(config), "utf8")
        self.start()
        page = self.unlock()
        self.assertIn("DocWeb was here before", page)
        self.assertIn(STATE, page)
        status, _, page = self.request("/setup?" + urlencode({"use": STATE}))
        self.assertEqual(status, 200)
        fields = Inputs(page).fields
        self.assertEqual(set(fields), {"shares", "library", "use", "token"})
        self.assertEqual(fields["use"], STATE)
        self.complete(dict(fields, shares=FIELDS["shares"], library=FIELDS["library"]))
        self.assertEqual(self.cert, cert)

    def test_lost_volume(self):
        self.recover(False)

    def test_legacy_settings(self):
        self.recover(True)

    def python(self, code):
        env = {k: v for k, v in os.environ.items() if not k.startswith("FTC_")}
        env.update(FTC_SETUP=str(self.volume), FTC_HOST=str(self.pool.parent), FTC_TEST_MOUNTS="1", PYTHONDONTWRITEBYTECODE="1")
        out = subprocess.run(["python3", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    USERS = "import sqlite3; print(sorted(r[0] for r in sqlite3.connect({!r}).execute('SELECT username FROM users')))"
    ADD = ("from ftc.common import load_config; from ftc.register import control_db; c = control_db(load_config()['state_dir']); "
           "c.execute(\"INSERT INTO users (username, pw_hash) VALUES ('lifts', 'x')\"); c.commit()")

    def test_users_are_kept_and_restored(self):
        """Delete removes the Docker volume, so a new user must reach the settings folder. A recovered backup must win."""
        self.install()
        kept, live = str(self.state / "control/control.db"), str(self.volume / "control/control.db")
        self.python(self.ADD)
        self.assertEqual(self.python(self.USERS.format(live)), "['cleaning', 'lifts']")
        self.wait_for(lambda: self.python(self.USERS.format(kept)) == "['cleaning', 'lifts']", "the copy of the users")
        self.stop()
        self.python(f"import sqlite3; c = sqlite3.connect({kept!r}); c.execute(\"DELETE FROM users WHERE username='lifts'\"); c.commit()")
        (self.state / "control/restored").touch()
        self.start()
        self.sign_in()
        self.assertEqual(self.python(self.USERS.format(live)), "['cleaning']")
        self.assertFalse((self.state / "control/restored").exists())

    def test_library_away(self):
        """The empty folder of a locked dataset must not be filled with new copies."""
        self.install()
        self.stop()
        library = self.pool / "TextLibrary"
        library.rename(self.base / "locked")
        library.mkdir()
        (self.pool / "Contracts/lift.eml").write_text("Subject: Lift contract\n\nThe lift contract of the office building.\n", "utf8")
        config = self.state / "config/ftc.yaml"
        settings = yaml.safe_load(config.read_text("utf8"))
        settings.update(settle_seconds=0, collections=[{"name": "Contracts", "path": "Contracts"}])
        config.write_text(yaml.safe_dump(settings), "utf8")
        run = "from ftc.common import load_config; from ftc.worker import Worker; print(Worker(load_config()).run_once())"
        self.assertEqual(self.python(run).splitlines()[-1], "0")
        self.assertEqual(list(library.rglob("*")), [])
        self.assertEqual([p.name for p in (self.pool / "Contracts").iterdir()], ["lift.eml"])
        library.rmdir()
        (self.base / "locked").rename(library)
        self.assertEqual(self.python(run).splitlines()[-1], "1")
        self.assertTrue(list(library.glob("Contracts/*.md")))

    def test_wrong_library_is_refused(self):
        """Taking over old settings with another Text Library would write every copy again."""
        self.install()
        self.stop()
        self.python("from ftc.register import Register; from ftc.common import load_config; r = Register(load_config()['state_dir']); "
                    "r.con.execute(\"INSERT INTO files (collection, rel_path, share_rel, library_path, status) VALUES "
                    "('Contracts', 'a.txt', 'Contracts/a.txt', 'Contracts/a.txt - Full Text.md', 'success')\"); r.con.commit()")
        self.volume.rename(self.base / "lost")
        self.start()
        self.unlock()
        page = self.request("/setup?" + urlencode({"use": STATE}))[2]
        form = dict(Inputs(page).fields, shares="/mnt/tank", library="/mnt/tank/Wrong")
        status, _, page = self.request("/setup", form)
        self.assertEqual(status, 400)
        self.assertIn("made earlier are not in this folder", page)
        self.assertFalse((self.volume / "place.json").exists())
        self.assertFalse((self.pool / "Wrong").exists())

    CUT = """
import os, shutil, sys
from ftc import setup
from ftc.web import hash_password
class Cut(BaseException): pass
left = [int(sys.argv[1])]
def counted(fn):
    def run(*a, **k):
        left[0] -= 1
        if left[0] == 0: raise Cut
        return fn(*a, **k)
    return run
for owner, name in ((setup, "write"), (setup, "copy_db"), (setup.shutil, "copy2"), (setup.Path, "touch"), (setup.Path, "mkdir"), (setup.Path, "unlink"), (setup.Path, "chmod")):
    setattr(owner, name, counted(getattr(owner, name)))
req = dict(shares="/mnt/tank", state="/mnt/tank/apps/docweb", library="/mnt/tank/TextLibrary", address="192.168.1.50",
           company="", timezone="UTC", username="cleaning", pw_hash=hash_password("x" * 12))
try:
    setup.set_up(req)
    print("done")
except Cut:
    print("cut")
"""

    def test_setup_cut_off_anywhere(self):
        """Power fails at any step: the same answers work again, or the settings are offered with the administrator in them."""
        self.stop()
        env = {k: v for k, v in os.environ.items() if not k.startswith("FTC_")}
        env.update(FTC_SETUP=str(self.volume), FTC_HOST=str(self.pool.parent), FTC_TEST_MOUNTS="1", PYTHONDONTWRITEBYTECODE="1")

        def run(step):
            out = subprocess.run(["python3", "-c", self.CUT, str(step)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            return out.stdout.strip()

        import shutil
        again = "from ftc import setup; print(setup.settings_in(setup.host_path('/mnt/tank/apps/docweb')))"
        for step in range(1, 60):
            for path in (self.pool / "apps", self.pool / "TextLibrary", self.volume / "control"):
                shutil.rmtree(path, ignore_errors=True)
            (self.volume / "place.json").unlink(missing_ok=True)
            if run(step) == "done":
                break
            if (self.volume / "place.json").exists():      # cut off after the last file was in place
                self.assertEqual(self.python(again), "True", step)
            if self.python(again) == "True":
                kept = str(self.state / "control/control.db")
                self.assertEqual(self.python(self.USERS.format(kept)), "['cleaning']", step)
            else:
                self.assertEqual(run(0), "done", step)
        else:
            self.fail("the setup never ended")
        self.assertGreater(step, 15)

    def test_broken_copy_never_wins(self):
        """A copy that was cut off leaves the good database alone."""
        self.install()
        self.stop()
        kept = self.state / "control/control.db"
        (self.volume / "control/control.db").unlink()
        good = kept.read_bytes()
        code = ("import sqlite3; from ftc import setup; real = setup.os.replace\n"
                "def cut(*a): raise KeyboardInterrupt\n"
                "setup.os.replace = cut\n"
                "try: setup.copy_db(setup.Path({!r}), setup.setup_dir() / 'control/control.db', fresh=True)\n"
                "except KeyboardInterrupt: print('cut')").format(str(kept))
        self.assertEqual(self.python(code), "cut")
        self.assertFalse((self.volume / "control/control.db").exists())
        self.assertEqual(kept.read_bytes(), good)
        self.start()
        self.sign_in()

    def test_typed_place_of_earlier_settings(self):
        """The search stops after a few folders. Typing the place must lead to the short form."""
        self.install()
        self.stop()
        deep = self.pool / "Office/Tools/Programs/Search/docweb"
        deep.parent.mkdir(parents=True)
        self.state.rename(deep)
        self.volume.rename(self.base / "lost")
        self.start()
        page = self.unlock()
        self.assertNotIn("was here before", page)
        status, headers, _ = self.request("/setup", dict(FIELDS, state="/mnt/tank/Office/Tools/Programs/Search/docweb", token=Inputs(page).fields["token"]))
        self.assertEqual((status, headers["Location"]), (303, "/setup?use=/mnt/tank/Office/Tools/Programs/Search/docweb"))
        fields = Inputs(self.request(headers["Location"])[2]).fields
        self.complete(dict(fields, shares=FIELDS["shares"], library=FIELDS["library"]))

    def test_library_lost_during_conversion(self):
        """A pool locked while a document is read: nothing is written, and the document stays in the queue."""
        self.install()
        self.stop()
        (self.pool / "Contracts/lift.eml").write_text("Subject: Lift contract\n\nThe lift contract.\n", "utf8")
        config = self.state / "config/ftc.yaml"
        settings = yaml.safe_load(config.read_text("utf8"))
        settings.update(settle_seconds=0, collections=[{"name": "Contracts", "path": "Contracts"}])
        config.write_text(yaml.safe_dump(settings), "utf8")
        code = ("from ftc.common import load_config; from ftc.worker import Worker; w = Worker(load_config()); convert = w.convert\n"
                "mark = w.lib_of(w.collections()[0]) / '.docweb-library'\n"
                "def slow(*a):\n    out = convert(*a); mark.unlink(missing_ok=True); return out\n"
                "w.convert = slow; w.scan_all(); w.process_batch(); print([r['status'] for r in w.reg.files()])")
        self.assertEqual(self.python(code).splitlines()[-1], "['queued']")
        self.assertFalse((self.pool / "TextLibrary/Contracts").exists())
        self.assertEqual([p.name for p in (self.pool / "Contracts").iterdir()], ["lift.eml"])

    def test_web_first_keeps_users(self):
        """Opening a missing user database makes an empty one, which would then replace the saved users."""
        self.install()
        self.stop()
        kept, live = self.state / "control/control.db", self.volume / "control/control.db"
        live.unlink()
        code = ("from ftc import web\ntry: web.wait_for_worker(2)\nexcept SystemExit as e: print('waits', e)\nelse: print('open')")
        self.assertIn("waits", self.python(code))
        self.assertFalse(live.exists())
        self.start()
        self.sign_in()
        for path in (kept, live):
            self.assertEqual(self.python(self.USERS.format(str(path))), "['cleaning']")
        self.stop()
        (self.state / "control/restored").touch()
        self.assertIn("restored users", self.python(code))

    def test_half_certificate_is_not_used(self):
        self.stop()
        half = ("from ftc import setup\nfrom pathlib import Path\n"
                "def half(a, b): Path(b).write_bytes(Path(a).read_bytes()[:300]); raise OSError('disk full')\n"
                "real, setup.shutil.copy2 = setup.shutil.copy2, half\n"
                "req = dict(shares='/mnt/tank', state='/mnt/tank/apps/docweb', library='/mnt/tank/TextLibrary', address='192.168.1.50', "
                "company='', timezone='UTC', username='cleaning', pw_hash='x')\n"
                "try: setup.set_up(req)\nexcept OSError: pass\n"
                "setup.shutil.copy2 = real; setup.set_up(req)\n"
                "import ssl; c = setup.host_path('/mnt/tank/apps/docweb/certs')\n"
                "ssl.create_default_context().load_cert_chain(c / 'docweb.crt', c / 'docweb.key'); print('whole')")
        self.assertEqual(self.python(half), "whole")

    def test_failed_takeover_leaves_settings(self):
        self.install()
        self.stop()
        (self.volume / "place.json").unlink()
        config = self.state / "config/ftc.yaml"
        before = config.read_text("utf8")
        (self.pool / "Office").mkdir()
        code = ("from ftc import setup; real = setup.write\n"
                "def full(path, text):\n    if path.name == 'place.json': raise OSError('no space')\n    real(path, text)\n"
                "setup.write = full\n"
                "try: setup.set_up(dict(use='/mnt/tank/apps/docweb', shares='/mnt/tank/Office', library='/mnt/tank/TextLibrary'))\n"
                "except OSError: print('failed')")
        self.assertEqual(self.python(code), "failed")
        self.assertEqual(config.read_text("utf8"), before)

    def test_picker_knows_earlier_settings(self):
        self.install()
        self.stop()
        other = self.pool / "Office/Tools/Programs/Search/Settings"
        other.parent.mkdir(parents=True)
        self.state.rename(other)
        self.volume.rename(self.base / "lost")
        self.start()
        token = Inputs(self.unlock()).fields["token"]
        at = "/mnt/tank/Office/Tools/Programs/Search/Settings"
        self.assertTrue(json.loads(self.request("/setup/folders?" + urlencode({"at": at}))[2])["settings"])
        self.assertFalse(json.loads(self.request("/setup/folders?at=/mnt/tank/Office")[2])["settings"])
        status, headers, _ = self.request("/setup", dict(FIELDS, state=at + "/docweb", token=token))
        self.assertEqual((status, headers["Location"]), (303, "/setup?use=" + at))
        self.assertFalse((other / "docweb").exists())

    AWAY = """
import os, time
from ftc import worker
from ftc.common import load_config
w = worker.Worker(load_config())
mark = w.lib_of(w.collections()[0]) / '.docweb-library'
folder = w.shares / 'Contracts'
def files():
    return sorted(p.name for p in folder.iterdir()), sorted(p.relative_to(mark.parent).as_posix() for p in mark.parent.rglob('*') if p.is_file())
def rows():
    return [(r['status'], r['attempts'] or 0) for r in w.reg.files()]
"""

    def away(self, code, **collection):
        self.install()
        self.stop()
        (self.pool / "Contracts/lift.eml").write_text("Subject: Lift contract\n\nThe lift contract.\n", "utf8")
        config = self.state / "config/ftc.yaml"
        settings = yaml.safe_load(config.read_text("utf8"))
        settings.update(settle_seconds=0, collections=[dict(name="Contracts", path="Contracts", **collection)])
        config.write_text(yaml.safe_dump(settings), "utf8")
        return self.python(self.AWAY + code).splitlines()[-1]

    def test_library_lost_before_a_hand_made_copy_is_kept(self):
        self.assertEqual(self.away("""
(folder / 'lift - Full Text.md').write_text('Typed by a person')
w.scan_all(); adopt = w.adopt_manual
def later(*a):
    mark.unlink(missing_ok=True); adopt(*a)
w.adopt_manual = later
before = files(); w.process_batch(); before[1].remove('.docweb-library'); print(rows() == [('queued', 0)], files() == before)
"""), "True True")

    def test_library_lost_with_copies_only_beside(self):
        """Edited and outdated copies go to _Retired in the library, also when the collection keeps no copies there."""
        self.assertEqual(self.away("""
w.run_once(); copy = folder / 'lift - Full Text.md'
copy.write_text(copy.read_text() + 'a note of a person'); (folder / 'lift.eml').write_text('Subject: New lift contract\\n\\nNew.')
w.scan_all(); mark.unlink(); before = files(); n = w.process_batch()
from ftc import output
row = dict(w.reg.files()[0])
try: w.set_aside(w.collections()[0], row, copy); hit = False
except output.LibraryAway: hit = True
(folder / 'lift.eml').unlink(); w.scan_all()
print(n, hit, files()[0] == ['lift - Full Text.md'], files()[1] == before[1], rows()[0][0])
""", library=False), "0 True True True queued")

    def test_library_lost_with_unfinished_files(self):
        self.assertEqual(self.away("""
old = folder / '.ftc-tmp-1-ab'; old.write_text('half'); os.utime(old, (1, 1))
w.unfinished(); known = w.reg.get_state('unfinished'); mark.unlink(); w.unfinished(move=True)
print(bool(known), old.exists(), w.reg.get_state('unfinished') == known); mark.touch(); w.unfinished(move=True); print(bool(known), old.exists(), w.reg.get_state('unfinished'))
"""), "True False {}")

    def test_damaged_certificate_is_refused(self):
        """The web page would stop at every start, and nobody could tell why."""
        self.install()
        self.stop()
        crt = self.state / "certs/docweb.crt"
        whole = crt.read_bytes()
        crt.write_bytes(whole[:300])
        (self.volume / "place.json").unlink()
        self.start()
        self.unlock()
        fields = Inputs(self.request("/setup?" + urlencode({"use": STATE}))[2]).fields
        answers = dict(fields, shares=FIELDS["shares"], library=FIELDS["library"])
        status, _, page = self.request("/setup", answers)
        self.assertEqual(status, 400)
        self.assertIn("does not fit its key", page)
        self.assertFalse((self.volume / "place.json").exists())
        for name in ("docweb.crt", "docweb.key"):
            (self.state / "certs" / name).rename(self.base / name)
        self.complete(answers)

    def test_nothing_changes_when_place_cannot_be_written(self):
        self.stop()
        code = ("from ftc import setup; from pathlib import Path\n"
                "def no(*a, **k): raise PermissionError('no')\n"
                "Path.chmod = no\n"
                "try: setup.write(setup.setup_dir() / 'place.json', '{}')\nexcept PermissionError: print('failed')")
        self.assertEqual(self.python(code), "failed")
        self.assertFalse((self.volume / "place.json").exists())

    def test_moved_library_lost_with_copies_only_beside(self):
        """The same protection when the collection keeps its copies in a folder of the shares."""
        self.assertEqual(self.away("""
import shutil
place = w.shares / 'Copies'; place.mkdir(); w.cfg['collections'][0]['library_at'] = 'Copies'
w.run_once(); copy = folder / 'lift - Full Text.md'
copy.write_text(copy.read_text() + 'a note of a person'); (folder / 'lift.eml').write_text('Subject: New lift contract\\n\\nNew.')
w.scan_all(); place.rename(w.shares / 'locked'); before = files()[0]; n = w.process_batch(); w.scan_all()
print(w.lib_of(w.collections()[0]) == place, n, files()[0] == before, place.exists(), 'not found' in str(w.reg.get_state('library_problem:Contracts')))
""", library=False), "True 0 True False True")

    def test_pool_mounted_later_is_not_writable(self):
        """Docker gives a pool that is mounted after the start to the web page with the right to write."""
        self.stop()
        out = self.python("""
from ftc import setup
top = str(setup.host_root())
line = '{} 1 0:5 / {} {},relatime shared:1 - zfs tank rw'
class Mounts:
    text = ''
    def read_text(self, *a): return self.text
real = setup.Path
setup.Path = lambda p: Mounts() if p == '/proc/self/mountinfo' else real(p)
start = [line.format(7, top, 'ro'), line.format(8, top + '/tank', 'ro'), line.format(9, top + '/.ix-apps', 'rw'), line.format(10, '/setup', 'rw')]
later = [start + [line.format(11, top + '/tank/.zfs/snapshot/a', 'ro')], start + [line.format(13, top + '/.ix-apps/docker/other\u2028app', 'rw')], start + [line.format(12, top + '/New\\\\040pool', 'rw')]]
Mounts.text = '\\n'.join(start)
def tick(_): Mounts.text = '\\n'.join(later.pop(0))
class Stop(BaseException): pass
def stop(code): raise Stop
setup.time.sleep, setup.os._exit = tick, stop
try: setup.stay_read_only()
except Stop: print(len(later), setup.writable_mounts() == {'12': top + '/New pool'})
""")
        self.assertEqual(out.splitlines()[-1], "0 True")
