"""1.14.0: what the worker says about its work, documents that join the queue in portions, collections that take turns."""
import concurrent.futures
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from test_regression import Env, backdate_tree, make_pdf      # noqa: E402

from ftc import extract                                        # noqa: E402
from ftc.register import Register                              # noqa: E402


class Progress(Env):
    def two(self, contracts=0, lifts=0):
        """A worker with two collections, and how many documents each gets."""
        w = self.worker()
        cols = []
        for name, n in (("Contracts", contracts), ("Lifts", lifts)):
            folder = self.shares / name / "Files"
            folder.mkdir(parents=True)
            for i in range(n):
                (folder / f"{name} {i:04}.eml").write_text(f"Subject: {name} {i}\n\n{name} text {i}\n")
            cols.append(dict(w.cfg["collections"][0], name=name, slug=name.lower(),
                             sources=[dict(w.cfg["collections"][0]["sources"][0], path=f"{name}/Files", label="Files")]))
        w.cfg["collections"] = cols
        backdate_tree(self.shares)
        return w

    def test_collections_take_turns(self):
        w = self.two(contracts=30, lifts=30)
        w.scan_all()
        names = [r["collection"] for r in w.due_rows(8)]
        self.assertEqual(sorted(names), ["Contracts"] * 4 + ["Lifts"] * 4)
        w.reg.con.execute("DELETE FROM files WHERE collection='Lifts' AND id NOT IN (SELECT MIN(id) FROM files WHERE collection='Lifts')")
        w.reg.con.commit()
        rows = w.due_rows(8)
        self.assertEqual(len({r["id"] for r in rows}), 8)      # an empty line does not leave places free
        first = w.due_rows(1)[0]["collection"]
        self.assertEqual(w.due_rows(1)[0]["collection"], first)          # looking is no turn, a started document is
        w.process_batch(limit=1)
        self.assertNotEqual(w.due_rows(1)[0]["collection"], first)       # also over several batches

    def slow_reading(self, w, each):
        """Every file takes a moment, and each(files read so far in Lifts) looks at the state."""
        real = w.between_files

        def look(coll, may_stop):
            real(coll, may_stop)
            time.sleep(0.02)
            if coll["name"] == "Lifts":
                each(w.read["Lifts"]["files"])
        return mock.patch.object(w, "between_files", side_effect=look)

    def test_documents_are_converted_while_a_collection_is_read(self):
        w = self.two(contracts=12, lifts=60)
        w.READ_SLICE, seen = 0, []
        with self.slow_reading(w, lambda n: seen.append((n, w.reg.counts("Lifts").get("success", 0)))):
            w.read_all()
        self.assertTrue(any(done and n < 60 for n, done in seen), seen)
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 60)
        self.assertEqual((w.read, w.running, w._beside), ({}, {}, None))

    def test_a_long_document_does_not_hold_up_the_reading(self):
        w = self.two(contracts=1, lifts=50)
        w.READ_SLICE, go, at_end = 0, threading.Event(), []
        real = w.convert

        def slow(row, *a):
            if row["collection"] == "Contracts":
                go.wait(20)
            return real(row, *a)

        def each(n):
            if n == 50:
                at_end.append([r["collection"] for r in w.running.values()])
                go.set()
        with mock.patch.object(w, "convert", side_effect=slow), self.slow_reading(w, each):
            w.read_all()
        self.assertIn("Contracts", at_end[0])               # all 50 were read while it was still being converted
        self.assertEqual(w.reg.counts("Contracts"), {"success": 1})

    def test_many_quick_documents_do_not_hold_up_the_reading(self):
        w = self.two(contracts=200, lifts=60)
        w.scan(w.collections()[0])                           # 200 of them wait
        w.READ_SLICE, w._slice_due, turns = 0, 0, []
        w.reading = True
        real = concurrent.futures.wait                       # quick: done before anybody looks
        with mock.patch("ftc.worker.cf.wait", side_effect=lambda f, timeout, return_when: real(f, return_when=return_when)), \
                mock.patch.object(w, "convert", side_effect=ValueError("quick")), \
                self.slow_reading(w, lambda n: turns.append(sum(w.reg.con.execute(
                    "SELECT COUNT(*) FROM files WHERE status='retry'").fetchone()))):
            w.scan(w.collections()[1])
        steps = [b - a for a, b in zip(turns, turns[1:])]
        self.assertGreater(turns[-1], 20)
        self.assertLessEqual(max(steps), 4)                  # a few documents, then the next file is read, not 40

    def test_a_document_that_changes_while_it_is_converted_beside_the_reading(self):
        w = self.two(lifts=30)
        w.READ_SLICE, first, real = 0, [], w.convert
        folder = self.shares / "Lifts/Files"

        def change(row, *a):
            out = real(row, *a)
            if not first:
                first.append(row["rel_path"])
                (folder / row["rel_path"]).write_text("Subject: changed\n\nanother text\n")
            return out
        with mock.patch.object(w, "convert", side_effect=change), self.slow_reading(w, lambda n: None):
            w.read_all()
        for _ in range(3):
            w.reg.con.execute("UPDATE files SET next_try='2000-01-01'")
            w.reg.con.commit()
            w.process_batch()
        self.assertEqual(w.reg.counts("Lifts"), {"success": 30})
        self.assertIn("another text", next(self.library.rglob(first[0].replace(".eml", "") + "*.md")).read_text("utf-8"))

    def test_a_restart_goes_on_where_it_was(self):
        w = self.two(lifts=20)
        real, n = w.reg.upsert, []

        def cut(*a, **kw):
            n.append(1)
            if len(n) > 12:
                raise KeyboardInterrupt
            return real(*a, **kw)
        with mock.patch.object(w.reg, "upsert", side_effect=cut), self.assertRaises(KeyboardInterrupt):
            w.scan_all()
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 12)
        with mock.patch("ftc.worker.sha256_file", side_effect=__import__("ftc.common").common.sha256_file) as sha:
            w.scan_all()
        self.assertEqual(sha.call_count, 8)
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 20)

    def test_many_new_documents_do_not_hide_missing_ones(self):
        w = self.two(lifts=15)
        w.cfg.update(retire_guard_min=3, retire_guard_ratio=0.2, retire_guard_max=1000)
        w.scan_all()
        folder = self.shares / "Lifts/Files"
        for f in sorted(folder.iterdir())[:6]:
            f.unlink()
        for i in range(60):
            (folder / f"new {i}.eml").write_text(f"Subject: new\n\nnew {i}\n")
        backdate_tree(self.shares)
        w.scan_all()
        self.assertTrue(w.reg.get_state("retire_hold:Lifts"))
        self.assertNotIn("orphan", w.reg.counts("Lifts"))

    def cut_after(self, w, n):
        """The worker ends after n files of Lifts were read, as with a restart of the app."""
        real, seen = w.between_files, []

        def cut(coll, may_stop):
            real(coll, may_stop)
            seen.append(1)
            if len(seen) > n:
                raise KeyboardInterrupt
        with mock.patch.object(w, "between_files", side_effect=cut), self.assertRaises(KeyboardInterrupt):
            w.scan_all()

    def test_an_interrupted_reading_does_not_weaken_the_guard(self):
        w = self.two(lifts=50)
        w.scan_all()
        folder = self.shares / "Lifts/Files"
        for f in sorted(folder.iterdir())[:15]:
            f.unlink()
        for i in range(100):
            (folder / f"new {i:03}.eml").write_text(f"Subject: new\n\nnew {i}\n")
        backdate_tree(self.shares)
        self.cut_after(w, 134)
        self.assertGreater(sum(w.reg.counts("Lifts").values()), 140)
        w2 = self.worker()
        w2.cfg["collections"] = w.cfg["collections"]
        for _ in range(2):                                   # nor does a second look
            w2.scan_all()
            self.assertTrue(w2.reg.get_state("retire_hold:Lifts"))
            self.assertNotIn("orphan", w2.reg.counts("Lifts"))

    def test_an_interrupted_reading_remembers_a_dataset(self):
        w = self.two(lifts=5)
        w.scan_all()
        inner = self.shares / "Lifts/Files/Inspections"
        inner.mkdir()
        for i in range(3):
            (inner / f"inspection {i}.eml").write_text(f"Subject: i\n\ninspection {i}\n")
        backdate_tree(self.shares)
        real = os.path.ismount
        with mock.patch("os.path.ismount", side_effect=lambda p: str(p) == str(inner) or real(p)):
            self.cut_after(w, 7)                             # before the end of the scan
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 7)
        for f in inner.iterdir():                            # locked: the folder is there, its files are not
            f.unlink()
        w.scan_all()
        self.assertNotIn("orphan", w.reg.counts("Lifts"))
        self.assertTrue(w.reg.get_state("retire_hold:Lifts"))

    def dataset(self, w, name="Inspections"):
        """A dataset inside Lifts with one document, and what says that it is mounted."""
        inner = self.shares / "Lifts/Files" / name
        inner.mkdir()
        doc = inner / "inspection.eml"
        doc.write_text("Subject: i\n\ninspection\n")
        backdate_tree(self.shares)
        real = os.path.ismount
        return doc, mock.patch("os.path.ismount", side_effect=lambda p: str(p) == str(inner) or real(p))

    def held(self, w):
        w.scan_all()
        self.assertTrue(w.reg.get_state("retire_hold:Lifts"))
        self.assertNotIn("orphan", w.reg.counts("Lifts"))

    def test_a_dataset_is_remembered_for_every_kind_of_document(self):
        for kind in ("back again", "too large"):
            with self.subTest(kind):
                self.tearDown()
                self.setUp()
                w = self.two(lifts=3)
                doc, mounted = self.dataset(w)
                if kind == "back again":
                    w.scan_all()                             # not seen as a dataset, as if it was forgotten
                    w.reg.con.execute("UPDATE files SET status='detached' WHERE rel_path LIKE '%inspection.eml'")
                    w.reg.con.commit()
                else:
                    w.scan_all()
                    w.reg.con.execute("DELETE FROM files WHERE rel_path LIKE '%inspection.eml'")
                    w.reg.con.commit()
                    w.cfg["max_file_mb"] = 0
                with mounted:
                    with mock.patch.object(w, "end_beside", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        w.scan(w.collections()[1])           # cut off right after the walk
                w.cfg["max_file_mb"] = 500
                doc.unlink()
                self.held(w)

    def test_a_dataset_that_comes_and_goes_during_the_reading(self):
        w = self.two(lifts=3)
        doc, mounted = self.dataset(w)
        with mounted:
            w.scan_all()
        real = w.end_beside

        def gone():                                          # the walk saw the file, now the dataset is away again
            if doc.exists():
                doc.unlink()
            real()
        with mock.patch.object(w, "end_beside", side_effect=gone):
            w.scan(w.collections()[1])
        self.assertFalse(doc.exists())
        self.held(w)

    def test_a_dataset_that_returns_while_it_is_judged(self):
        w = self.two(lifts=3)
        doc, mounted = self.dataset(w)
        with mounted:
            w.scan_all()
        text = doc.read_text()
        doc.unlink()
        real = w.reg.event

        def back(action, *a, **k):
            if action == "retire_held":
                doc.write_text(text)
            return real(action, *a, **k)
        with mock.patch.object(w.reg, "event", side_effect=back):
            w.scan_all()
        doc.unlink()
        self.held(w)

    def test_moved_during_its_own_first_reading(self):
        w = self.two(lifts=1)
        first, last = self.shares / "Lifts/Files/A", self.shares / "Lifts/Files/B"
        first.mkdir(), last.mkdir()
        (first / "report.eml").write_text("Subject: r\n\nreport\n")
        backdate_tree(self.shares)
        walk = w.walk

        def move(*a, **k):
            files = list(walk(*a, **k))
            for full, rel, ext, s_ in files:
                yield full, rel, ext, s_
                if full.name == "report.eml":
                    full.rename(last / "report.eml")
                    yield last / "report.eml", rel.replace("A/", "B/"), ext, s_
        with mock.patch.object(w, "walk", side_effect=move):
            w.scan_all()
        rows = w.reg.con.execute("SELECT rel_path, status FROM files WHERE rel_path LIKE '%report.eml'").fetchall()
        self.assertEqual([(r["rel_path"].split("/")[-2], r["status"]) for r in rows], [("B", "queued")])

    def test_moved_twice_during_the_reading(self):
        w = self.two(lifts=1)
        w.scan_all()
        old = next((self.shares / "Lifts/Files").iterdir())
        for name in ("B", "C"):
            (self.shares / "Lifts/Files" / name).mkdir()
        b, c = (self.shares / "Lifts/Files" / n / old.name for n in ("B", "C"))
        first, walk = w.reg.files(collection="Lifts")[0], w.walk

        def move(*a, **k):
            full, rel, ext, s_ = next(iter(walk(*a, **k)))
            full.rename(b)
            yield b, rel.replace(old.name, "B/" + old.name), ext, s_
            b.rename(c)
            yield c, rel.replace(old.name, "C/" + old.name), ext, s_
        with mock.patch.object(w, "walk", side_effect=move):
            w.scan(w.collections()[1])
        rows = [r for r in w.reg.files(collection="Lifts") if r["status"] != "orphan"]
        self.assertEqual([(r["id"], r["share_rel"]) for r in rows], [(first["id"], f"Lifts/Files/C/{old.name}")])

    def test_moved_twice_to_where_the_reading_was_already(self):
        w = self.two(lifts=1)
        w.scan_all()
        old = next((self.shares / "Lifts/Files").iterdir())
        for name in ("B", "C"):
            (self.shares / "Lifts/Files" / name).mkdir()
        b, c = (self.shares / "Lifts/Files" / n / old.name for n in ("B", "C"))
        first, walk = w.reg.files(collection="Lifts")[0], w.walk

        def move(*a, **k):
            full, rel, ext, s_ = next(iter(walk(*a, **k)))
            yield full, rel, ext, s_
            full.rename(b)
            yield b, rel.replace(old.name, "B/" + old.name), ext, s_
            b.rename(c)                                      # C was read before
        with mock.patch.object(w, "walk", side_effect=move):
            w.scan(w.collections()[1])
        self.assertNotIn("orphan", w.reg.counts("Lifts"))
        w.scan(w.collections()[1])
        rows = w.reg.files(collection="Lifts")
        self.assertEqual([(r["id"], r["share_rel"]) for r in rows], [(first["id"], f"Lifts/Files/C/{old.name}")])

    def test_two_collections_with_the_same_folder(self):
        w = self.two(contracts=20)
        a, b = w.cfg["collections"]
        b["sources"] = a["sources"]
        w.cfg["collections"] = [a]
        w.scan_all()
        folder = self.shares / "Contracts/Files"
        for f in sorted(folder.iterdir())[:11]:
            f.unlink()
        for i in range(100):
            (folder / f"new {i:03}.eml").write_text(f"Subject: new\n\nnew {i}\n")
        backdate_tree(self.shares)
        with mock.patch.object(w, "end_beside", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            w.scan(a)
        w.scan(b)
        w.scan(a)
        self.assertTrue(w.reg.get_state("retire_hold:Contracts"))

    def test_a_failure_of_the_old_version_does_not_hide_the_new_one(self):
        w = self.two(lifts=1)
        w.scan_all()
        row = w.due_rows()[0]
        w.reg.update_id(row["id"], sha256="new", status="queued", attempts=0)
        w.fail(row, extract.ExtractionError("corrupt", "old version"))
        self.assertEqual(w.reg.counts("Lifts"), {"queued": 1})

    def test_waiting_for_a_document_sleeps(self):
        w = self.two(lifts=1)
        w.scan_all()
        real, asked = concurrent.futures.wait, []

        def wait(futures, timeout, return_when):
            asked.append(timeout)
            return real(futures, timeout=timeout, return_when=return_when)
        with mock.patch("ftc.worker.cf.wait", side_effect=wait):
            w.process_batch()
        self.assertEqual(set(asked), {3})

    def test_an_error_leaves_no_running_documents(self):
        w = self.two(lifts=5)
        w.scan_all()
        with mock.patch.object(w, "heartbeat", side_effect=RuntimeError("disk")), self.assertRaises(RuntimeError):
            w.process_batch()
        self.assertEqual((w.running, w.current, w._claimed), ({}, None, None))
        with mock.patch.object(w, "end_beside", side_effect=RuntimeError("disk")), self.assertRaises(RuntimeError):
            w.scan(w.collections()[1])
        self.assertEqual(w.read, {})

    def test_many_requests_do_not_stop_the_reading_for_ever(self):
        w = self.two(lifts=5)
        w.READ_SLICE = 0
        w.ctl.execute("INSERT INTO commands (username, command, args) VALUES ('a', 'validate', '{}')")
        w.ctl.commit()
        w.read_all()
        self.assertEqual(w.reg.get_state("next_scan"), 0)
        w.ctl.execute("UPDATE commands SET command='set_collections'")
        w.ctl.commit()
        w.read_all()
        self.assertEqual(w.reg.get_state("next_scan"), 0)    # changed collections do not wait
        w.ctl.execute("UPDATE commands SET command='validate'")
        w.ctl.commit()
        w.read_all()                                         # the request still waits, but this one gets its time
        self.assertGreater(w.reg.get_state("next_scan"), time.time())
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 5)

    def test_one_folder_out_of_reach_does_not_hold_the_others(self):
        w = self.two(lifts=40)
        lifts = w.cfg["collections"][1]
        lifts["sources"].append(dict(lifts["sources"][0], path="Lifts/Away", label="Away"))
        w.scan_all()
        for f in sorted((self.shares / "Lifts/Files").iterdir())[:11]:
            f.unlink()
        w.cfg["retire_guard_ratio"] = 0.5
        w.scan_all()
        self.assertFalse(w.reg.get_state("retire_hold:Lifts"))

    def loop_once(self, w):
        def rest(seconds):
            if seconds == 20:                                # the end of a round, not a short wait inside it
                raise KeyboardInterrupt
        with mock.patch("ftc.worker.time.sleep", side_effect=rest), self.assertRaises(KeyboardInterrupt):
            w.loop()

    def test_the_lists_know_what_was_converted_beside_the_reading(self):
        w = self.two(lifts=4)
        w.reg.set_state("last_report", __import__("datetime").date.today().isoformat())

        def beside(self_=w):
            Worker = type(w)
            done = Worker.scan_all(w)
            w.process_batch()                                # as if all of them were done before the reading ended
            return done
        with mock.patch.object(w, "scan_all", side_effect=beside), mock.patch.object(w, "refresh_catalogs") as lists:
            self.loop_once(w)
        self.assertEqual(lists.call_count, 1)

    def test_a_progress_that_cannot_be_written_does_not_stop_the_worker(self):
        w, real = self.two(lifts=2), None
        real = w.reg.set_state

        def full(key, value):
            if key == "progress":
                raise __import__("sqlite3").OperationalError("database or disk is full")
            real(key, value)
        with mock.patch.object(w.reg, "set_state", side_effect=full):
            self.loop_once(w)
        self.assertEqual(w.reg.counts("Lifts"), {"success": 2})

    def test_any_request_is_handled_during_a_long_reading(self):
        w = self.two(lifts=30)
        w.READ_SLICE = 0
        w.ctl.execute("INSERT INTO commands (username, command, args) VALUES ('a', 'validate', '{}')")
        w.ctl.commit()
        w.read_all()
        self.assertEqual(w.reg.get_state("next_scan"), 0)    # the reading goes on right after it
        self.loop_once(w)
        self.assertEqual(w.ctl.execute("SELECT status FROM commands").fetchone()[0], "done")
        self.assertEqual(w.reg.counts("Lifts"), {"success": 30})

    def test_a_moved_document_is_still_followed(self):
        w = self.two(lifts=5)
        w.scan_all()
        w.process_batch()
        folder = self.shares / "Lifts/Files"
        row = w.reg.get("Lifts", "Lifts 0003.eml")
        (folder / "0 first").mkdir()
        (folder / "Lifts 0003.eml").rename(folder / "0 first/moved.eml")
        w.READ_SLICE = 0
        w.read_all()
        moved = w.reg.by_id(row["id"])
        self.assertEqual((moved["rel_path"], moved["status"]), ("0 first/moved.eml", "success"))
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 5)

    def test_new_settings_end_a_long_reading(self):
        w = self.two(lifts=30)
        w.READ_SLICE = 0
        w.ctl.execute("INSERT INTO commands (username, command, args) VALUES ('a', 'set_collections', '{}')")
        w.ctl.commit()
        w.read_all()
        self.assertLess(sum(w.reg.counts("Lifts").values()), 30)
        self.assertNotIn("orphan", w.reg.counts("Lifts"))
        w.reg.set_state("retire_allow:Lifts", True)          # an allowance counts for one whole scan
        w.read_all()
        self.assertEqual(sum(w.reg.counts("Lifts").values()), 30)

    def test_pause_works_during_a_long_reading(self):
        w = self.two(lifts=10)
        w.READ_SLICE = 0
        w.ctl.execute("INSERT INTO commands (username, command, args) VALUES ('a', 'pause', '{}')")
        w.ctl.commit()
        w.read_all()
        self.assertTrue(w.paused())
        self.assertEqual(w.reg.counts("Lifts"), {"queued": 10})

    def test_a_request_does_not_wait_for_forty_documents(self):
        w = self.two(lifts=30)
        w.cfg["workers"] = 1
        w.scan_all()
        real = w.convert

        def ask(*a):
            con = __import__("sqlite3").connect(self.state / "control/control.db")
            con.execute("INSERT INTO commands (username, command, args) VALUES ('a', 'rescan', '{}')")
            con.commit()
            con.close()
            return real(*a)
        w.looping = True
        self.assertEqual(w.process_batch(), 0)               # the next scan is due, it comes first
        w.reg.set_state("next_scan", time.time() + 999)
        with mock.patch.object(w, "convert", side_effect=ask):
            self.assertLess(w.process_batch(), 5)
        w.looping = False                                    # run_once handles no requests, so it must not wait for one
        self.assertEqual(w.process_batch(), 29)

    def test_page_numbers_and_running_documents(self):
        make_pdf(self.src / "lift contract.pdf", [["lift contract page"] * 3] * 4)
        backdate_tree(self.shares)
        w = self.worker()
        w.scan_all()
        go, seen, real = threading.Event(), [], extract.tell_page

        def slow(page, pages):
            real(page, pages)
            if page == 3:
                go.wait(20)
        def look():
            for _ in range(150):
                p = Register(self.state, readonly=True).get_state("progress") or {}
                if p.get("running") and p["running"][0].get("page") == 3:
                    seen.append(p)
                    break
                time.sleep(0.1)
            go.set()
        t = threading.Thread(target=look)
        t.start()
        with mock.patch.object(extract, "tell_page", side_effect=slow):
            w.process_batch()
        t.join()
        self.assertTrue(seen, "the page number was never written")
        run = seen[0]["running"][0]
        self.assertEqual((run["collection"], run["path"], run["page"], run["pages"]), ("Sample", "lift contract.pdf", 3, 4))
        self.assertEqual(seen[0]["phase"], "converting")
        w.step("idle")
        p = w.reg.get_state("progress")
        self.assertEqual((p["phase"], p["running"], p["reading"]), ("idle", [], {}))

    def test_alive_is_not_the_same_as_getting_on(self):
        w = self.worker()
        w.step("converting")
        w.moved = "2026-01-01T00:00:00+00:00"
        w._tell_due = 0
        w.beat()
        self.assertEqual(w.reg.get_state("progress")["moved"], "2026-01-01T00:00:00+00:00")
        w._tell_due = 0
        w.pulse()
        self.assertGreater(w.reg.get_state("progress")["moved"], "2026-01-02")

    def test_the_log_has_counts_and_no_names(self):
        w = self.two(contracts=3, lifts=2)
        w.scan_all()
        w.looping, w._pulse_due = True, 0
        with self.assertLogs("ftc", "INFO") as got:
            w.pulse()
            w._pulse_due = 0
            w.pulse()                                        # not again within 10 minutes
        self.assertEqual([x.split(":", 2)[2] for x in got.output],
                         ["Contracts: 0 ready, 3 waiting, 0 for the night, 0 failed",
                          "Lifts: 0 ready, 2 waiting, 0 for the night, 0 failed"])


if __name__ == "__main__":
    unittest.main()
