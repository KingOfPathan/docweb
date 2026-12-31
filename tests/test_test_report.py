"""1.17.0: DocWeb tests itself and writes one report without names."""
import http.client
import re
import shutil
import threading
import time
import tokenize
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

import sys
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import test_live_page as live                       # noqa: E402
from test_regression import Env, backdate_tree      # noqa: E402

from ftc import assess, trial, web, worker          # noqa: E402
from ftc.common import VERSION, iso                 # noqa: E402
from ftc.register import control_db                 # noqa: E402

GOOD = [{"name": n, "ok": True, "seconds": 0.2, "problem": ""} for n in ("PDF with text", "Word")]


def ask(con):
    con.execute("INSERT INTO commands (created, username, command, args) VALUES (?, 'manager', 'self_test', '{}')", (iso(),))
    con.commit()
    return con.execute("SELECT MAX(id) FROM commands").fetchone()[0]


class OldPython(unittest.TestCase):
    @unittest.skipUnless(hasattr(tokenize, "FSTRING_START"), "this Python finds it by itself")
    def test_f_strings_that_python_3_11_can_read(self):
        """The image has Python 3.11. Newer ones allow the same quotes, a backslash or a new line inside {}, and hide the mistake."""
        bad = []
        for file in sorted((HERE.parent / "ftc").glob("*.py")) + sorted((HERE.parent / "deploy").glob("*.py")):
            inside = []
            with open(file, "rb") as f:
                for t in tokenize.tokenize(f.readline):
                    if t.type == tokenize.FSTRING_END:
                        inside.pop()
                    elif inside and t.type != tokenize.FSTRING_MIDDLE:
                        if "\\" in t.string or any(q in t.string for q in inside) or t.type in (tokenize.NL, tokenize.COMMENT) and len(inside[-1]) == 1:
                            bad.append(f"{file.name}:{t.start[0]}")
                    if t.type == tokenize.FSTRING_START:
                        inside.append(t.string.lstrip("rRfFbB"))
        self.assertEqual(bad, [])


class InWorker(Env):
    def command(self, w, number):
        return dict(w.ctl.execute("SELECT * FROM commands WHERE id=?", (number,)).fetchone())

    def until(self, w, number):
        for _ in range(100):
            w._trial_due = 0
            w.look_after_trial()
            if self.command(w, number)["status"] not in ("pending", "running"):
                return
            time.sleep(0.05)
        self.fail("the trial did not end")

    def test_trial_runs_beside_a_long_document(self):
        """The request is answered while a document is still being converted, and it does not end the batch."""
        (self.src / "Lift.html").write_text("<p>Lift</p>")
        backdate_tree(self.shares)
        w = self.worker()
        w.looping = True
        w.scan_all()
        w.reg.set_state("next_scan", time.time() + 900)
        number, answered = ask(w.ctl), threading.Event()
        self.assertFalse(w.command_waits())

        real = w.convert

        def slow(*a):
            answered.wait(20)
            return real(*a)

        def files(cfg, folder):
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            return GOOD

        beat = w.beat

        def beat_and_look():
            w._trial_due = 0
            beat()
            if self.command(w, number)["status"] == "done":
                answered.set()
        with mock.patch.object(w, "convert", slow), mock.patch.object(trial, "run", files), mock.patch.object(w, "beat", beat_and_look):
            w.process_batch()
        self.assertTrue(answered.is_set())
        self.assertEqual(w.reg.get_state("trial")["files"], GOOD)
        self.assertEqual(w.reg.get_state("trial")["id"], number)
        self.assertEqual(w.reg.counts(), {"success": 1})

    def test_a_trial_that_ends_the_worker_is_not_started_again(self):
        w = self.worker()
        number, hold = ask(w.ctl), threading.Event()
        self.addCleanup(hold.set)
        with mock.patch.object(trial, "run", side_effect=lambda *a: hold.wait(20) and GOOD) as run:
            w.look_after_trial()
            self.assertEqual(self.command(w, number)["status"], "running")
            again = self.worker()
            again.look_after_trial(first=True)
            again.look_after_trial()
            self.assertEqual(run.call_count, 1)
        self.assertEqual((self.command(w, number)["status"], self.command(w, number)["result"]), ("error", "the worker ended during the trial"))

    def test_request_is_marked_before_the_trial_starts(self):
        """What another connection sees at the start is what a new worker finds after a sudden end."""
        w, seen = self.worker(), []
        number = ask(w.ctl)

        def start(*a, **k):
            con = control_db(self.state, readonly=True)
            seen.append(con.execute("SELECT status FROM commands WHERE id=?", (number,)).fetchone()[0])
            con.close()
            return mock.Mock()
        with mock.patch.object(worker.threading, "Thread", side_effect=start):
            w.look_after_trial()
        self.assertEqual(seen, ["running"])
        w.trial["end"] = 0                          # it never ends: no second one beside it, both requests get an answer
        later = ask(w.ctl)
        with mock.patch.object(worker.threading, "Thread") as thread:
            w._trial_due = 0
            w.look_after_trial()
            self.assertEqual([self.command(w, n)["status"] for n in (number, later)], ["error", "error"])
            w.trial["files"] = GOOD                 # it ended after all: the next one may start
            for _ in range(2):
                w._trial_due = 0
                w.look_after_trial()
            self.assertFalse(thread.called)
            ask(w.ctl)
            w._trial_due = 0
            w.look_after_trial()
            self.assertTrue(thread.called)

    def test_no_room_and_no_facts_still_end(self):
        w = self.worker()
        number = ask(w.ctl)
        with mock.patch.object(w, "tmp_room", side_effect=worker.TmpFull()), mock.patch.object(worker.errorlog, "room", side_effect=OSError("x")):
            self.until(w, number)
        found = w.reg.get_state("trial")
        self.assertEqual(found["files"], [])
        part = assess.Part("Live trial")
        assess.live_trial(part, found, None)
        self.assertEqual(part.state, assess.LOOK)
        self.assertIn("temporary space is in use", part.lines[0])

    def test_an_error_in_the_trial_is_a_result(self):
        w = self.worker()
        number = ask(w.ctl)
        with mock.patch.object(trial, "run", side_effect=RuntimeError("no room")):
            self.until(w, number)
        self.assertEqual(w.reg.get_state("trial")["files"][0]["problem"], "RuntimeError: no room")
        self.assertIn("live trial", (self.state / "logs/worker-errors.jsonl").read_text("utf8"))

    def test_real_trial_leaves_shares_and_library_alone(self):
        w = self.worker()
        before = [sorted(p.rglob("*")) for p in (self.shares, self.library)]
        self.until(w, ask(w.ctl))
        self.assertEqual([f["ok"] for f in w.reg.get_state("trial")["files"]], [True] * 5)
        self.assertEqual([sorted(p.rglob("*")) for p in (self.shares, self.library)], before)


class Page(unittest.TestCase):
    setUp_, login, get = live.LivePage.setUp, live.LivePage.login, live.LivePage.get
    NAMES = ("Marble Tower", "Ground floor", "Lift contract", "Offer from Lina", "Contracts", "Rooftop", "cleaning", "manager", "مصعد", "Office/")

    def setUp(self):
        self.setUp_()
        self.state = Path(web.APP.state)
        self.shares = self.state / "shares"
        for name in ("Lifts", "Contracts"):
            (self.shares / "Office" / name).mkdir(parents=True)
        web.APP.cfg.update(shares_root=str(self.shares), library_root=str(self.shares), company="Marble Tower")
        self.enterContext(mock.patch.dict(web.TEST, clear=True))
        for times in web.PAGE_TIMES.values():
            times.clear()
        plenty = shutil._ntuple_diskusage(100 * 2**30, 50 * 2**30, 50 * 2**30)
        self.enterContext(mock.patch.object(assess.shutil, "disk_usage", return_value=plenty))
        self.reg.set_state("heartbeat", dict(ts=iso(), version=VERSION))
        for name in ("Lifts", "Contracts"):
            self.reg.set_state("scan:Office/" + name, dict(complete=iso(), error=None))

    def look(self, trial_=None, why=None):
        trial_ = trial_ or (None if why else {"id": 1, "files": GOOD})
        parts = assess.look(web.APP.cfg, trial_, why, {k: list(v) for k, v in web.PAGE_TIMES.items() if v}, 0, iso())
        return {p.name: p for p in parts}

    def document(self, path, **fields):
        return self.reg.upsert("Contracts", path, **{**dict(ext=Path(path).suffix, size=9, mtime=1.0, sha256=path,
                                                            share_rel="Office/Contracts/" + path, status="success"), **fields})

    def post(self, path, token):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.request("POST", path, urlencode(dict(csrf=token)), {"Cookie": self.cookie, "Content-Type": "application/x-www-form-urlencoded"})
        answer = conn.getresponse()
        answer.read()
        conn.close()
        return answer.status

    def token(self):
        return re.search(r"name='csrf' value='([^']+)'", self.get("/"))[1]

    def test_all_well(self):
        parts = self.look()
        self.assertEqual({n: (p.state, p.lines) for n, p in parts.items() if p.state != assess.OK}, {})
        self.assertEqual(assess.verdict(parts.values()), (assess.OK, "Everything works"))
        self.assertNotIn("could not be looked at", str([p.lines for p in parts.values()]))

    def test_what_is_stuck(self):
        old = iso(time.time() - 3 * 86400)
        self.document("Lift.pdf", status="queued", first_seen=old)
        self.reg.con.execute("UPDATE files SET updated=?", (old,))
        self.reg.con.commit()
        self.reg.set_state("progress", dict(phase="converting", moved=iso(time.time() - 1000), reading={}, running=[
            dict(id=1, collection="Contracts", path="Lift.pdf", since=iso(time.time() - 1500), page=14, pages=80, page_since=iso(time.time() - 1000))]))
        part = self.look()["Conversion"]
        self.assertEqual((part.state, part.short), (assess.STUCK, "No progress at all for 16 min"))
        text = "\n".join(part.lines)
        self.assertIn("page 14 of 80, on this page for 16 min", text)
        self.assertIn("1 document waiting for more than a day", text)

    def test_missing_search_is_a_problem_only_with_documents(self):
        self.assertEqual(self.look()["Web page and search"].state, assess.OK)
        self.document("Lift.pdf")
        self.assertEqual(self.look()["Web page and search"].state, assess.LOOK)

    def test_paused_is_not_stuck(self):
        self.document("Lift.pdf", status="queued")
        self.reg.con.execute("UPDATE files SET updated=?", (iso(time.time() - 3 * 86400),))
        self.reg.con.commit()
        self.reg.set_state("heartbeat", dict(ts=iso(), version=VERSION, paused=True))
        self.reg.set_state("progress", dict(phase="paused", moved=iso(time.time() - 90000)))
        parts = self.look()
        self.assertEqual((parts["Conversion"].state, parts["Reading service"].state), (assess.OK, assess.LOOK))

    def test_waiting_that_is_right_and_waiting_that_is_not(self):
        old = iso(time.time() - 3 * 86400)
        ids = {s: self.document(s + ".pdf", status=s) for s in ("queued", "deferred", "retry")}

        def put(status, **fields):
            self.reg.con.execute("UPDATE files SET status='success', last_success=NULL")
            self.reg.con.execute("UPDATE files SET status=?, " + ", ".join(f"{k}=?" for k in fields) + " WHERE rel_path=?",
                                 (status, *fields.values(), status + ".pdf"))
            self.reg.con.commit()
            return self.look()["Conversion"].state
        self.assertEqual(len(ids), 3)
        self.assertEqual(put("queued", first_seen=old, updated=iso()), assess.OK)               # asked for again a moment ago
        self.assertEqual(put("queued", first_seen=old, updated=old), assess.STUCK)
        self.assertEqual(put("queued", first_seen=old, updated=iso(), last_error="waits for 300 MB of temporary space"), assess.STUCK)
        self.reg.con.execute("UPDATE files SET last_error=NULL")
        self.assertEqual(put("deferred", first_seen=old, updated=iso(time.time() - 1.2 * 86400)), assess.OK)
        self.assertEqual(put("deferred", first_seen=old, updated=old), assess.LOOK)
        self.assertEqual(put("retry", next_try=iso(time.time() + 900)), assess.OK)
        self.assertEqual(put("retry", next_try=old), assess.LOOK)

    def test_space_where_the_copies_really_are(self):
        self.reg.set_state("library_at:Contracts", "Office/Lifts")
        full = str(self.shares / "Office/Lifts")
        with mock.patch.object(assess.shutil, "disk_usage", side_effect=lambda p: shutil._ntuple_diskusage(2**40, 0, 2**20 if str(p) == full else 2**39)):
            part = self.look()["Storage"]
        self.assertEqual((part.state, part.short), (assess.STUCK, "No space left for: text copies"))

    def test_strange_values_stay_out_of_the_file(self):
        self.reg.set_state("heartbeat", dict(ts=iso(), version=VERSION, config_errors=["collection Rooftop is refused"]))
        self.reg.set_state("scan:Office/Contracts", dict(complete=iso(), error="no 'Rooftop garden' ![x](https://example.invalid/a)"))
        self.document("Lift offer.pdf", status="failed", last_error="Lift offer.pdf: bad `code` in \"Rooftop\"")
        for value, shown in (("19:00-07:00", "19:00-07:00"), ("2001:1234::42", "not valid"), (None, "not valid")):
            self.assertEqual(assess.window({"ocr_window": value}), shown)
        web.APP.cfg["ocr_window"] = "Rooftop"
        parts = list(self.look().values())
        self.assertIn("Rooftop is refused", str([p.lines for p in parts]))
        text = assess.report(web.APP.cfg, parts, iso())
        self.assertNotIn("rooftop", text.lower())
        self.assertRegex(text, r"`no name-\w{8} !\[x\]\([^`\n]*`")
        self.assertIn("hours for long scans not valid", text)

    def test_no_thread_left_is_not_a_test_for_ever(self):
        self.login("manager")
        token = self.token()
        handler = mock.Mock()
        handler.queue_command = lambda s, *a: ask(control_db(self.state))
        with mock.patch.object(web.threading, "Thread", side_effect=RuntimeError("can't start new thread")), self.assertRaises(RuntimeError):
            web.Handler.test_run(handler, {"username": "manager"})
        self.assertTrue(token)
        self.assertFalse(web.TEST)

    def test_service_folders_and_space(self):
        self.reg.set_state("heartbeat", dict(ts=iso(time.time() - 4000), version="1.0.0"))
        shutil.rmtree(self.shares / "Office/Contracts")
        self.reg.set_state("retire_hold:Lifts", dict(count=40, ts=iso()))
        (self.state / "logs").mkdir()
        (self.state / "logs/ftc-2026-12.log").write_text("".join(
            f"{iso(time.time() - n * 3600)[:16].replace('T', ' ')}:00,000 INFO DocWeb 1.17.0 worker started. Tools: x\n" for n in range(9, 0, -1)), "utf8")
        with mock.patch.object(assess.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(2**40, 2**40, 2**20)):
            parts = self.look(why=(assess.STUCK, "The live trial could not start"))
        self.assertEqual({n for n, p in parts.items() if p.state == assess.STUCK},
                         {"Reading service", "Live trial", "Collections and folders", "Storage"})
        self.assertIn("Started 9 times", str(parts["Reading service"].lines))
        self.assertIn("40 files", str(parts["Collections and folders"].lines))

    def test_equal_failures_are_counted_together(self):
        for n in range(4):
            self.document(f"Lift {n}.pdf", status="failed", last_error=f"Lift {n}.pdf: page {n} has no text")
        parts = self.look()
        line, = [x for x in parts["Failures"].lines if "failed" in x]
        self.assertIn("4 x failed, .pdf", line)
        self.assertIn("(document): page 3 has no text", line)
        self.assertEqual(parts["Collections and folders"].state, assess.LOOK)

    def test_slow_page_and_broken_search(self):
        web.PAGE_TIMES["/documents"].extend([4.0, 5.0, 0.1])
        folder = self.state / "register/search"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{web.APP.cfg['collections'][0]['slug']}.db").write_bytes(b"not a database" * 99)
        lines = str(self.look()["Web page and search"].lines)
        self.assertIn("The page /documents is slow", lines)
        self.assertIn("Search does not work in", lines)

    def test_one_broken_part_leaves_the_rest(self):
        with mock.patch.object(assess, "storage", side_effect=OSError("gone")):
            parts = self.look()
        self.assertIn("could not be looked at", parts["Storage"].short)
        self.assertEqual(parts["System"].state, assess.OK)
        (self.state / "register/register.db").write_bytes(b"nonsense" * 999)
        self.assertEqual(self.look()["Register"].state, assess.STUCK)

    def test_no_name_in_the_file_but_on_the_page(self):
        self.document("Ground floor/Lift contract (Offer from Lina).pdf", status="failed", duration=70, last_success=iso(),
                      last_error="cannot open /tmp/x/Lift contract (Offer from Lina).pdf of Marble Tower")
        self.document("مصعد.docx", status="corrupt", last_error="bad: Rooftop plan.docx")
        self.reg.set_state("progress", dict(phase="converting", moved=iso(), reading={}, running=[
            dict(id=1, collection="Contracts", path="Ground floor/Lift contract (Offer from Lina).pdf", since=iso())]))
        self.reg.set_state("library_problem:Contracts", "Contracts: /mnt/tank/Rooftop/Text is not there")
        self.reg.set_state("scan:Office/Contracts", dict(since=iso(), error=f"[Errno 5] error: '{self.shares}/Office/Contracts/Rooftop'"))
        self.login("manager")
        with mock.patch.object(web, "TEST_WAIT", 0):
            self.assertEqual(self.post("/test/run", self.token()), 303)
            for _ in range(100):
                if web.TEST.get("done"):
                    break
                time.sleep(0.05)
        self.assertIsNone(web.TEST.get("problem"))
        page = self.get("/test")
        self.assertIn("Lift contract (Offer from Lina).pdf", page)
        self.assertIn("href='/doc?id=1'", page)
        self.assertNotRegex(page, "[\x01\x02\x03]")
        text = self.get("/test/report")
        for name in self.NAMES:
            self.assertNotIn(name.lower(), text.lower(), name)
        self.assertNotRegex(text, "[\x01\x02\x03]")
        self.assertRegex(text, r"document 1 \(name-[0-9a-f]{8}\(pdf\)\)")
        self.assertIn("did not answer within", text)

    def test_only_administrators_and_one_at_a_time(self):
        self.login("cleaning")
        self.get("/test", 403)
        self.get("/test/report", 403)
        self.assertEqual(self.post("/test/run", self.token()), 403)
        self.assertFalse(web.TEST)
        self.login("manager")
        self.assertIn("Run the test", self.get("/test"))
        self.assertEqual(self.post("/test/run", "wrong"), 403)
        with mock.patch.object(web, "run_test"):
            for _ in range(3):
                self.post("/test/run", self.token())
        self.assertIn("The test is running", self.get("/test"))
        con = control_db(self.state)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 1)
        con.close()

    def test_answer_of_the_reading_service(self):
        con = control_db(self.state)
        number = ask(con)
        self.reg.set_state("trial", {"id": number, "since": iso(time.time() - 90), "files": []})       # an older answer does not count
        threading.Timer(0.3, lambda: live.Register(self.state).set_state("trial", {"id": number, "since": iso(), "files": GOOD})).start()
        web.run_test(number)
        self.assertEqual({p.name: p.short for p in web.TEST["parts"]}["Live trial"], "2 made-up documents read correctly")
        con.execute("UPDATE commands SET status='error', result='the worker ended during the trial'")
        con.commit()
        con.close()
        self.reg.set_state("trial", None)
        web.run_test(number)
        self.assertIn("the worker ended during the trial", str([p.lines for p in web.TEST["parts"]]))


if __name__ == "__main__":
    unittest.main()
