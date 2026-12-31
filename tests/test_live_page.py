"""Home and live activity with a temporary register and real login cookies."""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from ftc import web
from ftc.common import iso
from ftc.register import Register, control_db


class LivePage(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = state / "ftc.yaml"
        config.write_text(json.dumps(dict(state_dir=str(state), per_document_timeout=900,
                                         collections=[dict(name=n, path="Office/" + n)
                                                      for n in ("Lifts", "Contracts")])), encoding="utf8")
        self.enterContext(patch.dict(os.environ, FTC_CONFIG=str(config), FTC_SETUP=""))
        self.enterContext(patch.object(web, "APP", web.App()))
        self.enterContext(patch.object(web, "GATE", None))
        self.reg = Register(state)
        self.addCleanup(self.reg.con.close)
        con = control_db(state)
        password = web.hash_password("LiftContracts27")
        for user, role, names in (("cleaning", "viewer", "Lifts"), ("manager", "admin", "*")):
            con.execute("INSERT INTO users(username,pw_hash,role,collections) VALUES (?,?,?,?)",
                        (user, password, role, names))
        con.commit()
        con.close()
        self.server = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.reg.set_state("heartbeat", dict(ts=iso()))
        self.progress = dict(ts=iso(), phase="reading", collection="Contracts", since=iso(),
                             moved=iso(time.time() - 725), running=[],
                             reading={"Contracts": dict(files=87654, since=iso())})

    def login(self, user):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.request("POST", "/login", urlencode(dict(username=user, password="LiftContracts27")),
                     {"Content-Type": "application/x-www-form-urlencoded"})
        response = conn.getresponse()
        response.read()
        self.assertEqual(response.status, 303)
        self.cookie = response.getheader("Set-Cookie").split(";")[0]
        conn.close()

    def get(self, path, status=200):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.request("GET", path, headers={"Cookie": self.cookie})
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        self.assertEqual(response.status, status, path)
        return body

    def test_reader(self):
        self.login("cleaning")
        self.get("/live", 403)
        self.get("/live?after=0", 403)
        self.reg.set_state("heartbeat", dict(ts=iso(), queue=98765, paused=True,
                                             current=dict(collection="Contracts", path="Cleaning.pdf")))
        self.reg.set_state("progress", self.progress)
        for paused in (True, False):
            hb = self.reg.get_state("heartbeat")
            self.reg.set_state("heartbeat", dict(hb, paused=paused))
            page = self.get("/")
            for private in ("Contracts", "Cleaning.pdf", "87,654", "98,765", "No progress"):
                self.assertNotIn(private, page)

    def test_progress_and_fallback(self):
        self.login("manager")
        self.assertIn("Up to date", self.get("/"))
        self.assertIn("Up to date", self.get("/live"))
        self.reg.set_state("progress", self.progress)
        home = self.get("/")
        self.assertNotIn("Up to date", home)
        self.assertIn("reading files, 87,654 so far", home)
        self.assertIn("No progress for 12 minutes", home)
        self.progress.update(phase="converting", running=[
            dict(id=17, collection="Contracts", path="<script>Lift.pdf", page=4, pages=12, since=iso())])
        self.reg.set_state("progress", self.progress)
        page = self.get("/live")
        page = page[page.index("<main"):page.index("</main>")]      # the frame around it has the sign out button
        for forbidden in ("<form", "<input", "/command", "<script>Lift"):
            self.assertNotIn(forbidden, page)
        for expected in ("&lt;script&gt;Lift.pdf", "page 4 of 12", "No progress for 12 minutes", "about 15 min"):
            self.assertIn(expected, page)

    def test_duration(self):
        self.assertEqual([web.duration(s) for s in (0, 59, 134, 3600, 7260)], ["0 s", "59 s", "2 min 14 s", "1 h", "2 h 1 min"])

    def test_long_reading_is_not_overdue(self):
        long_ago = iso(time.time() - 9000)
        for name in ("Lifts", "Contracts"):
            self.reg.set_state(f"scan:Office/{name}", dict(since=long_ago, error="Scan interrupted"))
        self.progress["moved"] = iso()
        self.login("manager")
        self.assertIn("overdue", self.get("/"))
        self.reg.set_state("progress", self.progress)
        self.assertNotIn("overdue", self.get("/"))
        self.reg.set_state("scan:Office/Lifts", dict(since=long_ago, error="folder not found"))
        self.assertIn("overdue", self.get("/"))                 # a real problem stays visible
        self.reg.set_state("scan:Office/Lifts", dict(since=long_ago, error=None))
        self.progress["moved"] = iso(time.time() - 700)
        self.reg.set_state("progress", self.progress)
        self.assertIn("overdue", self.get("/"))                 # and so does a reading that stands still

    def test_updates(self):
        self.login("manager")
        for invalid in ("", "-1", "1.5", "1&after=2", "9223372036854775808"):
            self.get("/live?after=" + invalid, 400)
        self.reg.event("converted", "Lift.pdf")
        self.reg.event("new", "Cleaning.pdf")
        self.reg.event("converted", "<script>Contract.pdf")
        log = json.loads(self.get("/live?after=1"))["log"]
        self.assertNotIn("Lift.pdf", log)
        self.assertNotIn("Cleaning.pdf", log)
        self.assertIn("&lt;script&gt;Contract.pdf", log)
        for i in range(300):
            self.reg.event("converted", f"Lift {i:03}.pdf")
        for _ in range(2000):
            self.reg.con.execute("INSERT INTO events(ts,level,action,detail) VALUES (?,'INFO','new','x')", (iso(),))
        self.reg.con.commit()
        first = json.loads(self.get("/live?after=3"))
        second = json.loads(self.get(f"/live?after={first['last']}"))
        self.assertEqual((first["log"] + second["log"]).count("<li"), 300)      # none is left out
        self.assertEqual(second["last"], 2303)                                  # and the new ones are not looked at again
        self.assertEqual(self.get("/live").count("<time>"), 200)

    def test_estimate(self):
        con = self.reg.con
        con.execute("INSERT INTO files(collection,rel_path,share_rel) VALUES ('Contracts','Lift.pdf','Office/Lift.pdf')")
        now = time.time()
        for i in range(20):
            if i == 19:
                self.assertIsNone(web.time_left_text(self.reg, "Contracts", dict(phase="idle")))
            con.execute("INSERT INTO events(ts,level,action,collection,detail) VALUES (?,'INFO','converted','Contracts','')",
                        (iso(now - i * 60),))
        self.assertIsNone(web.time_left_text(self.reg, "Contracts", self.progress))
        self.assertEqual(web.time_left_text(self.reg, "Contracts", dict(phase="idle")), "about 1 min left")
