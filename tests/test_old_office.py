"""1.15.0: old Word and PowerPoint files, wrong endings, damaged files, and the one reading again after the update.
The two files in old-office were written for these tests and saved by LibreOffice."""
import gzip
import os
import random
import struct
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
from test_regression import Env, backdate_tree      # noqa: E402

from ftc import extract, oldoffice, output          # noqa: E402
from ftc.common import SUPPORTED, sha256_file       # noqa: E402

DOC = gzip.decompress((HERE / "old-office/contract.doc.gz").read_bytes())
PPT = gzip.decompress((HERE / "old-office/cleaning.ppt.gz").read_bytes())


def changed(data, stream, at, new):
    """The file with other bytes at a place of a stream that lies in one piece."""
    begin = data.index(oldoffice.streams(data)[stream]()[:512]) + at
    return data[:begin] + new + data[begin + len(new):]


class Reader(unittest.TestCase):
    def test_word(self):
        body, notes = oldoffice.doc_text(DOC)
        self.assertEqual(body.split("\n\n"), [
            "# Lift maintenance", "The lift is checked every month. The café pays its own share.", "يتم فحص المصعد كل شهر",
            "| Work | Price |\n|---|---|\n| Cleaning | 120 |\n| Lift\\|A | 340 |", "Signed by both sides."])
        notes = dict(notes)
        self.assertEqual(notes["### Footnotes"], "Except in August.")
        self.assertEqual(notes["### Comments"], "Ask for a second offer")
        self.assertIn("Office building, lift contract", notes["### Top and bottom of the pages"])

    def test_powerpoint(self):
        self.assertEqual(oldoffice.ppt_slides(PPT), [
            (["Cleaning plan", "Lobby every day", "Stairs on Monday"], ["Mention the new carpet"]),
            (["خطة التنظيف", "Floor", "Hours", "Third", "2"], [])])

    def test_password_and_age(self):
        flags = struct.unpack_from("<H", oldoffice.streams(DOC)["WordDocument"](), 10)[0]
        with self.assertRaises(oldoffice.Locked):
            oldoffice.doc_text(changed(DOC, "WordDocument", 10, struct.pack("<H", flags | 0x100)))
        with self.assertRaises(oldoffice.TooOld):
            oldoffice.doc_text(changed(DOC, "WordDocument", 0, b"\xdc\xa5"))
        user = oldoffice.streams(PPT)["Current User"]()
        at = PPT.index(user)
        with self.assertRaises(oldoffice.Locked):
            oldoffice.ppt_slides(PPT[:at + 12] + b"\xdf\xc4\xd1\xf3" + PPT[at + 16:])
        with self.assertRaises(oldoffice.TooOld):
            oldoffice.ppt_slides(PPT[:at] + b"\x0b\0\0\0Office buil" + PPT[at + 15:])

    def test_damaged_files_end_soon_and_cleanly(self):
        """Thousands of broken files: each gives text or a clear error, none hangs."""
        dice = random.Random(15)
        for data, read in ((DOC, oldoffice.doc_text), (PPT, oldoffice.ppt_slides)):
            # most damage goes to the parts that steer the reading
            marks = [0, *(data.index(oldoffice.streams(data)[n]()[:64]) for n in
                          (("WordDocument", "1Table") if data is DOC else ("PowerPoint Document", "Current User")))]
            for turn in range(400):
                bad = bytearray(data)
                for _ in range(dice.choice((1, 4, 40))):
                    at = dice.choice(marks) + dice.randrange(2048) if turn % 2 else dice.randrange(len(bad))
                    bad[min(at, len(bad) - 1)] = dice.choice((0, 1, 255, dice.randrange(256)))
                if turn % 5 == 0:
                    del bad[dice.randrange(len(bad)):]
                start = time.monotonic()
                with mock.patch("pathlib.Path.read_bytes", return_value=bytes(bad)):
                    try:
                        extract.old_office(read, "Lift.doc")
                    except extract.ExtractionError as e:
                        self.assertIn(e.status, ("corrupt", "encrypted", "unsupported"))
                self.assertLess(time.monotonic() - start, 5)

    def test_circular_chain(self):
        """A chain of sectors that leads back to itself. xlrd's reader never ends here."""
        at = 512 * (struct.unpack_from("<I", DOC, 76)[0] + 1)
        first = struct.unpack_from("<I", DOC, 48)[0]
        with self.assertRaises(oldoffice.Damaged):
            oldoffice.doc_text(DOC[:at + 4 * first] + struct.pack("<I", first) + DOC[at + 4 * first + 4:])


class InTheWorker(Env):
    def put(self, name, data):
        path = self.shares / "Files" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        return path

    def ready(self):
        w = self.worker()
        col = w.cfg["collections"][0]
        w.cfg["collections"] = [dict(col, sources=[dict(col["sources"][0], path="Files", label="Files")])]
        backdate_tree(self.shares)
        return w

    def rows(self, w):
        return {Path(r["rel_path"]).name: r for r in w.reg.con.execute("SELECT * FROM files")}

    def test_search_wrong_endings_and_statuses(self):
        self.put("Lift.doc", DOC)
        self.put("Cleaning.ppt", PPT)
        self.put("Notice.doc", rb"{\rtf1\ansi Lobby closed on Friday}")
        self.put("Page.doc", b"<html><body><p>Stairs open again</p></body></html>")
        self.put("Broken.doc", DOC[:3000])
        original = {p.name: p.read_bytes() for p in (self.shares / "Files").iterdir()}
        w = self.ready()
        w.run_once()
        rows = self.rows(w)
        self.assertEqual({n: r["status"] for n, r in rows.items()},
                         {"Lift.doc": "success", "Cleaning.ppt": "success", "Notice.doc": "success", "Page.doc": "success",
                          "Broken.doc": "corrupt"})
        text = {n: (self.shares / r["beside_path"]).read_text("utf8") for n, r in rows.items() if r["beside_path"]}
        self.assertIn("يتم فحص المصعد", text["Lift.doc"])
        self.assertIn("Slide 2", text["Cleaning.ppt"])
        self.assertIn("Lobby closed on Friday", text["Notice.doc"])
        self.assertIn("Stairs open again", text["Page.doc"])
        self.assertEqual({n: (self.shares / "Files" / n).read_bytes() for n in original}, original)

    def test_read_again_once_after_the_update(self):
        for name in ("Old", "Edited", "Manual"):
            self.put(f"{name}.html", f"<p>{name} contract</p>".encode())
        self.put("Lift.doc", DOC)
        self.put("Manual - Full Text.md", b"typed by a person")
        w = self.ready()
        w.run_once()
        w.reg.con.execute("UPDATE files SET processor='ftc 1.14.0'")
        w.reg.con.execute("UPDATE files SET status='unsupported', processor=NULL, output_origin=NULL WHERE ext='.doc'")
        w.reg.con.commit()
        edited = self.shares / self.rows(w)["Edited.html"]["beside_path"]
        edited.write_text(edited.read_text("utf8") + "\nchecked by a person\n", "utf8")
        w.READ_AGAIN = "1.15.0", (".html",), (".doc",)
        w.read_again()
        state = {n: r["status"] for n, r in self.rows(w).items()}
        self.assertEqual((state["Old.html"], state["Lift.doc"]), ("queued", "queued"))
        self.assertEqual(state["Edited.html"], "success")
        self.assertEqual(state["Manual.html"], "skipped_existing")
        w.reg.con.execute("UPDATE files SET status='success'")
        w.reg.con.commit()
        w.read_again()                                       # only once
        self.assertEqual({r["status"] for r in self.rows(w).values()}, {"success"})

    def updated(self, *names):
        """A library from before the update, with these documents."""
        for name in names:
            self.put(f"{name}.html", f"<p>{name} contract</p>".encode())
        w = self.ready()
        w.run_once()
        w.reg.con.execute("UPDATE files SET processor='ftc 1.14.0'")
        w.reg.con.commit()
        w.READ_AGAIN = "1.15.0", (".html",), (".doc",)
        w.read_again()
        self.assertLessEqual({r["status"] for r in self.rows(w).values()}, {"queued"})
        return w

    def test_a_copy_edited_while_the_document_waits_stays(self):
        w = self.updated("Lift", "Lobby")
        copy = self.shares / self.rows(w)["Lift.html"]["beside_path"]
        copy.write_text(copy.read_text("utf8") + "\nchecked by a person\n", "utf8")
        text = copy.read_bytes()
        again = self.worker()                                # after a restart
        again.cfg = w.cfg
        again.READ_AGAIN = w.READ_AGAIN
        again.read_again()
        again.process_batch()
        self.assertEqual({n: (r["status"], r["processor"] == "ftc 1.14.0") for n, r in self.rows(again).items()},
                         {"Lift.html": ("success", True), "Lobby.html": ("success", False)})
        self.assertEqual(copy.read_bytes(), text)
        self.assertEqual(again.reg.con.execute("SELECT COUNT(*) FROM state WHERE key LIKE 'again:%'").fetchone()[0], 0)

    def test_an_edited_copy_without_the_mark_of_docweb_stays(self):
        w = self.updated("Lift")
        row = self.rows(w)["Lift.html"]
        beside, lib = self.shares / row["beside_path"], self.library / row["library_path"]
        beside.write_text("only the words of a person", "utf8")
        lib.write_text(lib.read_text("utf8") + "\nanother person\n", "utf8")
        before = beside.read_bytes(), lib.read_bytes()
        w.process_batch()
        self.assertEqual(self.rows(w)["Lift.html"]["status"], "success")
        self.assertEqual((beside.read_bytes(), lib.read_bytes()), before)

    def test_a_disk_that_is_full_before_the_first_write_costs_nothing(self):
        w = self.updated("Lift")
        row = self.rows(w)["Lift.html"]
        copies = self.shares / row["beside_path"], self.library / row["library_path"]
        before = [p.read_bytes() for p in copies]
        w.cfg["max_attempts"] = 1
        with mock.patch.object(w, "write_copy", side_effect=OSError(28, "No space left on device")):
            w.process_batch()
        self.assertEqual((self.rows(w)["Lift.html"]["status"], [p.read_bytes() for p in copies]), ("success", before))

    def test_a_write_that_stops_halfway_for_good_is_shown_as_failed(self):
        w = self.updated("Lift")
        w.cfg["max_attempts"] = 1
        real, calls = w.write_copy, []

        def full(*a):
            calls.append(a)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(*a)
        with mock.patch.object(output, "VERSION", "1.16.0"), mock.patch.object(w, "write_copy", side_effect=full):
            w.process_batch()
        self.assertEqual(self.rows(w)["Lift.html"]["status"], "failed")

    def halfway(self, w):
        """The first copy gets the new text, then the disk is full."""
        real, calls = w.write_copy, []

        def full(*a):
            calls.append(a)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(*a)
        with mock.patch.object(output, "VERSION", "1.16.0"), mock.patch.object(w, "write_copy", side_effect=full):
            w.process_batch()

    def test_halfway_with_a_place_that_is_new(self):
        w = self.updated("Lift")
        row = self.rows(w)["Lift.html"]
        (self.shares / row["beside_path"]).unlink()
        w.reg.update_id(row["id"], beside_path=None)
        w.cfg["max_attempts"] = 1
        self.halfway(w)
        self.assertEqual(self.rows(w)["Lift.html"]["status"], "failed")

    def test_halfway_then_edited_keeps_the_words_of_the_person(self):
        self.edited_halfway("library")
        self.tearDown()
        self.setUp()
        self.edited_halfway("beside")

    def edited_halfway(self, which):
        w = self.updated("Lift")
        self.halfway(w)
        row = self.rows(w)["Lift.html"]
        lib = self.library / row["library_path"]
        copy = lib if which == "library" else self.shares / row["beside_path"]
        copy.write_text(copy.read_text("utf8") + "\nwords of a person\n", "utf8")
        w.reg.update_id(row["id"], next_try="2020-01-01T00:00:00+00:00")
        w.process_batch()
        row = self.rows(w)["Lift.html"]
        self.assertEqual((row["status"], sha256_file(self.shares / row["beside_path"]), sha256_file(lib)),
                         ("success", row["out_sha256"], row["out_sha256"]))
        self.assertTrue(any("words of a person" in p.read_text("utf8") for p in self.tmp.rglob("*.md") if "_Retired" in str(p)))

    def test_nobody_can_look_at_the_copies(self):
        w = self.updated("Lift")
        w.cfg["max_attempts"] = 1
        with mock.patch("ftc.worker.sha256_file", side_effect=PermissionError("no")):
            w.process_batch()
        self.assertIn(self.rows(w)["Lift.html"]["status"], ("success", "failed"))

    def test_an_error_after_the_register_changes_nothing(self):
        w = self.updated("Lift")
        w.cfg["max_attempts"] = 1
        with mock.patch.object(w, "publish_index", side_effect=RuntimeError("index")):
            w.process_batch()
        self.assertEqual((self.rows(w)["Lift.html"]["status"], self.rows(w)["Lift.html"]["processor"] != "ftc 1.14.0"), ("success", True))

    def test_a_write_that_stops_halfway_is_finished_later(self):
        w = self.updated("Lift")
        real, calls = w.write_copy, []

        def full(coll, row, target, *more):
            calls.append(target)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(coll, row, target, *more)
        with mock.patch.object(output, "VERSION", "1.16.0"), mock.patch.object(w, "write_copy", side_effect=full):
            w.process_batch()
        self.assertEqual(self.rows(w)["Lift.html"]["status"], "retry")
        w.reg.con.execute("UPDATE files SET next_try='2020-01-01T00:00:00+00:00'")
        w.reg.con.commit()
        w.process_batch()
        row = self.rows(w)["Lift.html"]
        self.assertEqual((row["status"], row["processor"] != "ftc 1.14.0"), ("success", True))
        self.assertEqual({sha256_file(self.shares / row["beside_path"]), sha256_file(self.library / row["library_path"])}, {row["out_sha256"]})

    def test_a_stop_while_queueing_loses_no_protection(self):
        w = self.updated()
        self.put("Lift.html", b"<p>Lift</p>")
        backdate_tree(self.shares)
        w.run_once()
        w.reg.con.execute("UPDATE files SET processor='ftc 1.14.0'")
        w.reg.con.commit()
        w.reg.set_state("read_again", None)
        number = self.rows(w)["Lift.html"]["id"]
        with mock.patch.object(w.reg, "update_id", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            w.read_again()
        w.read_again()
        self.assertEqual((self.rows(w)["Lift.html"]["status"], w.reg.get_state(f"again:{number}")["status"]), ("queued", "success"))

    def test_the_old_text_stays_when_the_second_reading_fails(self):
        w = self.updated("Lift")
        copy = self.shares / self.rows(w)["Lift.html"]["beside_path"]
        text = copy.read_bytes()
        with mock.patch.object(extract, "run", side_effect=extract.ExtractionError("corrupt", "broken")):
            w.process_batch()
        self.assertEqual(self.rows(w)["Lift.html"]["status"], "success")
        self.assertEqual(copy.read_bytes(), text)
        # a new version of the document is read as always
        self.put("Lift.html", b"<p>New contract</p>")
        backdate_tree(self.shares)
        w.run_once()
        self.assertIn("New contract", copy.read_text("utf8"))

    def test_hostile_fields_and_tables_of_sectors(self):
        with self.assertRaises(oldoffice.Damaged):
            oldoffice.without_fields("\x13" * 101)
        repeated = bytearray(DOC)
        for i in range(1, 109):
            repeated[76 + 4 * i:80 + 4 * i] = repeated[76:80]
        self.assertTrue(oldoffice.doc_text(bytes(repeated))[0])
        with mock.patch.object(oldoffice, "MAX_STEPS", 5), self.assertRaises(oldoffice.Damaged):
            oldoffice.ppt_slides(PPT)

    def test_new_types_are_known(self):
        self.assertLessEqual({".doc", ".ppt"}, set(SUPPORTED))


if __name__ == "__main__":
    unittest.main()
