"""1.15.0: every error is written down in full, and an administrator can download all of it, with or without names."""
import csv
import http.client
import io
import json
import re
import subprocess
import sys
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import test_live_page as live                       # noqa: E402
from test_regression import Env, backdate_tree      # noqa: E402

from ftc import errorlog, extract, web              # noqa: E402
from ftc.register import control_db                 # noqa: E402


def entries(file):
    return [json.loads(line) for line in file.read_text("utf8").splitlines()]


class Worker(Env):
    def setUp(self):
        super().setUp()
        errorlog._SAME.clear()

    def test_failed_document(self):
        (self.src / "Lift contract.html").write_text("<p>Lift</p>")
        backdate_tree(self.shares)
        w = self.worker()
        broken = subprocess.CalledProcessError(3, ["/usr/bin/pandoc", "-f", "html"], b"text of the document", b"pandoc: no space left")
        with mock.patch.object(extract, "run", side_effect=broken):
            w.run_once()
        e, = entries(self.state / "logs/worker-errors.jsonl")
        self.assertRegex(e["number"], r"^W\d{6}-\d{6}-[0-9a-f]{4}$")
        self.assertEqual((e["path"], e["type"], e["step"], e["attempt"], e["next"]),
                         ("Lift contract.html", ".html", "read the document", 1, "tried again later"))
        self.assertEqual((e["program"]["program"], e["program"]["exit_code"], e["program"]["message"]), ("pandoc", 3, "pandoc: no space left"))
        self.assertIn("extract_pandoc", e["traceback"])
        self.assertIn("per_file_timeout", e["limits"])
        self.assertNotIn("text of the document", json.dumps(e))

    def test_other_steps(self):
        (self.src / "Lift.html").write_text("<p>Lift</p>")
        (self.src / "Broken.docx").write_bytes(b"not a document")
        backdate_tree(self.shares)
        w = self.worker()
        with mock.patch.object(w, "publish_index", side_effect=OSError(28, "No space left on device")):
            w.run_once()
        with mock.patch.object(w, "_scan", side_effect=RuntimeError("the folder went away")):
            w.scan_all()
        found = {(e["step"], e["error"].split(":")[0]) for e in entries(self.state / "logs/worker-errors.jsonl")}
        self.assertEqual(found, {("write the copies and the search index", "[Errno 28] No space left on device"),
                                 ("read the document", "not a valid Office file"), ("read the folders", "the folder went away")})

    def test_equal_errors_stay_short_and_the_file_small(self):
        folder = self.state / "logs"
        folder.mkdir(exist_ok=True)

        def fail(n):
            try:
                raise ValueError(f"page {n}")
            except ValueError as e:
                return errorlog.record(folder, "worker", e, document=n)
        numbers = [fail(n) for n in range(30)]
        got = entries(folder / "worker-errors.jsonl")
        self.assertEqual([e["document"] for e in got], list(range(30)))
        self.assertIn("traceback", got[19])
        self.assertEqual((got[29].get("traceback"), got[29]["same_as"]), (None, numbers[0]))
        with mock.patch.object(errorlog, "FILE_BYTES", 2000):
            for n in range(100):
                fail(n)
        self.assertEqual(sorted(p.name for p in folder.glob("*.jsonl*")), ["worker-errors.jsonl", "worker-errors.jsonl.1"])
        self.assertLess((folder / "worker-errors.jsonl").stat().st_size, 4000)

    def test_a_full_disk_is_no_second_error(self):
        with mock.patch.object(errorlog, "append", side_effect=OSError(28, "full")), self.assertLogs("ftc"):
            self.assertTrue(errorlog.record(self.state, "worker", ValueError("x")))


class Download(unittest.TestCase):
    setUp_, login, get = live.LivePage.setUp, live.LivePage.login, live.LivePage.get
    # nothing of this may be found in a file without names
    NAMES = ("Marble Tower", "Ground floor", "Lift contract", "Offer from Lina", "Contracts", "Rooftop", "cleaning", "manager", "مصعد")

    def setUp(self):
        self.setUp_()
        errorlog._SAME.clear()
        self.state = Path(web.APP.state)
        (self.state / "logs").mkdir()
        (self.state / "logs/ftc-2026-12.log").write_text(
            "2026-12-23 10:00:00,000 INFO DocWeb worker started\n"
            "2026-12-23 10:01:00,000 ERROR cannot read /shares/Office/Contracts/Ground floor/Rooftop plan.xyz\n"
            "2026-12-23 10:02:00,000 ERROR skipped Rooftop list.pdf\n", "utf8")
        row = self.reg.upsert("Contracts", "Ground floor/Lift contract (Offer from Lina).pdf", ext=".pdf", size=9, mtime=1.0, sha256="a",
                              share_rel="Office/Contracts/Ground floor/Lift contract (Offer from Lina).pdf", status="failed", attempts=3,
                              last_error="cannot open Lift contract (Offer from Lina).pdf")
        self.reg.upsert("Contracts", "مصعد.docx", ext=".docx", size=9, mtime=1.0, sha256="b", share_rel="Office/Contracts/مصعد.docx",
                        status="success_with_warnings", warnings=["page 2"])
        self.reg.event("error", "Ground floor/Lift contract (Offer from Lina).pdf: failed", "ERROR", "Contracts", row["id"])
        self.reg.event("command", "rescan by manager: ok")
        self.reg.set_state("unnamed:Contracts", ["Rooftop\\xff"])
        try:
            raise OSError(5, "Input/output error", "/tmp/x1/Lift contract (Offer from Lina).pdf")
        except OSError as e:
            errorlog.record(self.state / "logs", "worker", e, collection="Contracts", document=row["id"],
                            path="Ground floor/Lift contract (Offer from Lina).pdf")
        con = control_db(self.state)
        con.execute("INSERT INTO audit (ts,username,ip,action,detail) VALUES ('2026','manager','10.0.0.7','search','secret-word')")
        con.execute("INSERT INTO commands (created,username,command,args,status,result) VALUES ('2026','manager','rescan','{}','done','ok')")
        con.execute("INSERT INTO sessions VALUES ('session-token','manager','csrf-token','2026','2026')")
        con.commit()
        self.hashes = [r[0] for r in con.execute("SELECT pw_hash FROM users")]
        con.close()
        web.APP.cfg["company"] = "Marble Tower"
        self.enterContext(mock.patch.object(web.APP, "reload", lambda: None))
        self.login("manager")

    def zip(self, names):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=60)
        conn.request("GET", f"/errorlog?names={names}", headers={"Cookie": self.cookie})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "application/zip"), data[:300])
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIsNone(z.testzip())
        return {n: z.read(n).decode("utf8") for n in z.namelist()}

    def test_everything(self):
        got = self.zip("yes")
        self.assertLessEqual({"SUMMARY.md", "errors.jsonl", "documents.csv", "events.csv", "worker.log", "runs.csv", "commands.csv", "state.json",
                              "settings.yaml", "system.json", "MISSING.md"}, set(got))
        self.assertIn("Do not post it publicly", got["SUMMARY.md"][:300])
        self.assertIn("OSError test_error_log.py", got["SUMMARY.md"])
        self.assertIn("Lift contract (Offer from Lina).pdf", got["documents.csv"])
        self.assertIn("Traceback", got["errors.jsonl"])
        # both are not there in this test, and that is said. Nothing else may be missing
        self.assertEqual(re.findall(r"^- (\S+): \w+Error", got["MISSING.md"], re.M), ["web.log", "packages.txt"])
        self.assertIn("Ground floor", got["events.csv"])
        self.assertIn("rescan", got["commands.csv"])
        everything = "\n".join(got.values())
        for secret in ("secret-word", "session-token", "csrf-token", "10.0.0.7", "manager", *self.hashes, live.web.SETUP_CODE or "no-code"):
            self.assertNotIn(secret, everything)

    def test_without_names(self):
        got = self.zip("no")
        for name in self.NAMES:
            for file, text in got.items():
                self.assertNotIn(name.casefold(), text.casefold(), file)
        self.assertIn("Without names", got["SUMMARY.md"][:300])
        entry = json.loads(got["errors.jsonl"])
        code = re.search(r"name-[0-9a-f]{8}\(pdf\)", entry["path"])[0]
        self.assertIn(code, entry["traceback"])                     # the same file can be followed
        self.assertIn(code, got["documents.csv"])
        self.assertIn(code, self.zip("no")["events.csv"])           # also in the next file
        self.assertIn("2026-12-23 10:01:00,000 ERROR cannot read /shares/", got["worker.log"])
        self.assertRegex(got["worker.log"], r"10:02:00,000 ERROR name-\w+\(pdf\)")

    def test_without_names_also_what_no_list_knows(self):
        """Found by the second reviewer: each of these slipped through."""
        self.reg.upsert("FormerGroup", "Strasse/Straße 9.pdf", ext=".pdf", size=9, mtime=1.0, sha256="c", share_rel="Old/Strasse/Straße 9.pdf", status="failed", last_error="x")
        self.reg.upsert("Contracts", "1234/status.pdf", ext=".pdf", size=9, mtime=1.0, sha256="d", share_rel="Office/Contracts/1234/status.pdf", status="failed", last_error="Straße 9 is broken")
        self.reg.event("scan_incomplete", "RareFloor/Annex: no access", "ERROR", "OtherGroup")
        self.reg.event("error", "from fe80::1234:5678 at 10:00:00", "ERROR")
        con = control_db(self.state)
        con.execute("INSERT INTO users(username,pw_hash,role,collections) VALUES ('Tower.Lina','x','viewer','*')")
        con.execute("INSERT INTO commands (created,username,command,args,status,result) VALUES ('2026','Tower.Lina','set_collections',?,'done','ok')",
                    (json.dumps({"collections": [{"name": "SecretWing", "exclude": ["HiddenDrafts/*"]}], "pwd": "opensesame"}),))
        con.commit()
        con.close()
        with open(self.state / "logs/ftc-2026-12.log", "a", encoding="utf8") as f:
            f.write("Lift contract (Offer from Lina).pdf failed\n")
        cfg = web.APP.cfg["collections"][0]
        cfg.update(library_at="/library/SecretVault", exclude=["HiddenDrafts/*"])
        got = self.zip("no")
        for name in ("FormerGroup", "OtherGroup", "Straße", "Strasse", "RareFloor", "Annex", "lina", "SecretWing", "HiddenDrafts", "SecretVault",
                     "opensesame", "fe80:", "Lift contract"):
            for file, text in got.items():
                self.assertNotIn(name.lower(), text.lower(), file)
        self.assertIn("10:00:00", got["events.csv"])
        rows = list(csv.DictReader(io.StringIO(got["documents.csv"])))
        self.assertLessEqual({"id", "collection", "rel_path", "status", "last_error"}, set(rows[0]))      # a file named status.pdf is there
        self.assertIn("failed", {r["status"] for r in rows})
        self.assertNotIn("1234/", got["documents.csv"])
        self.assertIn("Look through the files", got["SUMMARY.md"])

    def test_secrets_and_addresses_are_in_neither_file(self):
        web.APP.cfg.update(password="opensesame", api_token=987123456789)
        self.reg.event("error", "from ::1, fe80::1, client:2001:db8::7, [::8]:80, ::ffff:192.0.2.1, aa:bb:cc:dd:ee:ff, client_192.0.2.10 and 192.0.2.10 at 10:20:30", "ERROR")
        for names in ("yes", "no"):
            text = "".join(self.zip(names).values())
            for secret in ("opensesame", "987123456789", "::1", "fe80:", "db8:", "::8", ".0.2.1", "bb:cc"):      # with a colon, codes are random letters a to f too
                self.assertNotIn(secret, text, names)
            self.assertIn("at 10:20:30", text)

    def test_nonsense_in_the_register(self):
        self.reg.set_state("heartbeat", "not a heartbeat")
        self.reg.set_state("long", ["x" * 100] * 1000)
        got = self.zip("no")
        self.assertIn("register_error", got["SUMMARY.md"])
        self.assertIn("too long", got["state.json"])

    def test_reader_gets_nothing(self):
        self.login("cleaning")
        self.get("/errorlog?names=no", 403)

    def test_damaged_register(self):
        self.reg.con.close()
        (self.state / "register/register.db").write_bytes(b"broken" * 1000)
        with mock.patch.object(web.Handler, "page"):
            with open(self.state / "x.zip", "w+b") as f:
                errorlog.write_zip(web.APP.cfg, f, False)
                got = zipfile.ZipFile(f)
                self.assertIn("the register: DatabaseError", got.read("MISSING.md").decode())
                self.assertIn("traceback", got.read("errors.jsonl").decode())
                text = got.read("worker.log").decode() + got.read("errors.jsonl").decode()
                for name in ("Rooftop", "Lift contract", "Ground floor"):
                    self.assertNotIn(name, text)

    def test_web_error_has_a_number_and_not_the_words(self):
        with mock.patch.object(web.Handler, "named", side_effect=RuntimeError("near lift time: no such thing")):
            page = self.get("/search?q=lift+time", 500)
        number = re.search(r"number (B?W\d{6}-\d{6}-[0-9a-f]{4})", page)[1]
        entry = entries(self.state / "control/web-errors.jsonl")[-1]
        self.assertEqual((entry["number"], entry["step"], entry["error"]), (number, "/search", "near (hidden): no such thing"))
        self.assertNotIn("lift", json.dumps(entry).lower())
        self.assertIn(number, (self.state / "control/web.log").read_text("utf8"))

    def test_page(self):
        page = self.get("/admin")
        self.assertIn("Download without names", page)
        self.assertIn("Never post that one publicly", page)

    def test_many_documents(self):
        self.reg.con.executemany("INSERT INTO files (collection,rel_path,share_rel,ext,status,last_error) VALUES (?,?,?,?,?,?)",
                                 ((("Contracts", f"Floor {n % 300}/Visit {n} list.pdf", f"Office/Contracts/Floor {n % 300}/Visit {n} list.pdf", ".pdf",
                                    "failed" if n % 10 == 0 else "success", f"cannot open Visit {n} list.pdf") for n in range(32_000))))
        self.reg.con.commit()
        start = time.monotonic()
        self.assertNotIn("Visit", self.zip("no")["documents.csv"])
        self.assertLess(time.monotonic() - start, 30)       # about 2 seconds, and it was minutes with a plain search

    def test_names_in_a_text(self):
        names = errorlog.Names(False, "salt")
        for path in ("Tower/Lift plan (old).pdf", "Tower/Lift plan.pdf", "2026/Lift.pdf"):
            names.add_path(path)
        long, short, one = (names.code(n) for n in ("Lift plan (old).pdf", "Lift plan.pdf", "Lift.pdf"))
        self.assertEqual(names.text("2026: LIFT PLAN (OLD).pdf, Lift plan.pdf, Lift.pdf"), f"2026: {long}, {short}, {one}")
        self.assertNotIn("Lift", names.text("cannot open Lift plan (ol"))
        self.assertEqual(names.text("shift Liftoff"), "shift Liftoff")


if __name__ == "__main__":
    unittest.main()
