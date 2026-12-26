"""DocWeb regression and acceptance tests (developer environment).

Run from the package folder:   python3 -m unittest -v tests/test_regression.py
Needs the same tools as the image: poppler-utils, tesseract (eng, ara), pandoc, PyYAML, openpyxl.
Every test builds its own temporary shares, library and state folders. Nothing outside the
temporary folder is touched.
"""
import base64
import email.message
import gzip
import http.client
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import xml.etree.ElementTree
import zipfile
import zlib
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402

from ftc import common  # noqa: E402
from ftc.common import sha256_file, validate_collections  # noqa: E402
from ftc.output import UnsafePath, atomic_write, read_front_matter, fm_value  # noqa: E402

SUFFIX = " - Full Text.md"


# ------------------------------------------------------------------ fixtures

def make_pdf(path, pages):
    """Minimal text PDF (Helvetica), one string list per page. Standard library only."""
    objs = []

    def add(b):
        objs.append(b)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids, pages_id = [], len(pages) * 2 + 2
    for lines in pages:
        ops = ["BT /F1 12 Tf 72 720 Td 16 TL"] + [f"({l}) Tj T*" for l in lines] + ["ET"]
        stream = "\n".join(ops).encode("latin-1")
        c = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page_ids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R"
                            b" /Resources << /Font << /F1 %d 0 R >> >> >>" % (pages_id, c, font)))
    kids = " ".join(f"{i} 0 R" for i in page_ids).encode()
    assert add(b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(page_ids)) == pages_id
    cat = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    write_pdf(path, objs, cat)


def write_pdf(path, objs, root):
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, root, x)
    Path(path).write_bytes(bytes(out))


def make_scanned_pdf(path, lines, tmp, place=b"612 0 0 792 0 0", change=None, over=b""):
    """Image-only PDF: render a text PDF to pixels with pdftoppm and wrap the pixels (place turns them on the page).
    change(pixels, width) spoils the pixels, over is drawn on top as real text."""
    src = Path(tmp) / "scan-src.pdf"
    make_pdf(src, [lines])
    subprocess.run(["pdftoppm", "-r", "150", "-gray", "-singlefile", str(src), str(Path(tmp) / "scan")], check=True)
    data = (Path(tmp) / "scan.pgm").read_bytes()
    m = re.match(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s", data)
    w, h = int(m.group(1)), int(m.group(2))
    pix = zlib.compress(change(data[m.end():], w) if change else data[m.end():])
    objs = [b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray /BitsPerComponent 8"
            b" /Filter /FlateDecode /Length %d >>\nstream\n" % (w, h, len(pix)) + pix + b"\nendstream"]
    content = b"q " + place + b" cm /Im1 Do Q" + over
    objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objs.append(b"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 612 792] /Contents 2 0 R"
                b" /Resources << /XObject << /Im1 1 0 R >> /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica"
                b" >> >> >> >>")
    objs.append(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    objs.append(b"<< /Type /Catalog /Pages 4 0 R >>")
    write_pdf(path, objs, 5)


def pandoc(path, markdown):
    subprocess.run(["pandoc", "-f", "markdown", "-o", str(path)], input=markdown.encode(), check=True)


def make_eml(path, subject, body):
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = "a@example.test", "b@example.test", subject, "Wed, 16 Dec 2026 10:00:00 +0200"
    m.set_content(body)
    Path(path).write_bytes(bytes(m))


def make_png(path, lines, tmp):
    src = Path(tmp) / "png-src.pdf"
    make_pdf(src, [lines])
    stem = str(Path(path).with_suffix(""))
    subprocess.run(["pdftoppm", "-r", "150", "-png", "-singlefile", str(src), stem], check=True)


def make_xlsx(path, rows):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    wb.save(path)


def old(path, seconds=600):
    """Backdate a file so it passes the settle time."""
    t = time.time() - seconds
    os.utime(path, (t, t))


def backdate_tree(root):
    for p in Path(root).rglob("*"):
        if p.is_file() and not p.name.endswith(SUFFIX):
            old(p)


# ------------------------------------------------------------------ base class

class Env(unittest.TestCase):
    collections = [{"name": "Sample", "path": "Sample/TestFolder"}]
    extra_cfg = {}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ftc-test-"))
        self.shares = self.tmp / "shares"
        self.library = self.tmp / "library"
        self.state = self.tmp / "state"
        for d in (self.library, self.state / "config"):
            d.mkdir(parents=True)
        for c in self.collections:
            for p in c.get("paths") or [c["path"]]:
                (self.shares / p).mkdir(parents=True, exist_ok=True)
        first = self.collections[0]
        self.src = self.shares / (first.get("paths") or [first.get("path")])[0]
        self.write_cfg()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self, **over):
        cfg = {"shares_root": str(self.shares), "library_root": str(self.library), "state_dir": str(self.state),
               "smb_host": "192.168.1.50", "settle_seconds": 0, "require_mounts": False, "ocr_window": "00:00-23:59", "workers": 2,
               "collections": self.collections}
        cfg.update(self.extra_cfg)
        cfg.update(over)
        self.cfg_path = self.state / "config" / "ftc.yaml"
        self.cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), "utf-8")
        os.environ["FTC_CONFIG"] = str(self.cfg_path)

    def worker(self):
        from ftc.worker import Worker
        return Worker(common.load_config(self.cfg_path))

    def run_once(self):
        return self.worker().run_once()

    def row(self, rel, coll="Sample"):
        w = self.worker()
        return w.reg.get(coll, rel)

    def lib(self, *parts):
        return self.library.joinpath(*parts)

    def converted_events(self):
        w = self.worker()
        return w.reg.con.execute("SELECT COUNT(*) FROM events WHERE action='converted'").fetchone()[0]

    def fm(self, path):
        return {k: fm_value(v) for k, v in read_front_matter(Path(path).read_text("utf-8")).items()}


# ------------------------------------------------------------------ conversion basics

class T01Formats(Env):
    def test_formats_dual_copies_and_originals(self):
        s = self.src
        make_pdf(s / "Searchable-Test.pdf", [["Fire safety checks page one"], ["Second page reporting duty"]])
        make_scanned_pdf(s / "Scanned-Test.pdf", ["SCANNED NOTICE TEST 4471", "Yearly fire inspection"], self.tmp)
        pandoc(s / "Policy-Test.docx", "# Policy\n\nTest reference ABC-123. قفل الأبواب")
        pandoc(s / "Policy-Test.html", "# Policy html\n\nfire safety html version")
        pandoc(s / "Doc.odt", "ODT body text 9911")
        pandoc(s / "Doc2.rtf", "RTF body text 8822")
        pandoc(s / "Deck.pptx", "# Slide one\n\nPPTX first slide 7733\n\n# Slide two\n\nSecond slide text")
        make_eml(s / "Mail.eml", "Subject 5544", "Email body 5544 text")
        make_png(s / "Image.png", ["IMAGE OCR TEXT 6655"], self.tmp)
        make_xlsx(s / "Sheet.xlsx", [["Ref", "Amount"], ["TEST001", 1500], ["TEST002", 2500]])
        (s / "Broken.pdf").write_bytes(b"%PDF-1.4 this is not a pdf")
        (s / "Old.xlsb").write_bytes(b"PK old workbook")
        (s / "Manual.pdf").write_bytes((s / "Searchable-Test.pdf").read_bytes() + b"\n%manual")
        (s / ("Manual" + SUFFIX)).write_text("| hand made | copy |\n--- Page 1 ---\nmanual text written by a person long ago\n", "utf-8")
        backdate_tree(s)
        before = {p.name: sha256_file(p) for p in s.iterdir()}

        self.run_once()
        w = self.worker()
        st = {r["rel_path"]: r["status"] for r in w.reg.files()}
        self.assertEqual(st["Broken.pdf"], "corrupt")
        self.assertEqual(st["Old.xlsb"], "unsupported")
        self.assertEqual(st["Manual.pdf"], "skipped_existing")
        for n in ("Searchable-Test.pdf", "Scanned-Test.pdf", "Policy-Test.docx", "Policy-Test.html", "Doc.odt",
                  "Doc2.rtf", "Deck.pptx", "Mail.eml", "Image.png", "Sheet.xlsx"):
            self.assertIn(st[n], ("success", "success_with_warnings"), n)
        expect = {"Searchable-Test.pdf": "Second page reporting duty", "Scanned-Test.pdf": "4471",
                  "Policy-Test.docx": "ABC-123", "Policy-Test.html": "html version", "Doc.odt": "9911",
                  "Doc2.rtf": "8822", "Deck.pptx": "7733", "Mail.eml": "5544", "Image.png": "6655",
                  "Sheet.xlsx": "TEST002"}
        for name, needle in expect.items():
            r = w.reg.get("Sample", name)
            beside = self.shares / r["beside_path"]
            libc = self.library / r["library_path"]
            self.assertEqual(beside.read_bytes(), libc.read_bytes(), name)
            self.assertIn(needle, beside.read_text("utf-8"), name)
        # same-stem files get extension-qualified names
        self.assertTrue((s / ("Policy-Test.docx" + SUFFIX)).exists())
        self.assertTrue((s / ("Policy-Test.html" + SUFFIX)).exists())
        self.assertEqual(json.loads(w.reg.get("Sample", "Scanned-Test.pdf")["ocr_pages"]), [1])
        self.assertIn("### Page 2 of 2", (s / ("Searchable-Test" + SUFFIX)).read_text("utf-8"))
        after = {p.name: sha256_file(p) for p in s.iterdir() if p.name in before}
        self.assertEqual(before, after, "an original or the manual copy changed")
        # repeat run converts nothing
        self.assertEqual(self.run_once(), 0)
        summary, findings = self.worker().validate()
        self.assertEqual(findings, [], findings)


# ------------------------------------------------------------------ F22 relocation

class T02Relocation(Env):
    def setUp(self):
        super().setUp()
        make_pdf(self.src / "Searchable-Test.pdf", [["Relocation test page"]])
        old(self.src / "Searchable-Test.pdf")
        self.run_once()
        self.r0 = self.row("Searchable-Test.pdf")
        self.fm0 = self.fm(self.shares / self.r0["beside_path"])
        self.conv0 = self.converted_events()

    def check_moved(self, new_rel):
        r = self.row(new_rel)
        self.assertIsNotNone(r, "register does not follow the move")
        self.assertEqual(r["id"], self.r0["id"])
        b, l = self.shares / r["beside_path"], self.library / r["library_path"]
        self.assertEqual(b.read_bytes(), l.read_bytes())
        fm = self.fm(b)
        self.assertEqual(fm["source_file"], Path(new_rel).name)
        self.assertEqual(fm["source_folder"], str(Path("Sample/TestFolder", new_rel).parent))
        self.assertTrue(fm["source_smb_path"].endswith(new_rel.replace("/", "\\")))
        self.assertEqual(fm["source_sha256"], self.fm0["source_sha256"])
        self.assertEqual(fm["processed_at"], self.fm0["processed_at"])
        self.assertIn("relocated_at", fm)
        self.assertIn(f"# {Path(new_rel).stem} - Full Text", b.read_text("utf-8"))
        self.assertEqual(self.converted_events(), self.conv0, "text was extracted again")
        self.assertFalse((self.shares / self.r0["beside_path"]).exists() and
                         self.r0["beside_path"] != r["beside_path"])
        self.assertEqual(r["out_sha256"], sha256_file(b))
        self.assertEqual(self.worker().validate()[1], [])
        self.assertEqual(self.run_once(), 0)
        return r

    def test_move_and_rename(self):
        (self.src / "Relocated").mkdir()
        os.rename(self.src / "Searchable-Test.pdf", self.src / "Relocated/Renamed-Notice.pdf")
        self.run_once()
        self.check_moved("Relocated/Renamed-Notice.pdf")
        self.assertFalse(self.lib("Sample", "Searchable-Test" + SUFFIX).exists())

    def test_nested_move(self):
        (self.src / "A/B/C").mkdir(parents=True)
        os.rename(self.src / "Searchable-Test.pdf", self.src / "A/B/C/Searchable-Test.pdf")
        self.run_once()
        self.check_moved("A/B/C/Searchable-Test.pdf")

    def test_case_only_rename(self):
        os.rename(self.src / "Searchable-Test.pdf", self.src / "searchable-test.pdf")
        self.run_once()
        self.check_moved("searchable-test.pdf")

    def test_two_moves_in_a_row(self):
        os.rename(self.src / "Searchable-Test.pdf", self.src / "First.pdf")
        self.run_once()
        os.rename(self.src / "First.pdf", self.src / "Second.pdf")
        self.run_once()
        self.check_moved("Second.pdf")


class T03SameStemOverTime(Env):
    def test_existing_name_is_stable(self):
        make_pdf(self.src / "Report.pdf", [["Report pdf"]])
        old(self.src / "Report.pdf")
        self.run_once()
        pandoc(self.src / "Report.docx", "Report docx body")
        old(self.src / "Report.docx")
        self.run_once()
        self.assertEqual(Path(self.row("Report.pdf")["beside_path"]).name, "Report" + SUFFIX)
        self.assertEqual(Path(self.row("Report.docx")["beside_path"]).name, "Report.docx" + SUFFIX)
        # the pdf changes: its copy keeps its name, the docx copy is untouched
        make_pdf(self.src / "Report.pdf", [["Report pdf changed"]])
        old(self.src / "Report.pdf", 300)
        self.run_once()
        self.assertIn("changed", (self.src / ("Report" + SUFFIX)).read_text("utf-8"))
        self.assertIn("docx body", (self.src / ("Report.docx" + SUFFIX)).read_text("utf-8"))
        self.assertEqual(self.worker().validate()[1], [])


# ------------------------------------------------------------------ F24 validation and repair

class T04StaleMetadata(Env):
    def test_validate_detects_and_repair_fixes(self):
        make_pdf(self.src / "Notice.pdf", [["Stale header test"]])
        old(self.src / "Notice.pdf")
        self.run_once()
        r = self.row("Notice.pdf")
        # reproduce the 1.0.0 behaviour: copies and register moved, header left unchanged
        os.rename(self.src / "Notice.pdf", self.src / "Renamed.pdf")
        nb = self.src / ("Renamed" + SUFFIX)
        os.rename(self.shares / r["beside_path"], nb)
        nl = self.lib("Sample", "Renamed" + SUFFIX)
        os.rename(self.library / r["library_path"], nl)
        w = self.worker()
        w.reg.con.execute("UPDATE files SET rel_path='Renamed.pdf', share_rel='Sample/TestFolder/Renamed.pdf',"
                          " beside_path=?, library_path=? WHERE id=?",
                          (nb.relative_to(self.shares).as_posix(), nl.relative_to(self.library).as_posix(), r["id"]))
        w.reg.con.commit()
        summary, findings = w.validate()
        self.assertEqual(len(findings), 1)
        text = " ".join(findings[0]["issues"])
        for k in ("source_file", "source_smb_path"):
            self.assertIn(f"stale {k}", text)
        dry = w.repair_metadata(confirm=False)
        self.assertTrue(dry and dry[0][1].startswith("would update"))
        self.assertIn("Notice.pdf", nb.read_text("utf-8"), "dry run changed a file")
        done = w.repair_metadata(confirm=True)
        self.assertEqual(done[0][1], "updated")
        self.assertEqual(self.fm(nb)["source_file"], "Renamed.pdf")
        self.assertEqual(nb.read_bytes(), nl.read_bytes())
        self.assertEqual(self.worker().validate()[1], [])

    def test_validate_reports_missing_and_differing_copies(self):
        make_pdf(self.src / "A.pdf", [["copy checks"]])
        make_pdf(self.src / "B.pdf", [["copy checks two"]])
        backdate_tree(self.src)
        self.run_once()
        (self.src / ("A" + SUFFIX)).unlink()
        lb = self.lib("Sample", "B" + SUFFIX)
        lb.write_bytes(lb.read_bytes() + b"\nedited\n")
        findings = {f["path"]: f["issues"] for f in self.worker().validate()[1]}
        self.assertIn("beside copy missing", findings["A.pdf"])
        self.assertIn("library copy differs from beside copy", findings["B.pdf"])
        self.assertIn("copy was edited after conversion", findings["B.pdf"])


# ------------------------------------------------------------------ F23 deletion, reappearance

class T05Deletion(Env):
    def test_generated_beside_copy_retired_manual_kept(self):
        make_pdf(self.src / "Scanned-Test.pdf", [["delete me"]])
        make_pdf(self.src / "Hand.pdf", [["hand made"]])
        (self.src / ("Hand" + SUFFIX)).write_text("--- Page 1 ---\nhand text\n", "utf-8")
        make_pdf(self.src / "Edited.pdf", [["edited copy"]])
        backdate_tree(self.src)
        self.run_once()
        lib_bytes = self.lib("Sample", "Scanned-Test" + SUFFIX).read_bytes()
        ed = self.src / ("Edited" + SUFFIX)
        ed.write_bytes(ed.read_bytes() + b"\nmy note\n")
        for n in ("Scanned-Test.pdf", "Hand.pdf", "Edited.pdf"):
            (self.src / n).unlink()
        self.run_once()
        retired = list((self.library / "_Retired").rglob("*.md"))
        names = sorted(p.name for p in retired)
        self.assertIn("Scanned-Test" + SUFFIX, names)
        self.assertIn("(beside copy) Scanned-Test" + SUFFIX, names)
        self.assertFalse((self.src / ("Scanned-Test" + SUFFIX)).exists())
        for p in retired:
            if p.name.endswith("Scanned-Test" + SUFFIX):
                self.assertEqual(p.read_bytes(), lib_bytes, "retired copy content changed")
        self.assertTrue((self.src / ("Hand" + SUFFIX)).exists(), "hand-made copy moved")
        self.assertTrue(ed.exists(), "edited generated copy moved")
        self.assertEqual(self.row("Scanned-Test.pdf")["status"], "orphan")
        from ftc.register import SearchIndex
        self.assertEqual(SearchIndex(self.state, "sample", readonly=True).search("delete"), [])
        catalog = self.lib("Sample", "_CATALOG.md").read_text("utf-8")
        self.assertNotIn("Scanned-Test", catalog)

    def test_keep_policy(self):
        self.write_cfg(orphan_beside="keep")
        make_pdf(self.src / "K.pdf", [["keep policy"]])
        old(self.src / "K.pdf")
        self.run_once()
        (self.src / "K.pdf").unlink()
        self.run_once()
        self.assertTrue((self.src / ("K" + SUFFIX)).exists())

    def test_source_reappears(self):
        make_pdf(self.src / "Back.pdf", [["comes back"]])
        old(self.src / "Back.pdf")
        self.run_once()
        data = (self.src / "Back.pdf").read_bytes()
        (self.src / "Back.pdf").unlink()
        self.run_once()
        (self.src / "Back.pdf").write_bytes(data)
        old(self.src / "Back.pdf")
        self.run_once()
        r = self.row("Back.pdf")
        self.assertEqual(r["status"], "success")
        self.assertFalse(r["library_path"].startswith("_Retired"))
        self.assertTrue((self.src / ("Back" + SUFFIX)).exists())
        self.assertEqual(self.worker().validate()[1], [])


# ------------------------------------------------------------------ guards

class T06Guards(Env):
    def make_many(self, n):
        for i in range(n):
            make_pdf(self.src / f"F{i:02d}.pdf", [[f"guard file {i}"]])
        backdate_tree(self.src)
        self.run_once()

    def test_mass_retire_held_then_allowed(self):
        self.make_many(15)
        for i in range(12):
            (self.src / f"F{i:02d}.pdf").unlink()
        self.run_once()
        w = self.worker()
        self.assertEqual(w.reg.counts().get("orphan", 0), 0)
        self.assertFalse((self.library / "_Retired").exists())
        self.assertTrue(w.reg.get_state("retire_hold:Sample"))
        w.reg.set_state("retire_allow:Sample", True)
        self.run_once()
        self.assertEqual(self.worker().reg.counts().get("orphan"), 12)

    def test_missing_or_empty_root_changes_nothing(self):
        self.make_many(3)
        os.rename(self.src, self.src.with_name("Gone"))
        self.run_once()
        w = self.worker()
        self.assertEqual(w.reg.counts().get("orphan", 0), 0)
        self.src.mkdir()                       # an empty folder where the share should be
        self.run_once()
        self.assertEqual(self.worker().reg.counts().get("orphan", 0), 0)
        ev = [e["detail"] for e in self.worker().reg.con.execute("SELECT detail FROM events WHERE action='scan_error'")]
        self.assertTrue(any("not found" in e for e in ev) and any("empty" in e for e in ev), ev)

    def test_require_mounts(self):
        self.write_cfg(require_mounts=True)
        make_pdf(self.src / "M.pdf", [["mount"]])
        old(self.src / "M.pdf")
        self.assertEqual(self.run_once(), 0)
        self.assertIsNone(self.row("M.pdf"))

    def test_symlinks_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        make_pdf(outside / "Secret.pdf", [["outside the collection"]])
        old(outside / "Secret.pdf")
        os.symlink(outside / "Secret.pdf", self.src / "Link.pdf")
        os.symlink(outside, self.src / "LinkDir")
        self.run_once()
        w = self.worker()
        self.assertEqual(w.reg.files(), [])
        self.assertEqual(list(outside.glob("*.md")), [])

    def test_symlinked_library_target_refused(self):
        target = self.tmp / "elsewhere.md"
        target.write_text("do not touch", "utf-8")
        (self.library / "x.md").symlink_to(target)
        with self.assertRaises(UnsafePath):
            atomic_write(self.library / "x.md", b"new", self.library)
        with self.assertRaises(UnsafePath):
            atomic_write(self.library / ".." / "escape.md", b"new", self.library)
        self.assertEqual(target.read_text("utf-8"), "do not touch")

    def test_stray_library_file_not_overwritten(self):
        (self.library / "Sample").mkdir()
        stray = self.library / "Sample" / ("Notice" + SUFFIX)
        stray.write_text("someone else's file", "utf-8")
        make_pdf(self.src / "Notice.pdf", [["stray"]])
        old(self.src / "Notice.pdf")
        self.run_once()
        self.assertEqual(stray.read_text("utf-8"), "someone else's file")
        r = self.row("Notice.pdf")
        self.assertNotEqual(Path(r["library_path"]).name.lower(), stray.name.lower())

    def test_case_insensitive_library_names(self):
        make_pdf(self.src / "Memo.pdf", [["upper"]])
        make_pdf(self.src / "memo.pdf", [["lower"]])
        backdate_tree(self.src)
        self.run_once()
        libs = [self.row(n)["library_path"].lower() for n in ("Memo.pdf", "memo.pdf")]
        self.assertNotEqual(libs[0], libs[1])

    def test_duplicate_content(self):
        make_pdf(self.src / "One.pdf", [["same content"]])
        (self.src / "Sub").mkdir()
        shutil.copy(self.src / "One.pdf", self.src / "Sub" / "Two.pdf")
        backdate_tree(self.src)
        self.run_once()
        a, b = self.row("One.pdf"), self.row("Sub/Two.pdf")
        self.assertEqual(b["duplicate_of"], a["id"])
        os.rename(self.src / "Sub" / "Two.pdf", self.src / "Sub" / "Three.pdf")
        self.run_once()
        self.assertIsNotNone(self.row("Sub/Three.pdf"))
        self.assertEqual(self.row("One.pdf")["status"], "success")
        self.assertEqual(self.worker().validate()[1], [])

    def test_failure_between_copies_recovers(self):
        from ftc import worker as wm
        make_pdf(self.src / "W.pdf", [["write failure"]])
        old(self.src / "W.pdf")
        real = wm.atomic_write

        def failing(path, data, root=None, *checks):
            if str(path).startswith(str(self.library)) and path.name.endswith(SUFFIX):
                raise OSError(28, "No space left on device")
            return real(path, data, root, *checks)
        wm.atomic_write = failing
        try:
            self.run_once()
        finally:
            wm.atomic_write = real
        self.assertEqual(self.row("W.pdf")["status"], "retry")
        w = self.worker()
        w.reg.con.execute("UPDATE files SET next_try='2000-01-01T00:00:00+02:00'")
        w.reg.con.commit()
        self.run_once()
        r = self.row("W.pdf")
        self.assertEqual(r["status"], "success")
        self.assertEqual((self.shares / r["beside_path"]).read_bytes(), (self.library / r["library_path"]).read_bytes())

    def test_source_changes_during_conversion(self):
        from ftc.worker import Worker
        make_pdf(self.src / "C.pdf", [["version one"]])
        old(self.src / "C.pdf")
        real = Worker.convert

        def convert(self_, row, src, ocr):
            res = real(self_, row, src, ocr)
            make_pdf(src, [["version two"]])
            return res
        Worker.convert = convert
        try:
            self.run_once()
        finally:
            Worker.convert = real
        r = self.row("C.pdf")
        self.assertEqual(r["status"], "retry")
        self.assertFalse((self.src / ("C" + SUFFIX)).exists())
        self.assertEqual(r["sha256"], sha256_file(self.src / "C.pdf"))
        w = self.worker()
        w.reg.con.execute("UPDATE files SET next_try='2000-01-01T00:00:00+02:00'")
        w.reg.con.commit()
        old(self.src / "C.pdf")
        self.run_once()
        self.assertIn("version two", (self.src / ("C" + SUFFIX)).read_text("utf-8"))
        self.assertEqual(self.worker().validate()[1], [])

    def test_ocr_window_enforced(self):
        self.write_cfg(ocr_window="03:00-03:01", ocr_daytime_max_pages=0)
        make_scanned_pdf(self.src / "Scan.pdf", ["DEFER ME"], self.tmp)
        make_png(self.src / "Pic.png", ["DEFER IMAGE"], self.tmp)
        make_pdf(self.src / "Text.pdf", [["text pdf converts by day because it has a real text layer"]])
        backdate_tree(self.src)
        from ftc import common as c
        if c.in_window("03:00-03:01"):
            self.skipTest("clock inside test window")
        self.run_once()
        self.assertEqual(self.row("Scan.pdf")["status"], "deferred")
        self.assertEqual(self.row("Pic.png")["status"], "deferred")
        self.assertEqual(self.row("Text.pdf")["status"], "success")

    def test_zip_expansion_limit(self):
        self.write_cfg(max_unzipped_mb=1)
        with zipfile.ZipFile(self.src / "Bomb.docx", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b"0" * (3 * 1024 * 1024))
        old(self.src / "Bomb.docx")
        self.run_once()
        self.assertEqual(self.row("Bomb.docx")["status"], "too_large")


class T07Config(unittest.TestCase):
    def test_collection_validation(self):
        cols, errors = validate_collections([
            {"name": "Good", "path": "Office/Building Notices"},
            {"name": "Up", "path": "../etc"},
            {"name": "Abs", "path": "/mnt/tank/Finance"},
            {"name": "_Retired", "path": "X"},
            {"name": "a/b", "path": "Y"},
            {"name": "good", "path": "Z"},
            {"name": "إشعارات", "path": "Office/A"},
            {"name": "سياسات", "path": "Office/B"},
        ])
        self.assertEqual([c["name"] for c in cols], ["Good", "إشعارات", "سياسات"])
        self.assertEqual(len([e for e in errors if not e.startswith("notice:")]), 4)
        self.assertEqual([x["path"] for x in cols[0]["sources"]], ["Office/Building Notices", "Z"])
        self.assertTrue(cols[0]["labelled"])
        merged, _ = validate_collections([{"name": "Building Notices", "path": "A"}, {"name": "building notices", "path": "B"},
                                          {"name": "ＢＵＩＬＤＩＮＧ Notices", "path": "C"}])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]["sources"]), 3)
        _, errs = validate_collections([{"name": "N", "paths": ["A/2018", "B/2018"]}])
        self.assertTrue(errs and "label" in errs[0])
        self.assertNotEqual(cols[1]["slug"], cols[2]["slug"])
        self.assertEqual(cols[0]["slug"], "good")          # 1.0.0 slug kept for ASCII names


class T08Overlap(Env):
    collections = [{"name": "Parent", "path": "Office"}, {"name": "Child", "path": "Office/Sub"},
                   {"name": "Same", "path": "office"}]

    def test_overlapping_collections_processed_once(self):
        (self.shares / "Office/Sub").mkdir(parents=True, exist_ok=True)
        make_pdf(self.shares / "Office/Sub/N.pdf", [["nested"]])
        old(self.shares / "Office/Sub/N.pdf")
        self.run_once()
        w = self.worker()
        self.assertEqual([c["name"] for c in w.collections()], ["Parent"])
        self.assertEqual(len(w.reg.files()), 1)


# ------------------------------------------------------------------ web authorization

class T09Web(Env):
    collections = [{"name": "Alpha", "path": "S/Alpha"}, {"name": "Beta", "path": "S/Beta"}]

    def setUp(self):
        super().setUp()
        make_pdf(self.shares / "S/Alpha/<script>alpha.pdf", [["alpha secret words"]])
        make_pdf(self.shares / "S/Beta/beta.pdf", [["beta secret words"]])
        backdate_tree(self.shares)
        self.run_once()
        from ftc import web
        from ftc.register import control_db
        con = control_db(self.state)
        for u, role, cols in (("admin1", "admin", "*"), ("viewer1", "viewer", "Alpha")):
            con.execute("INSERT INTO users (username, pw_hash, role, collections) VALUES (?,?,?,?)",
                        (u, web.hash_password("correct horse 1"), role, cols))
        con.commit()
        web.FAILED.clear()
        web.APP = web.App()
        self.httpd = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        w = self.worker()
        self.alpha = w.reg.files(collection="Alpha")[0]["id"]
        self.beta = w.reg.files(collection="Beta")[0]["id"]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def req(self, method, path, body=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, urllib.parse.urlencode(body) if body else None, h)
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        return r.status, dict(r.getheaders()), data

    def login(self, user, pw="correct horse 1"):
        st, h, _ = self.req("POST", "/login", {"username": user, "password": pw})
        ck = h.get("Set-Cookie", "")
        return ck.split(";")[0] if "ftc_session=" in ck and st == 303 else None

    def csrf(self, cookie):
        _, _, page = self.req("GET", "/", cookie=cookie)
        return re.search(r"name=.csrf. value=.([^'\"]+)", page).group(1)

    def test_viewer_isolation(self):
        ck = self.login("viewer1")
        self.assertIsNotNone(ck)
        for path in (f"/doc?id={self.beta}", f"/text?id={self.beta}", f"/original?id={self.beta}"):
            st, _, body = self.req("GET", path, cookie=ck)
            self.assertEqual(st, 404, path)
            self.assertNotIn("beta secret", body)
        st, _, body = self.req("GET", "/search?q=secret", cookie=ck)
        self.assertIn("alpha", body.lower())
        self.assertNotIn("beta", body.lower())
        st, _, body = self.req("GET", "/search?q=secret&collection=Beta", cookie=ck)
        self.assertNotIn("beta.pdf", body)
        st, _, body = self.req("GET", "/documents?collection=Beta", cookie=ck)
        self.assertNotIn("beta.pdf", body)
        st, _, body = self.req("GET", "/", cookie=ck)
        self.assertNotIn("beta.pdf", body)
        self.assertNotIn("<script>alpha", body)            # file names are escaped
        self.assertIn("&lt;script&gt;alpha", body)
        for path in ("/reports", "/report?name=x.md", "/admin"):
            self.assertEqual(self.req("GET", path, cookie=ck)[0], 403, path)
        token = self.csrf(ck)
        st, _, _ = self.req("POST", "/admin/command", {"csrf": token, "command": "pause"}, ck)
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", f"/text?id={self.alpha}", cookie=ck)
        self.assertEqual(st, 200)

    def test_admin_csrf_logout_and_tokens(self):
        ck = self.login("admin1")
        st, _, _ = self.req("POST", "/admin/command", {"command": "pause"}, ck)
        self.assertEqual(st, 403, "command accepted without CSRF token")
        token = self.csrf(ck)
        st, h, _ = self.req("POST", "/admin/command", {"csrf": token, "command": "pause", "back": "//evil.test/"}, ck)
        self.assertEqual(st, 303)
        self.assertEqual(h["Location"], "/admin?m=sent")
        st, _, body = self.req("POST", "/admin/collections", {"csrf": token, "name": "X", "path": "../../etc"}, ck)
        self.assertEqual(st, 400)
        st, _, body = self.req("POST", "/admin/collections", {"csrf": token, "name": "_Retired", "path": "S/Alpha"}, ck)
        self.assertEqual(st, 400)
        from ftc.register import control_db
        raw = ck.split("=", 1)[1]
        self.assertIsNone(control_db(self.state).execute("SELECT 1 FROM sessions WHERE token=?", (raw,)).fetchone(),
                          "session token stored in clear")
        self.req("POST", "/logout", {"csrf": token}, ck)
        st, h, _ = self.req("GET", "/", cookie=ck)
        self.assertEqual(st, 303)

    def commands(self):
        from ftc.register import control_db
        return [json.loads(r["args"]) for r in control_db(self.state).execute(
            "SELECT args FROM commands WHERE command='set_collections' ORDER BY id")]

    def test_every_page_renders(self):
        self.worker().heartbeat()
        ck = self.login("admin1")
        for path in ("/", "/documents", f"/doc?id={self.alpha}", "/search?q=secret", "/problems", "/reports", "/admin",
                     "/folders", "/folders/add", "/folders/add?at=S", "/documents?collection=Alpha", "/documents?name=alpha",
                     "/connections", "/connections?name=alpha", f"/connections?id={self.alpha}", f"/doc?id={self.alpha}&view=both",
                     f"/doc?id={self.alpha}&view=original"):
            st, h, body = self.req("GET", path, cookie=ck)
            self.assertEqual(st, 200, path)
            self.assertNotIn("<script>alpha", body, path)
            self.assertNotIn("unsafe-inline", h["Content-Security-Policy"])
            self.assertIsNone(re.search(r"<[^>]+ (style|on[a-z]+)=", body), path)      # blocked by the policy above
        st, _, body = self.req("GET", f"/doc?id={self.alpha}&page=1", cookie=ck)
        self.assertIn("<section id='p1' class=here>", body)
        self.assertIn("alpha secret words", body)
        self.assertEqual(self.req("GET", "/nothing", cookie=ck)[0], 404)

    def test_static_files_need_no_login_and_nothing_else_is_served(self):
        for name in ("app.css", "app.js", "waves.svg", "favicon.ico", "icons.svg", "atkinson-400.woff2", "atkinson-700.woff2"):
            self.assertEqual(self.req("GET", f"/static/{name}")[0], 200, name)
        self.assertEqual(self.req("GET", "/favicon.ico")[0], 200)
        for name in ("../web.py", "..%2fweb.py", "web.py", ""):
            self.assertEqual(self.req("GET", f"/static/{name}")[0], 404, name)

    def test_folder_picker(self):
        (self.shares / "S/Gamma/Inner").mkdir(parents=True)
        make_pdf(self.shares / "S/Gamma/Inner/g.pdf", [["gamma words"]])
        (self.shares / "S/Gamma" / ("Hand" + SUFFIX)).write_text("by hand", "utf-8")
        os.symlink(self.tmp, self.shares / "S/Escape")
        ck = self.login("viewer1")
        self.assertEqual(self.req("GET", "/folders/add", cookie=ck)[0], 403)
        self.assertEqual(self.req("GET", "/folders", cookie=ck)[0], 403)
        self.assertEqual(self.req("POST", "/admin/collections", {"csrf": self.csrf(ck), "path": "S/Gamma"}, ck)[0], 403)
        ck = self.login("admin1")
        _, _, body = self.req("GET", "/folders/add?at=S", cookie=ck)
        self.assertIn("<span>Gamma</span></a>", body)
        self.assertNotIn("Escape", body)
        self.assertIn("<span class='pill ok'>Alpha</span>", body)                  # shown as already converted
        _, _, body = self.req("GET", "/folders/add?at=S%2FGamma", cookie=ck)
        self.assertIn("<dd>1</dd><dt>to convert", body)
        self.assertIn("<dd>1</dd><dt>text copies already there", body)
        self.assertIn("Add this folder", body)
        # a path pasted from Windows Explorer, or as the NAS knows it, opens the same folder
        for raw in (r"\\192.168.1.50\S\Gamma", "/mnt/tank/S/Gamma", "S/Gamma/"):
            _, _, body = self.req("GET", "/folders/add?at=" + urllib.parse.quote(raw), cookie=ck)
            self.assertIn("name='path' value='S/Gamma'", body, raw)
        for raw in ("../state", "S/../../state", "S/Escape", "/etc"):
            _, _, body = self.req("GET", "/folders/add?at=" + urllib.parse.quote(raw), cookie=ck)
            self.assertNotIn("ftc.yaml", body)
            self.assertNotIn("Add this folder", body, raw)
        # a folder that is not mounted gives the lines for the Compose file
        _, _, body = self.req("GET", "/folders/add?at=" + urllib.parse.quote(r"\\192.168.1.50\Finance\Cost $ 2026"), cookie=ck)
        self.assertIn("/mnt/tank/Finance/Cost $$ 2026:/shares/Finance/Cost $$ 2026", body)
        self.assertIn(":ro", body)

    def test_two_folder_changes_in_a_row_both_count(self):
        for n in ("Gamma", "Delta"):
            (self.shares / "S" / n).mkdir(parents=True)
        ck = self.login("admin1")
        token = self.csrf(ck)
        for n in ("Gamma", "Delta"):                       # faster than the worker looks (20 s)
            self.assertEqual(self.req("POST", "/admin/collections", {"csrf": token, "path": f"S/{n}", "name": n, "library": "1"}, ck)[0], 303)
        self.worker().handle_commands()
        self.assertEqual([c["name"] for c in common.load_config(self.cfg_path)["collections"]], ["Alpha", "Beta", "Gamma", "Delta"])

    def test_adding_folders(self):
        for n in ("Gamma", "Delta", "Delta/Sub", "Epsilon"):
            (self.shares / "S" / n).mkdir(parents=True, exist_ok=True)
        ck = self.login("admin1")
        token = self.csrf(ck)

        def add(**f):
            return self.req("POST", "/admin/collections", dict({"csrf": token, "library": "1"}, **f), ck)
        st, h, _ = add(path="S/Gamma", name="Gamma")
        self.assertEqual((st, h.get("Location")), (303, "/folders?m=added"))
        # a second change before the worker has applied the first must not undo it
        self.assertEqual(add(path="S/Delta", collection="Gamma")[0], 303)
        last = self.commands()[-1]["collections"]
        self.assertEqual([c["name"] for c in last], ["Alpha", "Beta", "Gamma"])
        self.assertEqual(last[2]["paths"], ["S/Gamma", "S/Delta"])
        n = len(self.commands())
        self.assertIn("already converted as part of Gamma", add(path="S/Delta/Sub", name="X")[2])     # inside
        self.assertIn("already belongs to", add(path="S", name="X")[2])                               # contains
        self.assertIn("migrate-register", add(path="S/Epsilon", collection="Alpha")[2])               # would stop Alpha
        self.assertIn("already a collection called Alpha", add(path="S/Epsilon", name="alpha")[2])
        self.assertIn("at least one place", add(path="S/Epsilon", name="E", library="")[2])
        self.assertIn("no access", add(path="S/Nowhere", name="N")[2])
        self.assertEqual(len(self.commands()), n, "a refused change was queued")
        self.assertEqual(self.req("POST", "/admin/collections", {"csrf": token, "edit": "Alpha", "library": "1",
                                                                  "exclude": "*.tmp, Drafts/*"}, ck)[0], 303)
        self.assertEqual(self.req("POST", "/admin/collections", {"csrf": token, "remove": "Beta"}, ck)[0], 303)
        w = self.worker()
        w.handle_commands()                                # the worker accepts what the page sends
        cols = {c["name"]: c for c in common.load_config(self.cfg_path)["collections"]}
        self.assertEqual(sorted(cols), ["Alpha", "Gamma"])
        self.assertEqual((cols["Alpha"]["beside"], cols["Alpha"]["exclude"]), (False, ["*.tmp", "Drafts/*"]))
        self.assertTrue((self.shares / "S/Beta" / ("beta" + SUFFIX)).exists(), "removing a collection touched a copy")

    def test_throttling_and_health(self):
        for _ in range(5):
            self.assertIsNone(self.login("viewer1", "wrong password!"))
        st, _, body = self.req("POST", "/login", {"username": "viewer1", "password": "correct horse 1"})
        self.assertIn("Too many attempts", body)
        st, _, body = self.req("GET", "/healthz")
        h = json.loads(body)
        self.assertIn(h["status"], ("stale", "ok", "paused", "attention"))
        self.assertNotIn("alpha", body.lower())
        self.assertEqual(set(h), {"status", "heartbeat_age_s", "last_cycle_age_s", "paused", "version"})


# ------------------------------------------------------------------ health and databases

class T10Health(Env):
    def test_health_and_check_db(self):
        make_pdf(self.src / "H.pdf", [["health"]])
        old(self.src / "H.pdf")
        w = self.worker()
        w.run_once()
        w.heartbeat()
        from ftc.health import check_databases, worker_health
        self.assertEqual(worker_health(common.load_config(self.cfg_path))["status"], "ok")
        res = check_databases(common.load_config(self.cfg_path))
        self.assertTrue(all(v == "ok" for v in res.values()), res)


# ------------------------------------------------------------------ several folders in one collection, F25 to F31

NOTICES = "Office/Building Notices"
YEARS = ["Notices 2001", "Notices 2002", "Notices 2003"]
YEARS8 = [f"Notices {y}" for y in (2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008)]


class T12MultiFolder(Env):
    collections = [{"name": "Building Notices", "paths": [f"{NOTICES}/{y}" for y in YEARS]}]

    def setUp(self):
        super().setUp()
        self.root = self.shares / NOTICES
        for y in YEARS:
            (self.root / y).mkdir(parents=True, exist_ok=True)
            make_pdf(self.root / y / "Common.pdf", [[f"common name in {y} with enough text to skip OCR"]])
            make_pdf(self.root / y / f"Only {y}.pdf", [[f"only in {y} with enough text to skip OCR here"]])
        (self.root / YEARS[2] / "Sub").mkdir()
        make_pdf(self.root / YEARS[2] / "Sub" / "Deep.pdf", [["deep file with enough text to skip OCR here"]])
        backdate_tree(self.root)

    def test_same_names_in_different_folders(self):
        self.run_once()
        w = self.worker()
        rows = w.reg.files()
        self.assertEqual(len(rows), 7)
        self.assertEqual({r["status"] for r in rows}, {"success"})
        for y in YEARS:
            self.assertTrue((self.root / y / ("Common" + SUFFIX)).exists())
            self.assertTrue(self.lib("Building Notices", y, "Common" + SUFFIX).exists())
            self.assertIn(y, self.lib("Building Notices", y, "Common" + SUFFIX).read_text("utf-8"))
        self.assertTrue(self.lib("Building Notices", YEARS[2], "Sub", "Deep" + SUFFIX).exists())
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.worker().validate()[1], [])

    def test_move_between_folders_and_one_folder_missing(self):
        self.run_once()
        os.rename(self.root / YEARS[0] / f"Only {YEARS[0]}.pdf", self.root / YEARS[1] / "Moved in.pdf")
        self.run_once()
        r = self.row(f"{YEARS[1]}/Moved in.pdf", "Building Notices")
        self.assertIsNotNone(r)
        self.assertEqual(self.fm(self.shares / r["beside_path"])["source_folder"], f"{NOTICES}/{YEARS[1]}")
        # one folder disappears (unmounted): its entries are untouched, the others still work
        os.rename(self.root / YEARS[2], self.root / "away")
        (self.root / YEARS[0] / "Common.pdf").unlink()
        self.run_once()
        w = self.worker()
        st = {r["rel_path"]: r["status"] for r in w.reg.files()}
        self.assertEqual(st[f"{YEARS[0]}/Common.pdf"], "orphan")
        self.assertEqual(st[f"{YEARS[2]}/Common.pdf"], "success")
        self.assertEqual(st[f"{YEARS[2]}/Sub/Deep.pdf"], "success")

    def test_incomplete_walk_skips_deletions(self):
        self.run_once()
        (self.root / YEARS[1] / "Common.pdf").unlink()
        from ftc import worker as wm
        real = wm.os.walk

        def walk(top, onerror=None, **kw):
            for item in real(top, onerror=onerror, **kw):
                yield item
            if onerror and YEARS[1] in str(top):
                onerror(PermissionError(13, "Permission denied", str(top) + "/Locked"))
        wm.os.walk = walk
        try:
            self.run_once()
        finally:
            wm.os.walk = real
        self.assertEqual(self.row(f"{YEARS[1]}/Common.pdf", "Building Notices")["status"], "success")
        self.run_once()
        self.assertEqual(self.row(f"{YEARS[1]}/Common.pdf", "Building Notices")["status"], "orphan")

    def test_removing_a_folder_blocks_until_migrate(self):
        self.run_once()
        self.write_cfg(collections=[{"name": "Building Notices", "paths": [f"{NOTICES}/{y}" for y in YEARS[:2]]}])
        (self.root / YEARS[0] / "Common.pdf").unlink()
        self.run_once()
        w = self.worker()
        self.assertEqual(w.reg.counts().get("orphan", 0), 0, "something was retired while blocked")
        self.assertTrue(w.reg.get_state("identity_block:Building Notices"))
        summary, lines, _ = w.migrate_register(confirm=True)
        self.assertEqual(summary["detach"], 3)
        self.run_once()
        st = {r["rel_path"]: r["status"] for r in self.worker().reg.files()}
        self.assertEqual(st[f"{YEARS[0]}/Common.pdf"], "orphan")
        self.assertEqual(st[f"{YEARS[2]}/Common.pdf"], "detached")
        self.assertTrue((self.root / YEARS[2] / ("Common" + SUFFIX)).exists(), "detached copy touched")


@unittest.skipUnless(ORIG_PKG := os.environ.get("FTC_ORIG_PACKAGE"), "set FTC_ORIG_PACKAGE to the 1.0.0 package folder")
class T13RegisterRecovery(Env):
    """Reproduce FTC-F25 with the 1.0.0 package (several entries with the same name), then recover."""
    collections = [{"name": "Building Notices", "path": f"{NOTICES}/{y}"} for y in YEARS8]

    def cli(self, pkg, *args):
        env = dict(os.environ, PYTHONPATH=str(pkg), FTC_CONFIG=str(self.cfg_path))
        # cwd is the package folder: "python -m ftc" would otherwise import the ftc folder of the
        # current directory, whatever PYTHONPATH says
        return subprocess.run([sys.executable, "-m", "ftc", *args], env=env, capture_output=True, text=True,
                              timeout=300, cwd=str(pkg))

    def test_reproduce_and_recover(self):
        root = self.shares / NOTICES
        for y in YEARS8:
            (root / y).mkdir(parents=True, exist_ok=True)
            make_pdf(root / y / "Common.pdf", [[f"common name in {y} with enough text to skip OCR"]])
            make_pdf(root / y / "Same everywhere.pdf", [["identical content in every folder, same hash, enough text"]])
            for i in range(5):
                make_pdf(root / y / f"Notice {y[-4:]}-{i}.pdf", [[f"notice {i} of {y} with enough text to skip OCR"]])
        backdate_tree(root)
        total = 8 * 7
        before = {str(p): sha256_file(p) for p in root.rglob("*.pdf")}

        r = self.cli(ORIG_PKG, "run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.cli(ORIG_PKG, "run")          # the second 1.0.0 cycle, as on the NAS
        w = self.worker()
        orphans_100 = w.reg.counts().get("orphan", 0)
        sys.stderr.write(f"\n[evidence] after 1.0.0: {w.reg.counts()} for {total} present sources\n")
        self.assertGreater(orphans_100, 0, "1.0.0 did not reproduce the fault")
        self.assertTrue(all(Path(p).exists() for p in before), "a source really disappeared")

        r = self.cli(HERE, "run")
        self.assertIn("0 files processed", r.stdout, r.stdout + r.stderr)
        self.assertEqual(self.worker().reg.counts().get("orphan", 0), orphans_100, "1.0.1 changed state while blocked")
        self.assertIn("migrate-register", self.cli(HERE, "audit").stdout)

        dry = self.cli(HERE, "migrate-register")
        self.assertIn("Dry run", dry.stdout)
        self.assertEqual(self.worker().reg.counts().get("orphan", 0), orphans_100)
        done = self.cli(HERE, "migrate-register", "--confirm")
        sys.stderr.write("[evidence] migrate: " + done.stdout.strip().splitlines()[-2] + "\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        backups = list((self.state / "register" / "backups").glob("pre-migrate-*/register.db"))
        self.assertEqual(len(backups), 1)
        import sqlite3
        self.assertEqual(sqlite3.connect(backups[0]).execute(
            "SELECT COUNT(*) FROM files WHERE status='orphan'").fetchone()[0], orphans_100, "backup is not the pre-migration state")
        again = self.cli(HERE, "migrate-register", "--confirm")          # repeat migration is a no-op
        self.assertIn('"rekey": 0, "restore": 0, "requeue": 0, "detach": 0, "conflict": 0', again.stdout, again.stdout)
        self.assertEqual(len(list((self.state / "register" / "backups").glob("pre-migrate-*"))), 1)

        r = self.cli(HERE, "run")
        w = self.worker()
        rows = w.reg.files()
        self.assertEqual(len(rows), total, [x["rel_path"] for x in rows])
        self.assertEqual({x["status"] for x in rows}, {"success"}, {x["rel_path"]: x["status"] for x in rows})
        for x in rows:
            self.assertEqual(expected := w.coll("Building Notices") and x["share_rel"],
                             f"{NOTICES}/{x['rel_path']}", expected)
            b, l = self.shares / x["beside_path"], self.library / x["library_path"]
            self.assertEqual(b.read_bytes(), l.read_bytes())
            self.assertEqual(self.fm(b)["source_sha256"], sha256_file(self.shares / x["share_rel"]))
        after = {str(p): sha256_file(p) for p in root.rglob("*.pdf")}
        self.assertEqual(before, after, "an original changed")
        sys.stderr.write(f"[evidence] after 1.0.1 run: {w.reg.counts()}, originals unchanged {len(after)}/{len(before)}\n")
        v = self.cli(HERE, "validate")
        self.assertIn("0 with issues", v.stdout, v.stdout)
        events_before = w.reg.con.execute("SELECT COUNT(*) FROM events WHERE action IN"
                                          " ('converted','moved','source_deleted')").fetchone()[0]
        for _ in range(2):                                                # two unchanged cycles
            self.assertEqual(self.cli(HERE, "run").stdout.strip().splitlines()[-1], "0 files processed")
        w = self.worker()
        self.assertEqual(w.reg.con.execute("SELECT COUNT(*) FROM events WHERE action IN"
                                           " ('converted','moved','source_deleted')").fetchone()[0], events_before)
        self.assertEqual(w.reg.counts(), {"success": total})
        same = [x for x in w.reg.files() if x["rel_path"].endswith("Same everywhere.pdf")]
        self.assertEqual(len(same), 8)
        self.assertEqual(len({x["share_rel"] for x in same}), 8)


# ------------------------------------------------------------------ upgrade and rollback

ORIG = os.environ.get("FTC_ORIG_PACKAGE")


@unittest.skipUnless(ORIG and Path(ORIG, "ftc").is_dir(), "set FTC_ORIG_PACKAGE to the 1.0.0 package folder")
class T11UpgradeRollback(Env):
    def cli(self, pkg, *args):
        env = dict(os.environ, PYTHONPATH=str(pkg), FTC_CONFIG=str(self.cfg_path))
        # cwd is the package folder: "python -m ftc" would otherwise import the ftc folder of the
        # current directory, whatever PYTHONPATH says
        return subprocess.run([sys.executable, "-m", "ftc", *args], env=env, capture_output=True, text=True,
                              timeout=300, cwd=str(pkg))

    def test_state_written_by_100_is_used_by_101_and_back(self):
        make_pdf(self.src / "U.pdf", [["upgrade test"]])
        pandoc(self.src / "U2.docx", "upgrade docx")
        backdate_tree(self.src)
        r = self.cli(ORIG, "run")
        self.assertIn("2 files processed", r.stdout, r.stderr)
        r = self.cli(HERE, "run")
        self.assertIn("0 files processed", r.stdout, r.stderr)
        r = self.cli(HERE, "validate")
        self.assertIn("0 with issues", r.stdout, r.stdout + r.stderr)
        os.rename(self.src / "U.pdf", self.src / "U-moved.pdf")
        r = self.cli(HERE, "run")
        self.assertEqual(self.fm(self.src / ("U-moved" + SUFFIX))["source_file"], "U-moved.pdf")
        r = self.cli(ORIG, "run")                       # rollback: 1.0.0 reads the 1.0.1 state
        self.assertIn("0 files processed", r.stdout, r.stderr)
        r = self.cli(ORIG, "status")
        self.assertEqual(r.returncode, 0, r.stderr)


# ------------------------------------------------------------------ 1.0.2 fixes

class T14HandMadeCopiesOnMove(Env):
    HAND = "--- Page 1 ---\nhand made text, long enough for the page check\n"

    def test_move_never_overwrites_hand_made_copy(self):
        make_pdf(self.src / "N.pdf", [["notice body text that is long enough to skip OCR"]])
        backdate_tree(self.src)
        self.run_once()
        (self.src / "Archive").mkdir()
        hand = self.src / "Archive" / ("N" + SUFFIX)
        hand.write_text(self.HAND, "utf-8")
        os.rename(self.src / "N.pdf", self.src / "Archive" / "N.pdf")
        self.run_once()
        self.assertEqual(hand.read_text("utf-8"), self.HAND)
        r = self.row("Archive/N.pdf")
        self.assertNotEqual(Path(r["beside_path"]).name, hand.name)
        self.assertIn("notice body text", (self.shares / r["beside_path"]).read_text("utf-8"))
        self.assertFalse((self.src / ("N" + SUFFIX)).exists(), "old generated copy left behind")
        self.assertEqual(self.worker().validate()[1], [])
        self.assertEqual(self.run_once(), 0)

    def check_pair(self, new_pdf, new_md, text=None):
        make_pdf(self.src / "M.pdf", [["notice body text that is long enough to skip OCR"]])
        (self.src / ("M" + SUFFIX)).write_text(self.HAND, "utf-8")
        backdate_tree(self.src)
        self.run_once()
        (self.src / "Archive").mkdir()
        os.rename(self.src / "M.pdf", self.src / "Archive" / new_pdf)
        os.rename(self.src / ("M" + SUFFIX), self.src / "Archive" / new_md)
        if text:
            (self.src / "Archive" / new_md).write_text(text, "utf-8")
        self.run_once()
        r = self.row(f"Archive/{new_pdf}")
        self.assertEqual(r["beside_path"], f"Sample/TestFolder/Archive/{new_md}")
        self.assertEqual(r["output_origin"], "manual")
        self.assertEqual((self.shares / r["beside_path"]).read_text("utf-8"), text or self.HAND)
        self.assertEqual((self.library / r["library_path"]).read_text("utf-8"), text or self.HAND)
        self.assertEqual(self.worker().validate()[1], [])
        self.assertEqual(self.run_once(), 0)

    def test_hand_made_copy_moved_with_its_document(self):
        self.check_pair("M.pdf", "M" + SUFFIX)

    def test_hand_made_copy_moved_and_renamed_with_its_document(self):
        self.check_pair("M2.pdf", "M2" + SUFFIX)

    def test_hand_made_copy_moved_but_not_renamed(self):
        self.check_pair("M2.pdf", "M" + SUFFIX)

    def test_hand_made_copy_moved_and_edited(self):
        self.check_pair("M.pdf", "M" + SUFFIX, self.HAND + "one more line typed by a person\n")


class T15RetireReleaseOnce(Env):
    def setUp(self):
        super().setUp()
        self.away = self.tmp / "away"
        self.away.mkdir()
        for i in range(15):
            make_pdf(self.src / f"F{i:02d}.pdf", [[f"guard file number {i} with enough text to skip OCR"]])
        backdate_tree(self.src)
        self.run_once()
        self.shift(self.src, self.away)
        self.run_once()
        self.assertTrue(self.worker().reg.get_state("retire_hold:Sample"))

    def shift(self, a, b):
        for i in range(12):
            os.rename(a / f"F{i:02d}.pdf", b / f"F{i:02d}.pdf")

    def test_unused_release_expires_at_next_scan(self):
        self.worker().reg.set_state("retire_allow:Sample", True)
        self.shift(self.away, self.src)
        self.run_once()                              # nothing is missing any more
        self.shift(self.src, self.away)              # a later, separate loss
        self.run_once()
        w = self.worker()
        self.assertEqual(w.reg.counts().get("orphan", 0), 0)
        self.assertTrue(w.reg.get_state("retire_hold:Sample"))

    def test_hold_clears_when_files_return(self):
        os.rename(self.src, self.src.with_name("offline"))
        self.run_once()                              # nothing could be checked: the hold stays
        self.assertTrue(self.worker().reg.get_state("retire_hold:Sample"))
        os.rename(self.src.with_name("offline"), self.src)
        self.shift(self.away, self.src)
        self.run_once()
        self.assertFalse(self.worker().reg.get_state("retire_hold:Sample"))


class T16QueueWithOfflineFolder(Env):
    collections = [{"name": "C", "paths": ["S/one", "S/two"]}]

    def test_offline_folder_does_not_block_the_queue(self):
        one, two = self.shares / "S/one", self.shares / "S/two"
        for i in range(45):                          # more than one batch, newer than the other folder
            make_pdf(one / f"A{i}.pdf", [[f"file {i} in one with enough text to skip OCR"]])
        make_pdf(two / "B.pdf", [["file in two with enough text to skip OCR at all"]])
        backdate_tree(self.shares)
        old(two / "B.pdf", 9000)
        self.worker().scan_all()
        os.rename(one, self.tmp / "gone")
        self.assertEqual(self.run_once(), 1)
        self.assertEqual(self.row("two/B.pdf", "C")["status"], "success")
        self.assertEqual(self.worker().reg.counts().get("queued"), 45)
        os.rename(self.tmp / "gone", one)
        self.assertEqual(self.run_once(), 45)



# ------------------------------------------------------------------ 1.4.0 relations

class T17Relations(T09Web):
    """How documents relate, and that a reader never learns of a document outside their collections."""
    collections = [{"name": "Alpha", "path": "S/Alpha"}, {"name": "Beta", "path": "S/Beta"}]

    def setUp(self):
        Env.setUp(self)
        A, B = self.shares / "S/Alpha", self.shares / "S/Beta"
        fire = "Emergency staircase lighting cleaning elevators maintenance basement ventilation"
        make_pdf(A / "Notice 1-2021 Fire inspection.pdf", [["Notice No. 1/2021 to all tenants", "First text."]])
        make_pdf(A / "Notice 1-2022 Fire inspection.pdf", [["Notice No. 1/2022 to all tenants", "This replaces Notice No. 1/2021 from 01/12/2021."]])
        make_pdf(A / "Circular 1-2021 Holidays.pdf", [["Circular about public holidays this year"]])
        make_pdf(A / "Caretaker manual.pdf", [[fire, "Building staff follow these steps"]])
        make_pdf(A / "Kitchen guide.pdf", [["Short guide for the kitchen team", fire]])
        for i in range(6):
            make_pdf(A / f"Other {'abcdef'[i]}.pdf", [[f"Unrelated matter about parking and canteen topic {'abcdef'[i]}"]])
        make_pdf(B / "Secret review.pdf", [["Review of Notice (1) of 2021 and the Caretaker manual 2020 edition", fire]])
        make_pdf(B / "Caretaker manual 2020 edition.pdf", [["Retired text"]])
        (B / "same.pdf").write_bytes((A / "Notice 1-2021 Fire inspection.pdf").read_bytes())
        backdate_tree(self.shares)
        self.run_once()
        from ftc import web
        from ftc.register import control_db
        con = control_db(self.state)
        for u, role, cols in (("admin1", "admin", "*"), ("viewer1", "viewer", "Alpha")):
            con.execute("INSERT INTO users (username, pw_hash, role, collections) VALUES (?,?,?,?)",
                        (u, web.hash_password("correct horse 1"), role, cols))
        con.commit()
        web.FAILED.clear()
        web.APP = web.App()
        self.httpd = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def related(self, rel, collection, names=("Alpha", "Beta")):
        from ftc.register import Register
        from ftc.relations import Finder
        reg = Register(self.state, readonly=True)
        row = reg.get(collection, rel)
        cols = [c for c in common.load_config(self.cfg_path)["collections"] if c["name"] in names]
        text = (self.library / row["library_path"]).read_text("utf-8")
        return {(x["kind"], Path(x["row"]["rel_path"]).stem) for x in Finder(self.state, cols, reg).related(row, text)}

    def test_relations(self):
        self.assertEqual(self.related("Notice 1-2021 Fire inspection.pdf", "Alpha"), {
            ("same", "same"), ("mentioned_by", "Notice 1-2022 Fire inspection"), ("mentioned_by", "Secret review")})
        # 01/12/2021 is a date, and Circular 1-2021 is another document than Notice 1/2021
        self.assertEqual(self.related("Notice 1-2022 Fire inspection.pdf", "Alpha"), {("mentions", "Notice 1-2021 Fire inspection")})
        self.assertIn(("similar", "Kitchen guide"), self.related("Caretaker manual.pdf", "Alpha"))
        self.assertIn(("mentions", "Caretaker manual 2020 edition"), self.related("Secret review.pdf", "Beta"))

    def test_relations_stay_inside_the_readers_collections(self):
        self.assertEqual(self.related("Notice 1-2021 Fire inspection.pdf", "Alpha", ("Alpha",)),
                         {("mentioned_by", "Notice 1-2022 Fire inspection")})
        ck, admin = self.login("viewer1"), self.login("admin1")
        reg = self.worker().reg
        fid, secret = reg.get("Alpha", "Notice 1-2021 Fire inspection.pdf")["id"], reg.get("Beta", "Secret review.pdf")["id"]
        for path in (f"/doc?id={fid}", f"/connections?id={fid}", "/connections", "/connections?name=review", "/documents?name=review", "/", "/suggest?q=review", "/suggest?q=same",
                     "/search?q=elevators+zebra"):
            _, _, body = self.req("GET", path, cookie=ck)
            for hidden in ("Secret review", "same.pdf", "Beta"):
                self.assertNotIn(hidden, body, path)
        self.assertEqual(self.req("GET", f"/connections?id={secret}", cookie=ck)[0], 404)
        self.assertIn("Secret review", self.req("GET", f"/doc?id={fid}", cookie=admin)[2])
        later = reg.get("Alpha", "Notice 1-2022 Fire inspection.pdf")["id"]
        self.assertIn(f"<a href='/doc?id={fid}' title='Notice 1-2021 Fire inspection.pdf'>1/2021</a>",
                      self.req("GET", f"/doc?id={later}", cookie=ck)[2])

    def test_search_help(self):
        """Suggestions, the last searches and the ways on from an empty result, each only for the person asking."""
        ck, admin = self.login("viewer1"), self.login("admin1")
        names = lambda q, c: [x["name"] for x in json.loads(self.req("GET", f"/suggest?q={q}", cookie=c)[2])]
        self.assertEqual(names("1/2022", ck), ["Notice 1-2022 Fire inspection.pdf"])
        self.assertEqual(names("secret", ck), [])
        self.assertEqual(names("secret", admin), ["Secret review.pdf"])
        self.assertEqual(names("n", admin), [])
        self.assertNotIn("Alpha", self.req("GET", "/suggest?q=notice")[2])          # signed out
        _, _, body = self.req("GET", "/search?q=parking+%3Cb%3Ezebra", cookie=admin)
        self.assertIn("Only parking", body)
        self.assertIn("No page has: b&gt;zebra.", body)
        self.assertNotIn("<b>zebra", body)
        self.assertIn("/search?q=parking%20%3Cb%3Ezebra", self.req("GET", "/", cookie=admin)[2])
        self.assertNotIn("zebra", self.req("GET", "/", cookie=ck)[2])
        _, _, body = self.req("GET", "/search?q=retired&collection=Alpha", cookie=admin)
        self.assertIn("Search all my collections", body)
        self.assertNotIn("Search all my collections", self.req("GET", "/search?q=retired&collection=Alpha", cookie=ck)[2])
        self.assertEqual(self.req("GET", "/documents?collection=Alpha&sort=new", cookie=ck)[0], 200)

    def test_reference_numbers(self):
        from ftc.relations import numbers
        for text, want in (("Notice No. 7310/2026 and Circular (24) of 2019", [("notice", 7310, 2026), ("circular", 24, 2019)]),
                           ("قانون رقم (12) لسنة 2019", [("law", 12, 2019)]), ("إشعار رقم ٧/٢٠٢١", [("notice", 7, 2021)]),
                           ("done 12/2021, on 01/12/2021, 15 of 2020 staff", [])):
            self.assertEqual([x[:3] for x in numbers(text)], want, text)


# The web tests above run once, on T09Web.
for _name in [n for n in dir(T09Web) if n.startswith("test_")]:
    setattr(T17Relations, _name, None)


# ------------------------------------------------------------------ 1.4.1 what people type, click and save

class T18People(T09Web):
    def setUp(self):
        super().setUp()
        self.a = self.shares / "S/Alpha"

    def test_odd_names_and_dates(self):
        """One damaged name stopped its whole collection, and a date in the future kept a file waiting for ever."""
        with open(os.path.join(os.fsencode(self.a), b"scan\xff\xfe.pdf"), "wb") as f:
            f.write((self.a / "<script>alpha.pdf").read_bytes())
        for name in ("quote's \"x\" & #1 100%.pdf", "two\nlines.pdf", "\u202egnp.exe.pdf", "n" * 235 + ".pdf", "tomorrow.pdf"):
            make_pdf(self.a / name, [["odd names are fine"]])
        backdate_tree(self.shares)
        os.utime(self.a / "tomorrow.pdf", (4e9, 4e9))
        self.write_cfg(settle_seconds=60)
        self.run_once()
        w = self.worker()
        self.assertEqual([r["rel_path"] for r in w.reg.files(collection="Alpha") if not r["status"].startswith("success")], [])
        self.assertEqual(len(w.reg.files(collection="Alpha")), 6)
        self.run_once()                                            # told once, not at every scan
        events = w.reg.con.execute("SELECT detail FROM events WHERE action='name_unreadable'").fetchall()
        self.assertEqual(len(events), 1)
        self.assertIn("scan??.pdf", self.req("GET", "/problems", cookie=self.login("viewer1"))[2])
        self.assertEqual(self.req("GET", "/folders/add?at=S/Alpha", cookie=self.login("admin1"))[0], 200)
        os.unlink(os.path.join(os.fsencode(self.a), b"scan\xff\xfe.pdf"))
        self.run_once()
        self.assertNotIn("Name cannot be read", self.req("GET", "/problems", cookie=self.login("viewer1"))[2])

    def test_sign_in_as_people_type_it(self):
        for name in ("Viewer1", "viewer1 ", " VIEWER1"):
            self.assertIsNotNone(self.login(name), name)
        self.assertIsNone(self.login("viewer1", "Correct Horse 1"))
        for _ in range(5):
            self.login("viewer1", "wrong password!")
        self.assertIsNone(self.login("Viewer1 "))                  # another spelling is no way around the limit
        self.assertIsNotNone(self.login("admin1"))                 # a colleague behind the same address can still sign in
        for i in range(30):
            self.login(f"guess{i}", "wrong password!")
        self.assertIsNone(self.login("admin1"))                    # guessing many names from one address still stops

    def test_search_as_people_type_it(self):
        pages = {"fire": ["Customer fire inspection for customers", "annual leave is 30 days"], "fee": ["maintenance limit 3,500 EUR", "customer cleaning"],
                 "law": ["elevators cleaning"], "ara": ["\u0627\u0644\u0645\u0627\u062f\u0629 \u0661 \u0642\u0641\u0644 \u0627\u0644\u0623\u0628\u0648\u0627\u0628"]}
        for name, lines in pages.items():
            if name == "ara":
                pandoc(self.a / "ara.docx", lines[0])
            else:
                make_pdf(self.a / f"{name}.pdf", [lines])
        make_pdf(self.a / "Notice 1-2022.pdf", [["x"]])
        make_pdf(self.a / "Notice 2-2021.pdf", [["x"]])
        backdate_tree(self.shares)
        self.run_once()
        w = self.worker()
        index = w.index(w.coll("Alpha"))
        for query, want in {
                "(customer OR elevators) AND cleaning": {"fee", "law"}, "customer NOT maintenance cleaning": set(),
                "customer NOT maintenance": {"fire"}, "customer -maintenance": {"fire"}, "customer AND OR cleaning": {"fire", "fee", "law"},
                "leave?": {"fire"}, "leave ?": {"fire"}, "\u201cfire inspection\u201d": {"fire"}, "\u201cinspection fire\u201d": set(),
                "3500": {"fee"}, "EUR 3500": {"fee"}, "3500 EUR": {"fee"}, "maint*": {"fee"}, "(20) OR (30)": {"fire"}, "NOT customer": set(),
                "\u0627\u0644\u0645\u0627\u062f\u0629 1": {"ara"}, "\u0627\u0644\u0645\u0627\u062f\u0629 \u0661": {"ara"}, "\0 customer (": {"fire", "fee"},
                "customer " * 500: {"fire", "fee"}}.items():
            self.assertEqual({Path(h["rel_path"]).stem for h in index.search(query)}, want, query[:40])
        ck = self.login("viewer1")

        def get(path, text):
            return self.req("GET", path + urllib.parse.quote(text), cookie=ck)[2]
        self.assertIn("<mark>leave</mark>", get("/search?q=", "leave?"))
        self.assertIn("<mark>3,500</mark>", get("/search?q=", "3500"))
        self.assertIn("<mark>\u0627\u0644\u0623\u0628\u0648\u0627\u0628</mark>", get("/search?q=", "\u0627\u0644\u0627\u0628\u0648\u0627\u0628"))
        self.assertIn("NOT needs a word before it", get("/search?q=", "NOT customer"))
        self.assertEqual([x["name"] for x in json.loads(get("/suggest?q=", "notice 1/"))], ["Notice 1-2022.pdf"])
        self.assertEqual([x["name"] for x in json.loads(get("/suggest?q=", "(\u0661/\u0662\u0660\u0662\u0662)"))], ["Notice 1-2022.pdf"])
        self.assertIn("Notice 1-2022.pdf", get("/documents?name=", "notice 1/2022"))

    def test_adding_folders_as_people_type_it(self):
        ck = self.login("admin1")
        (self.shares / "S/Gamma").mkdir()
        for typed in ("\\\\192.168.1.50\\s\\gamma", "smb://192.168.1.50/S/Gamma", "file://192.168.1.50/S/Gamma/", "S/GAMMA"):
            page = self.req("GET", "/folders/add?at=" + urllib.parse.quote(typed), cookie=ck)[2]
            self.assertIn("name='path' value='S/Gamma'", page, typed)
        self.assertIn("drive letter", self.req("GET", "/folders/add?at=Z:%5CGamma", cookie=ck)[2])
        for name, why in (("Budget, final", "comma"), ("CON", "Windows cannot open"), ("alpha", "already a collection")):
            st, _, page = self.req("POST", "/admin/collections", {"csrf": self.csrf(ck), "path": "S/Gamma", "name": name, "beside": "1"}, ck)
            self.assertEqual(st, 400, name)
            self.assertIn(why, page)

    def test_strange_requests(self):
        ck = self.login("admin1")
        self.assertEqual(self.req("GET", "/doc?id=" + "9" * 30, cookie=ck)[0], 404)
        self.assertEqual(self.req("GET", "/", cookie='theme[x]={"a":1}; ' + ck)[0], 200)      # set by another app on this address
        self.assertEqual(self.req("POST", "/admin/command", {"csrf": self.csrf(ck), "command": "reprocess", "ids": "\u00b2"}, ck)[0], 303)
        self.assertEqual(self.req("POST", "/logout", {"csrf": "\u00e9"}, ck)[0], 403)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("POST", "/login", headers={"Content-Length": "abc"})
        self.assertEqual(c.getresponse().status, 200)
        c.close()


for _name in [n for n in dir(T09Web) if n.startswith("test_")]:      # already run by T09Web itself
    setattr(T18People, _name, None)


# ------------------------------------------------------------------ 1.4.2 pages scanned upside down or sideways

class T19TurnedScans(Env):
    LINES = ["SCANNED NOTICE TEST 4471", "Every visitor must wear a badge in the workshop",
             "Records are kept for five years after the last visit",
             "The caretaker signs the weekly list of small repairs"]
    PLACES = {"upright": b"612 0 0 792 0 0", "clockwise": b"0 -612 612 0 0 702",
              "upside-down": b"-612 0 0 -792 612 792", "counterclockwise": b"0 612 -612 0 612 90"}

    def test_every_direction_is_read(self):
        for name, place in self.PLACES.items():
            make_scanned_pdf(self.src / (name + ".pdf"), self.LINES, self.tmp, place)
            subprocess.run(["pdftoppm", "-r", "150", "-png", "-singlefile", str(self.src / (name + ".pdf")),
                            str(self.src / ("photo-" + name))], check=True)
        make_scanned_pdf(self.src / "empty.pdf", [], self.tmp)
        backdate_tree(self.src)
        before = {p.name: sha256_file(p) for p in self.src.iterdir()}
        self.run_once()
        for f in [n + ".pdf" for n in self.PLACES] + ["photo-" + n + ".png" for n in self.PLACES]:
            with self.subTest(f):
                r = self.row(f)
                self.assertEqual(r["status"], "success", r["warnings"])
                text = (self.library / r["library_path"]).read_text("utf-8")
                for line in self.LINES:
                    self.assertIn(line, text)
        self.assertIn("empty after ocr", self.row("empty.pdf")["warnings"])
        self.assertEqual(before, {n: sha256_file(self.src / n) for n in before}, "an original changed")

    def test_a_poor_page_is_not_swapped_for_less(self):
        from ftc.extract import reads_better
        page = "word " * 50
        self.assertTrue(reads_better((page, 93), (page, 40)))
        self.assertFalse(reads_better((page, 45), (page, 40)))       # both unreadable, for example handwriting
        self.assertFalse(reads_better(("OK", 96), (page, 60)))       # one lucky word
        self.assertFalse(reads_better(("", None), (page, 40)))


# ------------------------------------------------------------------ 1.5.0 installed as a new app named DocWeb

class T20NewApp(Env):
    def test_app_page_in_truenas(self):
        c = yaml.safe_load((HERE / "deploy/compose.yaml").read_text("utf-8"))
        portal, = c["x-portals"]                          # the only keys TrueNAS accepts, anything else hides the button
        self.assertEqual(set(portal), {"name", "scheme", "host", "port", "path"})
        url = f"{portal['scheme']}://{portal['host']}:{portal['port']}{portal['path']}"
        self.assertIn(f"{portal['host']}:{portal['port']}:", c["services"]["web"]["ports"][0])
        self.assertIn(f"]({url})", c["x-notes"])
        logo = re.search(r"!\[DocWeb\]\(data:image/svg\+xml;base64,([\w+/=]+)\)", c["x-notes"]).group(1)
        self.assertEqual(xml.etree.ElementTree.fromstring(base64.b64decode(logo)).get("width"), "88")
        for s in c["services"].values():
            self.assertEqual(s["image"], "docweb:" + common.VERSION)

    def test_clean_start_over_copies_of_the_old_app(self):
        """The old app is removed and its register stays behind. The new one finds its copies and a hand-made one."""
        make_pdf(self.src / "A.pdf", [["Notice about maintenance limits for every customer"]])
        make_pdf(self.src / "Sub.pdf", [["Second notice about visitor registration rules"]])
        pandoc(self.src / "Sub.docx", "Same stem, other type")
        make_pdf(self.src / "Hand.pdf", [["Third notice with a copy typed by a person"]])
        hand = self.src / ("Hand" + SUFFIX)
        hand.write_text("--- Page 1 ---\nThird notice, typed by a person a long time ago and checked by a colleague\n", "utf-8")
        backdate_tree(self.src)
        if ORIG:
            T11UpgradeRollback.cli(self, ORIG, "run")     # copies as the genuine 1.0.0 left them
        else:
            self.run_once()
        tree = lambda root: {p.relative_to(root).as_posix() for p in root.rglob("*")
                             if "_Retired" not in p.parts and (p.name.endswith(SUFFIX) or p.suffix in (".pdf", ".docx"))}
        before = tree(self.shares), tree(self.library)
        self.assertEqual(len(before[1]), 4 if (self.lib("Sample", "Hand" + SUFFIX)).exists() else 3)
        keep = {p: sha256_file(p) for p in [*self.src.glob("*.pdf"), *self.src.glob("*.docx"), hand]}
        old_state = {p: sha256_file(p) for p in self.state.rglob("*") if p.is_file()}

        self.state = self.tmp / "new-state"
        (self.state / "config").mkdir(parents=True)
        self.write_cfg()
        self.run_once()
        self.assertEqual((tree(self.shares), tree(self.library)), before, "a copy was doubled, renamed or lost")
        self.assertEqual({p: sha256_file(p) for p in keep}, keep, "an original or the hand-made copy changed")
        self.assertEqual({p: sha256_file(p) for p in old_state}, old_state, "the old app's folder changed")
        self.assertEqual(self.row("Hand.pdf")["status"], "skipped_existing")
        self.assertIn(common.VERSION, (self.src / ("A" + SUFFIX)).read_text("utf-8"))
        self.assertEqual(self.worker().validate()[1], [])
        self.assertTrue(self.lib("_Retired").is_dir())


# ------------------------------------------------------------------ 1.7.0 setup for a new user, and the company name

class T21Setup(Env):
    def setup_py(self, *args, typed=None):
        return subprocess.run([sys.executable, str(HERE / "deploy/setup.py"), *args], input=typed, capture_output=True,
                              text=True, encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))

    def test_questions_give_working_settings(self):
        tank = self.tmp / "tank"
        typed = ["Ben & O'Neil: Öl #1 شركة", "8.8.8.8", "10.0.0.7", "Asia/Tokyo", str(tank), "", "",
                 "/elsewhere", str(tank), f"{tank}/Legal", f"{tank}/HR files/2026", ""]
        r = self.setup_py(typed="\n".join(typed) + "\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        conf = tank / "apps/docweb/config"
        text = (conf / "compose.yaml").read_text("utf-8") + (conf / "ftc.yaml").read_text("utf-8")
        for example in ("192.168.1.50", "/mnt/tank", "Your Company", "Europe/London"):
            self.assertNotIn(example, text)
        c = yaml.safe_load((conf / "compose.yaml").read_text("utf-8"))
        self.assertIn(typed[0], c["x-notes"])
        self.assertEqual(c["x-portals"][0]["host"], "10.0.0.7")
        self.assertEqual(c["services"]["web"]["ports"], ["10.0.0.7:8095:8095"])
        for service, tail in (("worker", ""), ("web", ":ro")):
            self.assertEqual([v for v in c["services"][service]["volumes"] if ":/shares" in v],
                             [f"{tank}/Legal:/shares/Legal{tail}", f"{tank}/HR files/2026:/shares/HR files/2026{tail}"])
        cfg = common.load_config(conf / "ftc.yaml")
        self.assertEqual((cfg["company"], cfg["timezone"], cfg["shares_host_root"], cfg["smb_host"]),
                         (typed[0], "Asia/Tokyo", str(tank), "10.0.0.7"))
        before = sha256_file(conf / "ftc.yaml")
        (conf / "compose.yaml").unlink()
        self.assertEqual(self.setup_py(typed="\n".join(typed) + "\n").returncode, 1)
        self.assertEqual((sha256_file(conf / "ftc.yaml"), (conf / "compose.yaml").exists()), (before, False))

    def test_options_and_refusals(self):
        tank = self.tmp / "tank"
        good = {"company": "", "address": "192.168.0.9", "timezone": "UTC", "shares": str(tank), "data": f"{tank}/a",
                "library": f"{tank}/Text", "folder": f"{tank}/Docs"}
        run = lambda **o: self.setup_py(*[x for k, v in {**good, **o}.items() for x in ("--" + k, v)])
        for bad in ({"company": "x\n<script>"}, {"company": "a" * 61}, {"company": "${HOME}"}, {"address": "0.0.0.0"},
                    {"timezone": 'UTC"'}, {"folder": f"{tank}/../etc"}, {"folder": "/etc"}, {"folder": f"{tank}/Text/x"}):
            r = run(**bad)
            self.assertEqual((r.returncode, (tank / "a").exists()), (2, False), (bad, r.stdout, r.stderr))
        for n, ok in enumerate(("127.0.0.1", "100.100.1.2")):      # one computer only, and a private network such as Tailscale
            self.assertEqual(run(address=ok, data=f"{tank}/ok{n}").returncode, 0, ok)
        self.assertEqual(run().returncode, 0)
        self.assertIn("Text copies and search.", yaml.safe_load((tank / "a/config/compose.yaml").read_text("utf-8"))["x-notes"])


class T21Company(T09Web):
    extra_cfg = {"company": "  Smith <b>& Sons\n"}

    def test_company_name_is_shown(self):
        shown = "<span>Smith &lt;b&gt;&amp; Sons</span>"
        self.assertIn(shown, self.req("GET", "/login")[2])
        self.assertIn(shown, self.req("GET", "/", cookie=self.login("viewer1"))[2])
        self.assertIn("of Smith <b>& Sons", self.lib("README-for-AI.md").read_text("utf-8"))
        self.write_cfg(company=None)
        self.run_once()
        self.assertIn("of this office", self.lib("README-for-AI.md").read_text("utf-8"))


for _name in [n for n in dir(T09Web) if n.startswith("test_")]:
    setattr(T21Company, _name, None)


# ------------------------------------------------------------------ 1.7.0 harder scans and pictures in documents

class T22HarderPages(Env):
    LINES = ["SCANNED NOTICE TEST 4471", "Every visitor must wear a badge in the workshop",
             "Records are kept for five years after the last visit",
             "The caretaker signs the weekly list of small repairs",
             "Every visitor writes a name in the book at the front desk", "Keys are returned to the office before six"]
    BODY = ("The committee reviewed the annual budget and agreed that the building needs new windows before winter",
            "Members asked the treasurer to compare three offers and to report at the next meeting in October",
            "The secretary sends the minutes to every member within ten days after the meeting has ended")

    def text(self, f, status="success"):
        r = self.row(f)
        self.assertEqual(r["status"], status, (r["warnings"], r["last_error"]))
        return (self.library / r["library_path"]).read_text("utf-8")

    def convert(self):
        backdate_tree(self.src)
        self.run_once()

    def assertLines(self, lines, text):
        for line in lines:
            self.assertIn(line, text)

    def test_scan_with_a_digital_stamp_is_read(self):
        stamp = b" BT /F1 9 Tf 72 40 Td (Received by the registry on 14 March 2026, entry number 99120) Tj ET"
        make_scanned_pdf(self.src / "Stamped.pdf", self.LINES, self.tmp, over=stamp)
        self.convert()
        text = self.text("Stamped.pdf")
        self.assertLines(self.LINES + ["entry number 99120"], text)
        self.assertEqual(json.loads(self.row("Stamped.pdf")["ocr_pages"]), [1])

    def test_digital_text_over_an_empty_picture_stays_exact(self):
        over = b" BT /F1 8 Tf 40 700 Td 12 TL " + b" ".join(b"(%s) Tj T*" % l.encode() for l in self.BODY) + b" ET"
        make_scanned_pdf(self.src / "Background.pdf", [], self.tmp, over=over)
        self.convert()
        self.assertLines(self.BODY, self.text("Background.pdf"))
        self.assertEqual(json.loads(self.row("Background.pdf")["ocr_pages"]), [])

    def test_crooked_page_is_straightened(self):
        make_scanned_pdf(self.src / "Crooked.pdf", self.LINES, self.tmp, b"609.67 53.34 -69.03 788.98 35.7 -25.2")   # 5 degrees
        self.convert()
        self.assertLines(self.LINES, self.text("Crooked.pdf"))

    def test_shadow_over_the_page(self):
        def shadow(pixels, w):                                # from full light on the left to a fifth of it on the right
            light = [1 - 0.8 * x / w for x in range(w)]
            return bytes(int(v * light[i % w]) for i, v in enumerate(pixels))
        make_scanned_pdf(self.src / "Photo.pdf", self.LINES, self.tmp, change=shadow)
        self.convert()
        self.assertLines(self.LINES, self.text("Photo.pdf"))

    def test_table_without_lines_keeps_its_rows(self):
        from ftc.extract import Word, table_text
        rows = [(str(1000 + i), name, str(i * 7 + 2), f"{i * 311 + 90}.50")
                for i, name in enumerate(("Paper", "Toner", "Chairs", "Lamps", "Cables", "Desks"))]
        words = [Word(x, 100 + 60 * r, x + 18 * len(cell), 130 + 60 * r, cell, 95.0, (str(c),))
                 for c, x in enumerate((100, 400, 800, 1100)) for r, cell in enumerate(row[c] for row in rows)]
        table = [line.split() for line in table_text(words).splitlines()]
        self.assertEqual(table, [list(r) for r in rows])
        columns = [Word(x + 90 * i, 100 + 40 * r, x + 90 * i + 80, 130 + 40 * r, "word", 95.0, (str(x), str(r)))
                   for x in (100, 900) for r in range(8) for i in range(7)]
        self.assertIsNone(table_text(columns), "two columns of sentences are not a table")
        on_its_side = [Word(w.y0, w.x0, w.y1, w.x1, w.text, w.conf, w.line) for w in words]
        self.assertIsNone(table_text(on_its_side))

    def test_text_layer_with_wrong_letters(self):
        """The page looks right and the letters behind it are shifted by three, as with a broken font map."""
        good, bad = self.src / "Good.pdf", self.src / "Bad.pdf"
        make_pdf(good, [self.BODY])
        wrong = b"".join(b"<%02X> <%04X>\n" % (c, (c - 97 + 3) % 26 + 97) for c in range(97, 123))
        cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n"
                b"1 begincodespacerange <00> <FF> endcodespacerange\n26 beginbfchar\n" + wrong
                + b"endbfchar endcmap end end")
        objs = re.findall(rb"\d+ 0 obj\n(.*?)\nendobj\n", good.read_bytes(), re.S)
        objs[0] = objs[0].replace(b"/Helvetica", b"/Helvetica /ToUnicode %d 0 R" % (len(objs) + 1))
        root = len(objs)
        write_pdf(bad, objs + [b"<< /Length %d >>\nstream\n%s\nendstream" % (len(cmap), cmap)], root)
        layer = subprocess.run(["pdftotext", str(bad), "-"], capture_output=True, text=True).stdout
        self.assertNotIn("committee", layer)
        self.convert()
        self.assertLines(("annual budget", "three offers", "within ten days"), self.text("Bad.pdf"))
        self.assertEqual(json.loads(self.row("Good.pdf")["ocr_pages"]), [])

    def test_ordinary_text_is_not_called_garbled(self):
        from ftc.extract import latin_garbled
        self.assertFalse(latin_garbled(" ".join(self.BODY) * 2))
        self.assertFalse(latin_garbled("Wir prüfen schriftlich, ob nächste Schritte zwischen Vertragspartnern nötig sind. " * 5))
        self.assertFalse(latin_garbled("REF ABC-4471 INV 100200300 PDF DOC XLS " * 4))
        self.assertFalse(latin_garbled("يدفع المستأجر الإيجار في أول يوم عمل من كل شهر " * 9))

    def office_files(self):
        make_png(self.tmp / "shot.png", ["EMBEDDED PICTURE 7781", "approved by the safety officer"], self.tmp)
        shot = self.tmp / "shot.png"
        pandoc(self.src / "Letter.docx", f"Before the picture\n\n![]({shot})\n\nAfter the picture")
        pandoc(self.src / "Letter.odt", f"Before the picture\n\n![]({shot}){{width=8cm}}\n\nAfter the picture")
        pandoc(self.src / "Talk.pptx", f"# First\n\nHello\n\n::: notes\nRemember to thank the hosts 3391\n:::\n\n# Second\n\n![]({shot})")
        make_xlsx(self.src / "Sheet.xlsx", [["Name", "Amount"], ["Rent", 100]])
        with zipfile.ZipFile(self.src / "Sheet.xlsx", "a") as z:
            z.write(shot, "xl/media/image1.png")
        with zipfile.ZipFile(self.src / "Letter.docx", "a") as z:
            z.writestr("word/media/broken.png", b"not a picture" * 500)

    def test_pictures_in_office_files(self):
        self.office_files()
        self.convert()
        for f in ("Letter.docx", "Letter.odt", "Talk.pptx", "Sheet.xlsx"):
            with self.subTest(f):
                text = self.text(f)
                self.assertIn("[image: EMBEDDED PICTURE 7781 approved by the safety officer]", text)
                if f.startswith("Letter"):
                    self.assertLess(text.index("Before the picture"), text.index("EMBEDDED"))
                    self.assertLess(text.index("EMBEDDED"), text.index("After the picture"))
        talk = self.text("Talk.pptx")
        self.assertIn("**Speaker notes:** Remember to thank the hosts 3391", talk)
        self.assertGreater(talk.index("EMBEDDED"), talk.index("Slide 2"))

    def test_pictures_by_day(self):
        self.write_cfg(ocr_window="03:00-03:01", ocr_daytime_max_pages=0)
        if common.in_window("03:00-03:01"):
            self.skipTest("clock inside test window")
        self.office_files()
        make_xlsx(self.src / "Plain.xlsx", [["a", "b"], ["c", "d"]])
        self.convert()
        self.assertEqual([self.row(f)["status"] for f in ("Letter.docx", "Plain.xlsx")], ["deferred", "success"])

    def test_several_pages_in_one_image(self):
        import struct
        def tiff(path, pages):                                # grey, not compressed
            out, at = b"II*\0" + struct.pack("<I", 8), 8
            for i, (w, h, pixels) in enumerate(pages):
                tags = [(256, w), (257, h), (258, 8), (259, 1), (262, 1), (273, at + 2 + 9 * 12 + 4), (277, 1), (278, h),
                        (279, len(pixels))]
                end = at + 2 + len(tags) * 12 + 4 + len(pixels)
                out += struct.pack("<H", len(tags)) + b"".join(struct.pack("<HHII", t, 4, 1, v) for t, v in tags)
                out += struct.pack("<I", end if i + 1 < len(pages) else 0) + pixels
                at = end
            Path(path).write_bytes(out)
        pages = []
        for line in ("FIRST SHEET 1122 of the folder", "SECOND SHEET 3344 of the folder"):
            make_pdf(self.tmp / "t.pdf", [[line]])
            subprocess.run(["pdftoppm", "-r", "144", "-gray", "-singlefile", str(self.tmp / "t.pdf"), str(self.tmp / "t")], check=True)
            data = (self.tmp / "t.pgm").read_bytes()
            m = re.match(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s", data)
            pages.append((int(m[1]), int(m[2]), data[m.end():]))
        tiff(self.src / "Fax.tif", pages)
        self.convert()
        text = self.text("Fax.tif")
        self.assertLess(text.index("FIRST SHEET 1122"), text.index("### Page 2 of 2"))
        self.assertGreater(text.index("SECOND SHEET 3344"), text.index("### Page 2 of 2"))

    def test_more_picture_types(self):
        make_pdf(self.tmp / "p.pdf", [["PICTURE FORMAT 5150 is read"]])
        for ext, option in (("jfif", "-jpeg"), ("jpeg", "-jpeg"), ("tif", "-tiff")):      # gif, webp and jp2 were tried by hand
            subprocess.run(["pdftoppm", "-r", "150", option, "-singlefile", str(self.tmp / "p.pdf"), str(self.tmp / "x")], check=True)
            shutil.move(next(self.tmp.glob("x.*")), self.src / f"{ext}.{ext}")
        self.convert()
        for ext in ("jfif", "jpeg", "tif"):
            with self.subTest(ext):
                self.assertIn("PICTURE FORMAT 5150", self.text(f"{ext}.{ext}"))


# ------------------------------------------------------------------ 1.8.0 updates and the way back, on a simulated NAS

FAKE_NAS = r"""#!@PYTHON@
# stands in for docker and midclt. NAS_STATE holds the images, the containers and what was called
import json, os, re, sqlite3, subprocess, sys
from pathlib import Path
at = Path(os.environ["NAS_STATE"]); s = json.loads(at.read_text()); a = sys.argv[1:]; tool = Path(sys.argv[0]).name
s["calls"].append([tool, *a]); code = 0
def up(text):
    global code
    v = re.search(r"image: docweb:(\S+)", text)[1]
    for n in ("docweb-worker", "docweb-web"):
        s["containers"][n] = {"State": {"Running": v not in s["crash"]}, "Config": {"Image": "docweb:" + v}, "Mounts": s["mounts"][n]}
    db = sqlite3.connect(os.environ["NAS_REGISTER"])
    if v in s["new_format"]:
        db.execute("ALTER TABLE files ADD COLUMN extra TEXT"); db.execute("DELETE FROM events")
    if v not in s["silent"]:
        from ftc.common import iso
        db.execute("INSERT OR REPLACE INTO state VALUES ('heartbeat', ?)", (json.dumps({"ts": iso(), "version": v}),))
    db.commit(); db.close()
    if v in s["refused"]:
        print("app.update refused", file=sys.stderr); code = 1
if tool == "midclt":
    up(json.loads(a[-1])["custom_compose_config_string"])
elif a[:2] == ["image", "inspect"]:
    v = a[-1].split(":")[1]
    if v in s["images"]: print(s["images"][v])
    else: code = 1
elif a[0] == "build":
    if s["no_internet"]: code = 1
    else: s["images"][a[2].split(":")[1]] = a[4].split("=")[1]
elif a[0] == "run":
    print(a[a.index("python3") - 1].split(":")[1])
elif a[0] == "inspect":
    if a[-1] in s["containers"]: print(json.dumps(s["containers"][a[-1]]))
    else: code = 1
elif a[0] == "compose" and a[3] == "config":
    print(json.dumps(s["compose_config"]))
elif a[0] == "compose":
    up(Path(a[2]).read_text("utf-8"))
elif a[0] == "stop":
    for n in a[1:]: s["containers"][n]["State"]["Running"] = False
elif a[:2] == ["exec", "docweb-worker"]:
    code = subprocess.run([sys.executable, *a[3:]]).returncode          # the real question to the real register
at.write_text(json.dumps(s)); sys.exit(code)
"""


class T23Update(Env):
    tools = ("docker", "midclt")

    def setUp(self):
        super().setUp()
        make_pdf(self.src / "A.pdf", [["A notice that was here before the update"]])
        hand = self.src / ("Hand" + SUFFIX)
        hand.write_text("typed by a person", "utf-8")
        backdate_tree(self.src)
        self.run_once()
        from ftc.register import control_db
        control_db(self.state).close()
        self.add_user("before")
        self.compose = self.state / "config/compose.yaml"
        self.compose.write_text((HERE / "deploy/compose.yaml").read_text("utf-8").replace("/mnt/tank/apps/docweb", str(self.state)), "utf-8")
        self.log = self.state / "config/updates.jsonl"
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for name in self.tools:
            (bin_ / name).write_text(FAKE_NAS.replace("@PYTHON@", sys.executable), "utf-8")
            (bin_ / name).chmod(0o755)
        self.nas_state = self.tmp / "nas.json"
        now = common.VERSION
        config = yaml.safe_load(self.compose.read_text("utf-8"))
        mounts, containers = {}, {}
        for service in config["services"].values():
            name = service["container_name"]
            mounts[name] = []
            volumes = []
            for spec in service["volumes"]:
                src, dst, *flags = spec.split(":")
                volumes.append(dict(type="bind", source=src, target=dst, read_only="ro" in flags))
                mounts[name].append(dict(Type="bind", Source=src, Destination=dst, RW="ro" not in flags))
            service["volumes"] = volumes
            containers[name] = {"State": {"Running": True}, "Config": {"Image": "docweb:" + now}, "Mounts": mounts[name]}
        self.nas(images={now: "by hand"}, containers=containers, mounts=mounts, compose_config=config, calls=[], crash=[],
                 silent=[], refused=[], new_format=[], no_internet=False)
        self.env = dict(os.environ, PATH=f"{bin_}:/usr/bin:/bin", PYTHONPATH=f"{HERE}:{os.environ.get('PYTHONPATH', '')}", FTC_CONFIG=str(self.cfg_path),
                        NAS_STATE=str(self.nas_state), NAS_REGISTER=str(self.state / "register/register.db"))
        self.documents = self.tree()

    def tree(self):
        return {p: sha256_file(p) for root in (self.shares, self.library) for p in root.rglob("*") if p.is_file()}

    def nas(self, **change):
        s = json.loads(self.nas_state.read_text()) if self.nas_state.exists() else {}
        if change:
            self.nas_state.write_text(json.dumps({**s, **change}))
        return {**s, **change}

    def add_user(self, name):
        import sqlite3
        con = sqlite3.connect(self.state / "control/control.db")
        con.execute("INSERT INTO users (username, pw_hash) VALUES (?, 'x')", (name,))
        con.commit()
        con.close()

    def query(self, db, sql):
        import sqlite3
        con = sqlite3.connect(self.state / db)
        try:
            return [r[0] for r in con.execute(sql)]
        finally:
            con.close()

    def package(self, version):
        root = self.tmp / f"docweb-{version}"
        shutil.copytree(HERE / "ftc", root / "ftc", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(HERE / "deploy", root / "deploy", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "Dockerfile").write_text("FROM scratch\n")
        code = root / "ftc/common.py"
        code.write_text(code.read_text("utf-8").replace(f'VERSION = "{common.VERSION}"', f'VERSION = "{version}"'), "utf-8")
        files = sorted(p for p in root.rglob("*") if p.is_file())
        (root / "MANIFEST.sha256").write_text("".join(f"{sha256_file(p)}  {p.relative_to(root).as_posix()}\n" for p in files), "utf-8")
        return root

    def tool(self, script, *args, typed=""):
        r = subprocess.run([sys.executable, str(script), *args, "--wait", "2"], env=self.env, input=typed, capture_output=True,
                           text=True, encoding="utf-8", timeout=120)
        return r.returncode, r.stdout + r.stderr

    def update(self, version, root=None):
        return self.tool((root or self.package(version)) / "deploy/update.py", "--data", str(self.state))

    def undo(self, *args, typed=""):
        return self.tool(self.state / "updates/update.py", "undo", *args, typed=typed)

    def installed(self):
        images = {s["image"] for s in yaml.safe_load(self.compose.read_text("utf-8"))["services"].values()}
        running = {c["Config"]["Image"] for c in self.nas()["containers"].values() if c["State"]["Running"]}
        self.assertEqual(images, running)
        return images.pop().split(":")[1]

    def results(self):
        return [(e["action"], e["to"], e["result"]) for e in map(json.loads, self.log.read_text("utf-8").splitlines())]

    def test_update_undo_and_again(self):
        first = common.VERSION
        text = self.compose.read_text("utf-8")
        code, out = self.update("9.0.0")
        self.assertEqual((code, self.installed()), (0, "9.0.0"), out)
        self.add_user("after")
        self.assertEqual(self.update("9.1.0")[0], 0)
        code, out = self.undo()
        self.assertEqual((code, self.installed()), (0, "9.0.0"), out)
        code, out = self.undo()
        self.assertEqual((code, self.installed()), (0, first), out)
        self.assertEqual(self.compose.read_text("utf-8"), text)                        # the settings are the same again
        self.assertEqual(self.query("control/control.db", "SELECT username FROM users ORDER BY rowid"), ["before", "after"])
        code, out = self.undo()
        self.assertEqual((code, "no update" in out), (1, True), out)
        self.assertEqual(self.update("9.1.0", self.tmp / "docweb-9.1.0")[0], 0)        # the same version again, without building
        self.assertEqual(sum(c[1] == "build" for c in self.nas()["calls"] if c[0] == "docker"), 2)
        self.assertEqual(self.undo("--to", first)[0], 0)
        self.assertEqual(self.installed(), first)
        self.assertEqual(self.tree(), self.documents)
        self.assertFalse([c for c in self.nas()["calls"] if "rm" in c or "rmi" in c or "prune" in c])

    def test_jump_back_over_two_versions(self):
        for v in ("9.0.0", "9.1.0"):
            self.update(v)
        code, out = self.undo("--to", common.VERSION)
        self.assertEqual((code, self.installed()), (0, common.VERSION), out)
        self.assertIn("no update", self.undo()[1])

    def test_a_version_that_does_not_start_is_taken_back(self):
        for n, fault in enumerate(("crash", "silent", "refused")):
            v = f"9.{n}.0"
            self.nas(**{fault: [v], "new_format": [v] if fault == "silent" else []})
            code, out = self.update(v)
            self.assertEqual((code, self.installed()), (1, common.VERSION), out)
            self.assertIn("again, as before", out)
            self.assertEqual(self.results()[-1], ("update", v, "taken back"))
        self.assertNotIn("extra", self.query("register/register.db", "SELECT name FROM pragma_table_info('files')"))
        self.assertIn("converted", self.query("register/register.db", "SELECT action FROM events"))
        self.assertEqual(self.tree(), self.documents)

    def test_changed_database_format_asks_first(self):
        self.nas(new_format=["9.0.0"])
        self.assertEqual(self.update("9.0.0")[0], 0)
        self.add_user("after")
        for typed in ("", "no\n"):
            code, out = self.undo(typed=typed)
            self.assertEqual((code, self.installed()), (1, "9.0.0"), out)
            self.assertIn("Nothing was changed", out)
        code, out = self.undo(typed="yes\n")
        self.assertEqual((code, self.installed()), (0, common.VERSION), out)
        self.assertEqual(self.query("control/control.db", "SELECT username FROM users ORDER BY rowid"), ["before"])
        self.assertNotIn("extra", self.query("register/register.db", "SELECT name FROM pragma_table_info('files')"))
        kept = json.loads(self.log.read_text("utf-8").splitlines()[-1])["backup"]
        self.assertEqual(self.query(f"updates/{kept}/control/control.db", "SELECT username FROM users ORDER BY rowid"), ["before", "after"])

    def test_test_versions_sort_before_the_release(self):
        sys.path.insert(0, str(HERE / "deploy"))
        self.addCleanup(sys.path.remove, str(HERE / "deploy"))
        from update import check_package, number
        order = ["1.9.1", "1.12.0", "1.13.0-rc1", "1.13.0-rc2", "1.13.0", "1.13.1"]
        self.assertEqual(sorted(reversed(order), key=number), order)
        self.assertEqual(check_package(self.package("9.0.0-rc1"))[0], "9.0.0-rc1")

    def test_list_of_files_made_on_windows(self):
        sys.path.insert(0, str(HERE / "deploy"))
        self.addCleanup(sys.path.remove, str(HERE / "deploy"))
        from update import check_package
        root = self.package("9.0.0")
        listing = root / "MANIFEST.sha256"
        listing.write_text(listing.read_text("utf-8").replace("  ", " *"), "utf-8")
        self.assertEqual(check_package(root)[0], "9.0.0")

    def test_refused_before_anything_changes(self):
        before = self.compose.read_text("utf-8")
        damaged = self.package("9.0.0")
        (damaged / "ftc/web.py").write_text("# half a file")
        added = self.package("9.0.1")
        (added / "ftc/extra.py").write_text("")
        for root, why in ((damaged, "ftc/web.py"), (added, "ftc/extra.py"), (self.package("1.0.0"), "older"), (self.package(common.VERSION), "already")):
            code, out = self.update("", root)
            self.assertEqual((code, why in out), (1, True), out)
        good = self.package("9.2.0")
        self.nas(no_internet=True)
        self.assertIn("Building failed", self.update("", good)[1])
        self.nas(no_internet=False, images={common.VERSION: "x", "9.2.0": "another"})
        self.assertIn("needs a new version number", self.update("", good)[1])
        if "midclt" in self.tools:
            box = self.nas()["containers"]["docweb-web"]
            box["Mounts"] = [{"Type": "bind", "Source": "/mnt/tank/Added by hand", "Destination": "/shares/Added by hand"}]
            self.nas(containers={"docweb-worker": box, "docweb-web": box}, images={common.VERSION: "x"})
            self.assertIn("Added by hand", self.update("", good)[1])
        self.assertEqual((self.compose.read_text("utf-8"), self.log.exists()), (before, False))
        self.assertFalse([c for c in self.nas()["calls"] if c[0] == "midclt" or (c[1] == "compose" and "config" not in c)])


class T23UpdateWithoutTrueNAS(T23Update):
    tools = ("docker",)


class T23UpdateHistory(T09Web):
    def test_system_page_shows_updates(self):
        ck = self.login("admin1")
        self.assertIn("No updates yet", self.req("GET", "/admin", cookie=ck)[2])
        entry = {"time": common.iso(), "action": "update", "from": "1.8.0", "to": "<9>", "result": "taken back", "backup": "x"}
        self.cfg_path.with_name("updates.jsonl").write_text(json.dumps(entry) + "\nbroken line\n", "utf-8")
        page = self.req("GET", "/admin", cookie=ck)[2]
        self.assertIn("Update from 1.8.0 to &lt;9&gt;", page)
        self.assertIn("Did not start, 1.8.0 was put back", page)


for _name in [n for n in dir(T09Web) if n.startswith("test_")]:
    setattr(T23UpdateHistory, _name, None)


# ------------------------------------------------------------------ 1.8.1 what the machine needs, and a clean removal

class T24MachineAndRemoval(Env):
    def check(self, *tools, docker_exit=0):
        bin_ = self.tmp / f"bin{len(list(self.tmp.glob('bin*')))}"
        bin_.mkdir()
        for t in tools:
            (bin_ / t).write_text(f"#!/bin/sh\nexit {docker_exit if t == 'docker' else 0}\n")
            (bin_ / t).chmod(0o755)
        r = subprocess.run([sys.executable, str(HERE / "deploy/setup.py"), "--check"], env={"PATH": str(bin_)}, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_check_names_what_is_missing(self):
        code, out = self.check("docker", "openssl")
        self.assertEqual((code, "has what DocWeb needs" in out), (0, True), out)
        code, out = self.check("openssl")
        self.assertEqual((code, "MISSING  Docker" in out, "openssl" in out), (1, True, False), out)
        code, out = self.check("docker", docker_exit=1)
        self.assertEqual((code, "choose a pool" in out, "MISSING  openssl" in out), (1, True, True), out)

    def test_image_has_every_program(self):
        """What the program looks for, the image installs and checks while it is built."""
        text = (HERE / "Dockerfile").read_text("utf-8")
        self.assertIn("check_tools()", text)
        for package in ("poppler-utils", "tesseract-ocr-eng", "tesseract-ocr-ara", "pandoc", "python3-yaml", "python3-openpyxl", "python3-xlrd"):
            self.assertIn(package, text)

    def test_delete_in_truenas_cannot_reach_data(self):
        """TrueNAS deletes an app with 'docker compose down -v'. That removes volumes of Docker, never folders of the NAS."""
        c = yaml.safe_load((HERE / "deploy/compose.yaml").read_text("utf-8"))
        self.assertNotIn("volumes", c)
        for s in c["services"].values():
            self.assertTrue(all(isinstance(v, str) and v.startswith("/") for v in s["volumes"]), s["volumes"])
        self.assertIn("Your documents, the text copies and the settings stay", c["x-notes"])

    def test_stopped_containers_leave_by_themselves(self):
        env = dict(os.environ, PYTHONPATH=f"{HERE}:{os.environ.get('PYTHONPATH', '')}", FTC_CONFIG=str(self.cfg_path), FTC_PORT="0")
        for args, sign in ((["ftc", "worker"], self.state / "register/register.db"), (["ftc.web"], self.state / "control/control.db")):
            p = subprocess.Popen([sys.executable, "-m", *args], cwd=HERE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(100):
                if sign.exists():
                    break
                time.sleep(0.1)
            time.sleep(2)
            p.terminate()
            self.assertEqual(p.wait(10), 0, args)

    def test_half_written_file_goes_when_stopped(self):
        target = self.src / ("X" + SUFFIX)
        code = ("import os, signal, sys; from pathlib import Path; from ftc import output; from ftc.common import stop_cleanly; stop_cleanly()\n"
                "output.os.fsync = lambda fd: os.kill(os.getpid(), signal.SIGTERM)\n"
                "output.atomic_write(Path(sys.argv[1]), b'half')")
        r = subprocess.run([sys.executable, "-c", code, str(target)], cwd=HERE, capture_output=True, text=True)
        self.assertEqual((r.returncode, list(self.src.iterdir())), (0, []), r.stderr)


# ------------------------------------------------------------------ 1.10.0 a place of its own for the second copies

class T27PlaceOfCopies(Env):
    collections = [{"name": "Alpha", "path": "S/Alpha"}, {"name": "Beta", "path": "S/Beta"}]
    req, login, csrf = T09Web.req, T09Web.login, T09Web.csrf

    def setUp(self):
        super().setUp()
        (self.shares / "S/Alpha/Sub").mkdir()
        for n in ("one", "two", "three"):
            make_pdf(self.shares / f"S/Alpha/Sub/{n}.pdf", [[f"words of {n} with enough text to skip OCR here"]])
        make_pdf(self.shares / "S/Beta/beta.pdf", [["beta words with enough text to skip OCR here"]])
        backdate_tree(self.shares)
        (self.shares / "Texts").mkdir()
        self.run_once()
        self.place = self.shares / "Texts"

    def choose(self, at, **more):
        self.write_cfg(collections=[dict(self.collections[0], library_at=at, **more), self.collections[1]])

    def copies(self, root):
        return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*" + SUFFIX))

    ALPHA = [f"Alpha/Sub/{n}{SUFFIX}" for n in ("one", "three", "two")]

    def test_copies_move_and_come_back(self):
        stranger = self.lib("Alpha", "Sub", "note of a person.txt")
        stranger.write_text("mine")
        keep = {p: sha256_file(p) for p in (self.shares / "S").rglob("*") if p.is_file()}
        before = {n: sha256_file(self.library / n) for n in self.ALPHA}
        done = self.converted_events()
        self.choose("Texts")
        self.run_once()
        self.assertEqual({n: sha256_file(self.place / n) for n in self.ALPHA}, before)
        self.assertEqual(self.copies(self.library), ["Beta/beta" + SUFFIX])
        self.assertTrue((self.place / "Alpha/_CATALOG.md").exists())
        self.assertFalse(self.lib("Alpha", "_CATALOG.md").exists())
        self.assertEqual(stranger.read_text(), "mine")
        self.assertEqual({p: sha256_file(p) for p in keep}, keep, "an original or a copy beside it changed")
        self.assertEqual(self.converted_events(), done, "documents were converted again")
        self.assertEqual(self.worker().validate()[1], [])
        # a new, a renamed and a deleted document
        a = self.shares / "S/Alpha"
        make_pdf(a / "four.pdf", [["the fourth one with enough text to skip OCR here"]])
        backdate_tree(a)
        (a / "Sub/one.pdf").rename(a / "Sub/uno.pdf")
        (a / "Sub/two.pdf").unlink()
        self.run_once()
        self.assertEqual([x for x in self.copies(self.place) if not x.startswith("_Retired")],
                         ["Alpha/Sub/three" + SUFFIX, "Alpha/Sub/uno" + SUFFIX, "Alpha/four" + SUFFIX])
        self.assertEqual(len([x for x in self.copies(self.place) if x.startswith("_Retired")]), 2)     # library and beside copy
        self.assertFalse(self.lib("_Retired").exists(), "a retired copy went to people who may not read it")
        self.assertIn("Texts", self.lib("README-for-AI.md").read_text("utf-8"))
        self.choose("")
        self.run_once()
        self.assertEqual([x for x in self.copies(self.place) if not x.startswith("_Retired")], [])
        self.assertTrue(self.lib("Alpha", "four" + SUFFIX).exists())
        from ftc import web
        web.APP = web.App()
        gone = next(r for r in self.worker().reg.files(collection="Alpha") if r["status"] == "orphan")
        self.assertTrue(web.Handler.copy_path(None, gone)[0].is_file(), "the copy of a deleted document can no longer be read")
        self.assertEqual(self.worker().validate()[1], [])

    def test_a_file_in_the_way_stops_everything(self):
        other = self.place / "Alpha/Sub" / ("two" + SUFFIX)
        other.parent.mkdir(parents=True)
        other.write_text("typed by a person")
        self.choose("Texts")
        make_pdf(self.shares / "S/Alpha/late.pdf", [["a late one with enough text to skip OCR here"]])
        backdate_tree(self.shares / "S")
        self.run_once()
        self.assertEqual(other.read_text(), "typed by a person")
        self.assertEqual(self.copies(self.place), ["Alpha/Sub/two" + SUFFIX])
        self.assertTrue(set(self.ALPHA) <= set(self.copies(self.library)))
        self.assertTrue(self.lib("Alpha", "late" + SUFFIX).exists(), "conversion stopped without need")
        self.assertIn("already there", self.worker().reg.get_state("library_problem:Alpha"))
        other.rename(self.place / "kept.txt")
        self.run_once()
        self.assertIsNone(self.worker().reg.get_state("library_problem:Alpha"))
        self.assertTrue(set(self.ALPHA) <= set(self.copies(self.place)))

    def test_a_move_that_is_cut_off_goes_on(self):
        from unittest import mock
        from ftc import worker as wm
        real, n = wm.safe_move, []

        def breaks(*a, **k):
            n.append(1)
            if len(n) == 2:
                raise OSError(28, "No space left on device")
            real(*a)
        self.choose("Texts")
        with mock.patch.object(wm, "safe_move", breaks):
            w = self.worker()
            w.run_once()
        self.assertIn("Alpha", w.held)
        self.assertNotIn("Beta", w.held)
        self.assertEqual(len(self.copies(self.place)) + len([x for x in self.copies(self.library) if "Alpha" in x]), 3)
        from ftc import web
        web.APP = web.App()
        for r in w.reg.files(collection="Alpha"):              # every copy can still be read
            self.assertTrue(web.Handler.copy_path(None, r)[0].is_file())
        self.choose("")                                        # changed their mind half way
        self.run_once()
        self.assertEqual([x for x in self.copies(self.library) if "Alpha" in x], self.ALPHA)
        self.assertEqual(self.copies(self.place), [])
        self.assertEqual(self.worker().validate()[1], [])

    def test_a_place_out_of_reach_is_never_written(self):
        from unittest import mock
        self.choose("Texts")
        self.run_once()
        make_pdf(self.shares / "S/Alpha/late.pdf", [["a late one with enough text to skip OCR here"]])
        (self.shares / "S/Alpha/Sub/one.pdf").unlink()
        backdate_tree(self.shares / "S")
        self.place.rename(self.shares / "away")                # the disk is gone
        self.run_once()
        self.assertFalse(self.place.exists())
        self.assertFalse(self.lib("Alpha", "late" + SUFFIX).exists())
        (self.shares / "away").rename(self.place)
        with mock.patch("ftc.worker.os.access", return_value=False):
            self.run_once()
        self.assertFalse((self.place / "Alpha" / ("late" + SUFFIX)).exists())
        self.assertIn(":ro", self.worker().reg.get_state("library_problem:Alpha"))
        self.run_once()
        self.assertTrue((self.place / "Alpha" / ("late" + SUFFIX)).exists())
        # gone for good: an empty folder, and the copies are made again
        shutil.rmtree(self.place)
        self.place.mkdir()
        self.choose("")
        self.run_once()
        self.assertEqual(len([x for x in self.copies(self.library) if x.startswith("Alpha")]), 3)

    def test_never_among_documents(self):
        for at in ("S/Alpha", "S/Beta/Inside", "S", "s/alpha/sub"):
            cols, messages = validate_collections([dict(self.collections[0], library_at=at), self.collections[1]])
            self.assertEqual((len(cols), len(common.config_errors(messages))), (1, 1), at)
        cols, messages = validate_collections([dict(self.collections[0], library_at="Texts"), self.collections[1]])
        self.assertEqual((len(cols), messages), (2, []))
        self.assertEqual(common.collection_for_yaml(cols[0])["library_at"], "Texts")
        self.assertNotIn("library_at", common.collection_for_yaml(cols[1]))

    def test_on_the_web_page(self):
        from ftc import web
        from ftc.register import control_db
        con = control_db(self.state)
        for u, role, cols in (("admin1", "admin", "*"), ("viewer1", "viewer", "Alpha")):
            con.execute("INSERT INTO users (username, pw_hash, role, collections) VALUES (?,?,?,?)", (u, web.hash_password("correct horse 1"), role, cols))
        con.commit()
        web.FAILED.clear()
        web.APP = web.App()
        httpd = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            self.assertNotEqual(self.req("GET", "/folders/place?collection=Alpha", cookie=self.login("viewer1"))[0], 200)
            ck = self.login("admin1")
            token = self.csrf(ck)
            get = lambda path: self.req("GET", path, cookie=ck)[2]
            post = lambda **f: self.req("POST", "/admin/collections", dict(csrf=token, **f), ck)
            self.assertIn("/folders/place?collection=Alpha", get("/folders"))
            page = get("/folders/place?collection=Alpha&at=Texts")
            self.assertIn("3 text copies will be moved", page)
            self.assertIn("Who can open this folder?", page)
            self.assertIn("among the documents", get("/folders/place?collection=Alpha&at=S%2FBeta"))
            self.assertIn("among the documents", post(place="Alpha", library_at="S/Beta")[2])
            self.assertIn("no access", post(place="Alpha", library_at="Nowhere")[2])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM commands").fetchone()[0], 0)
            st, h, _ = post(place="Alpha", library_at="\\\\192.168.1.50\\texts")       # as pasted from Windows
            self.assertEqual((st, h["Location"]), (303, "/folders?m=placed"))
            self.assertEqual(post(edit="Alpha", beside="1", library="1")[0], 303)           # other settings keep the place
            w = self.worker()
            w.handle_commands()
            self.assertIn("used after the converter", get("/folders"))
            w.run_once()
            self.assertNotIn("used after the converter", get("/folders"))
            row = w.reg.files(collection="Alpha")[0]
            self.assertIn("words of", get(f"/text?id={row['id']}"))
            self.assertIn("Texts", get(f"/doc?id={row['id']}"))
            # a new collection with a place from the start
            (self.shares / "S/Gamma").mkdir()
            make_pdf(self.shares / "S/Gamma/g.pdf", [["gamma words with enough text to skip OCR here"]])
            backdate_tree(self.shares / "S/Gamma")
            self.assertIn("among the documents", post(path="S/Gamma", name="Gamma", library="1", library_at="S/Gamma")[2])
            self.assertEqual(post(path="S/Gamma", name="Gamma", library="1", library_at="Texts")[0], 303)
            w.handle_commands()
            w.run_once()
            self.assertTrue((self.place / "Gamma" / ("g" + SUFFIX)).exists())
            self.assertFalse(self.lib("Gamma", "g" + SUFFIX).exists())
            self.assertEqual(post(place="Alpha", library_at="")[0], 303)
            w.handle_commands()
            w.run_once()
            self.assertEqual([x for x in self.copies(self.library) if "Alpha" in x], self.ALPHA)
        finally:
            httpd.shutdown()
            httpd.server_close()


# ------------------------------------------------------------------ 1.9.1 nothing personal in the package

class T26NothingPersonal(unittest.TestCase):
    """The package may be published. Names cannot be listed here, because the list itself would give them away."""
    TEXT = [("e-mail address", r"[\w.+-]+@(?!example\.|[\w.-]*\.test\b)[\w-]+\.[a-z]{2,}\b"),
            ("address in an office network", r"\b(?:192\.168|10\.\d+|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b"),
            ("folder of a person", r"(?i)\b[a-z]:[\\/]+users[\\/]+\w+|/home/\w+"),
            ("key or token", r"-----BEGIN [A-Z ]*PRIVATE KEY|\bgh[opsu]_\w{20}|\bgithub_pat_\w{20}")]
    EXAMPLES = {"192.168.1.50", "192.168.1.20", "192.168.1.0", "192.168.0.9", "10.0.0.7", "/home/you"}

    def look(self, name, data):
        if name.endswith(".png"):                        # pictures may carry a name, a place or a program
            found, i = [], 8
            while i < len(data):
                size, kind = int.from_bytes(data[i:i + 4], "big"), data[i + 4:i + 8]
                found += [f"hidden data {kind.decode()}"] * (kind in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"))
                i += size + 12
            return found
        if name.endswith((".woff2", ".ico")):
            return []
        if name.endswith(".gz"):                         # an old Office file: its letters have one or two bytes
            data = gzip.decompress(data).replace(b"\0", b"")
        if name.endswith(".pdf"):                        # what people read, and the properties
            shown = subprocess.run(["pdftotext", "-", "-"], input=data, capture_output=True, check=True).stdout
            data = b"\n".join([shown, *re.findall(rb"/(?:Title|Author|Creator|Producer|Subject|Keywords|URI) ?\((.*?)\)", data)])
        text = data.decode("ascii", "replace") if name.endswith(".gz") else data.decode("utf-8")
        return [f"{what}: {m[0]}" for what, rx in self.TEXT for m in re.finditer(rx, text) if m[0] not in self.EXAMPLES]

    def test_package(self):
        files = [p for p in HERE.rglob("*") if p.is_file() and not {".git", "__pycache__"} & set(p.parts)]
        self.assertGreater(len(files), 50)
        self.assertEqual([(str(p.relative_to(HERE)), x) for p in files for x in self.look(p.name, p.read_bytes())], [])

    def test_the_check_sees_something(self):
        at, dot = "@", "."
        for bad in (f"jo{at}firm.com", dot.join(("192", "168", "7", "9")), "C:" + "\\Users\\jo", "/ho" + "me/jo", "gh" + "p_" + "a" * 30):
            self.assertEqual(len(self.look("a.md", bad.encode())), 1, bad)
            pdf = Path(self.enterContext(tempfile.TemporaryDirectory())) / "a.pdf"
            make_pdf(pdf, [[bad.replace("\\", "/")]])
            self.assertEqual(len(self.look("a.pdf", pdf.read_bytes())), 1, bad)
            self.assertEqual(len(self.look("a.doc.gz", gzip.compress(bad.encode("utf-16-le")))), 1, bad)
        self.assertTrue(self.look("a.png", b"12345678" + b"\0\0\0\1tEXtx0000"))


# ------------------------------------------------------------------ 1.9.0 installed by pasting YAML

class T25InstallFromYaml(Env):
    def prepare(self, **env):
        """The folder of a new app is empty, the worker fills it."""
        from ftc.first_start import prepare
        self.state = self.tmp / "new/state"
        os.environ["FTC_CONFIG"] = str(self.state / "config/ftc.yaml")
        prepare({"FTC_ADDRESS": "127.0.0.1", "FTC_COMPANY": "Öl & Söhne", "FTC_SHARES": "/mnt/big", "TZ": "Asia/Tokyo", **env})

    def test_yaml_is_the_same_app_as_compose(self):
        load = lambda n: yaml.safe_load((HERE / "deploy" / n).read_text("utf-8"))
        a, b = load("compose.yaml"), load("install-limited.yaml")
        self.assertNotIn("volumes", b)
        for name in ("worker", "web"):
            x, y = a["services"][name], b["services"][name]
            self.assertEqual(y.pop("image"), "ghcr.io/OWNER/docweb:stable")   # 1.11.0: follows the newest release
            self.assertEqual({k: y["environment"].pop(k) for k in ("FTC_ADDRESS", "FTC_COMPANY", "FTC_SHARES")},
                             {"FTC_ADDRESS": "NAS-ADDRESS", "FTC_COMPANY": "Your Company", "FTC_SHARES": "/mnt/POOL"})
            x.pop("image"), x.pop("pull_policy")
            same = json.loads(json.dumps(x).replace("192.168.1.50", "NAS-ADDRESS").replace("/mnt/tank", "/mnt/POOL").replace("/Documents", ""))      # one folder there, the whole pool here
            self.assertEqual(y, same, name)
        self.assertEqual(b["x-portals"][0]["host"], "NAS-ADDRESS")

    def test_first_start_makes_everything_once(self):
        self.prepare()
        cfg = common.load_config()
        self.assertEqual((cfg["company"], cfg["smb_host"], cfg["shares_host_root"], cfg["timezone"]), ("Öl & Söhne", "127.0.0.1", "/mnt/big", "Asia/Tokyo"))
        self.assertEqual((self.state / "certs/docweb.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / "control").stat().st_mode & 0o777, 0o700)
        text = subprocess.run(["openssl", "x509", "-noout", "-ext", "subjectAltName", "-in", str(self.state / "certs/docweb.crt")], capture_output=True, text=True).stdout
        self.assertIn("127.0.0.1", text)
        before = {p: sha256_file(p) for p in self.state.rglob("*") if p.is_file()}
        self.prepare(FTC_COMPANY="Other")
        self.assertEqual({p: sha256_file(p) for p in self.state.rglob("*") if p.is_file()}, before)
        with self.assertRaises(SystemExit):
            self.prepare(FTC_ADDRESS="NAS-ADDRESS")

    def test_new_version_keeps_a_copy(self):
        from ftc.first_start import prepare
        make_pdf(self.src / "A.pdf", [["A notice from before the update"]])
        backdate_tree(self.src)
        self.run_once()
        reg = self.worker().reg
        for version, action in (("1.0.0", "update"), ("99.0.0", "undo")):
            reg.set_state("heartbeat", {"version": version})
            prepare({"FTC_ADDRESS": "127.0.0.1"})
            entry = json.loads((self.state / "config/updates.jsonl").read_text("utf-8").splitlines()[-1])
            self.assertEqual((entry["action"], entry["from"], entry["to"]), (action, version, common.VERSION))
            copy = self.state / "updates" / entry["backup"]
            self.assertTrue((copy / "ftc.yaml").exists() and list((copy / "register/search").glob("*.db")))
            from ftc.register import Register
            self.assertEqual(Register(copy, readonly=True).get("Sample", "A.pdf")["status"], "success")
        reg.set_state("heartbeat", {"version": common.VERSION})
        prepare({"FTC_ADDRESS": "127.0.0.1"})
        self.assertEqual(len(list((self.state / "updates").iterdir())), 2)

    def test_whole_first_start_with_real_programs(self):
        """Both programs start at the same time over empty folders. The code from the log opens the page, once."""
        import socket
        import ssl
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        state = self.tmp / "new/state"
        env = dict(os.environ, PYTHONPATH=f"{HERE}:{os.environ.get('PYTHONPATH', '')}", PYTHONUNBUFFERED="1", FTC_CONFIG=str(state / "config/ftc.yaml"),
                   FTC_ADDRESS="127.0.0.1", FTC_PORT=str(port), FTC_TLS_CERT=str(state / "certs/docweb.crt"), FTC_TLS_KEY=str(state / "certs/docweb.key"))
        log = self.tmp / "web.log"
        with open(log, "w") as out:
            web = subprocess.Popen([sys.executable, "-m", "ftc.web"], cwd=HERE, env=env, stdout=out, stderr=out)
            time.sleep(1)
            self.assertIsNone(web.poll(), "the page must wait for the worker")
            # /library is a folder of the container, so the test makes the settings first and points them at its own
            self.prepare()
            cfg = yaml.safe_load((state / "config/ftc.yaml").read_text("utf-8"))
            cfg.update(state_dir=str(state), library_root=str(self.library), shares_root=str(self.shares))
            (state / "config/ftc.yaml").write_text(yaml.safe_dump(cfg), "utf-8")
            worker = subprocess.Popen([sys.executable, "-m", "ftc", "worker"], cwd=HERE, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(200):
                if "DocWeb " in log.read_text():
                    break
                time.sleep(0.1)
            code = re.search(r"with this code: (\S+)", log.read_text())[1]
            self.assertIn("https://", log.read_text())
            ctx = ssl.create_default_context(cafile=str(state / "certs/docweb.crt"))      # the certificate fits the address

            def req(method, path, body=None, cookie=""):
                c = http.client.HTTPSConnection("127.0.0.1", port, timeout=15, context=ctx)
                c.request(method, path, urllib.parse.urlencode(body) if body else None, {"Cookie": cookie})
                r = c.getresponse()
                return r.status, dict(r.getheaders()), r.read().decode()
            self.assertEqual(req("GET", "/login")[1]["Location"], "/setup")
            self.assertIn("first administrator", req("GET", "/setup")[2])
            good = {"code": code, "username": "Anna", "password": "long enough 1", "again": "long enough 1"}
            for change, status in (({"code": "0000-0000-0000"}, 403), ({"code": ""}, 403), ({"again": "other"}, 400),
                                   ({"password": "short", "again": "short"}, 400), ({"username": " "}, 400)):
                self.assertEqual(req("POST", "/setup", {**good, **change})[0], status, change)
            st, head, _ = req("POST", "/setup", {**good, "code": code.upper().replace("-", " ")})
            self.assertEqual((st, head["Location"]), (303, "/"))
            self.assertEqual(req("GET", "/admin", cookie=head["Set-Cookie"].split(";")[0])[0], 200)
            self.assertEqual(req("GET", "/setup")[1]["Location"], "/login")
            self.assertEqual(req("POST", "/setup", {**good, "username": "Mallory"})[1]["Location"], "/login")
            import sqlite3
            con = sqlite3.connect(state / "control/control.db")
            self.assertEqual(con.execute("SELECT username, role FROM users").fetchall(), [("Anna", "admin")])
            con.close()
        finally:
            for p in (web, worker):
                p.terminate()
                p.wait(15)

    def test_code_cannot_be_guessed(self):
        from ftc import web
        from ftc.register import control_db
        control_db(self.state).close()
        web.APP, web.SETUP_CODE = web.App(), "aaaa-bbbb-cccc"
        web.FAILED.clear()
        answers = []

        class Fake(web.Handler):
            def __init__(self):
                pass

            def setup_form(self, msg="", status=200, user=""):
                answers.append(status)
        try:
            for _ in range(11):
                Fake().first_user({"code": "wrong"})
            Fake().first_user({"code": "aaaa-bbbb-cccc", "username": "x", "password": "long enough 1", "again": "long enough 1"})
        finally:
            web.SETUP_CODE = None
            web.FAILED.clear()
        self.assertEqual(answers, [403] * 10 + [429, 429])


# ------------------------------------------------------------------ 1.10.2 findings of two reviews

class T30KeepsWhatPeopleWrote(Env):
    NOTE = "MY OWN NOTE written by a person"

    def converted(self):
        make_pdf(self.src / "c.pdf", [["first version"]])
        backdate_tree(self.shares)
        self.run_once()
        self.copy = self.src / ("c" + SUFFIX)

    def kept(self):
        return [p for p in self.tmp.rglob("*.md") if self.NOTE in p.read_text("utf-8", "replace")]

    def change(self):
        make_pdf(self.src / "c.pdf", [["second version"]])
        old(self.src / "c.pdf", 300)
        self.run_once()
        self.assertIn("second version", self.lib("Sample/c" + SUFFIX).read_text("utf-8"))

    def test_edited_copy_is_kept_when_original_changes(self):
        self.converted()
        self.copy.write_text(self.copy.read_text("utf-8") + self.NOTE, "utf-8")
        self.change()
        self.assertEqual(len(self.kept()), 1)
        self.assertIn("_Retired", self.kept()[0].as_posix())

    def test_edited_copies_are_kept_when_original_moves(self):
        for both in (False, True):
            with self.subTest(both=both):
                self.converted()
                for p in [self.copy] + [self.lib("Sample/c" + SUFFIX)] * both:
                    p.write_text(p.read_text("utf-8") + self.NOTE, "utf-8")
                (self.src / "sub").mkdir(exist_ok=True)
                os.replace(self.src / "c.pdf", self.src / "sub/c.pdf")
                self.run_once()
                self.run_once()
                self.assertEqual(len(self.kept()), 3 if both else 1)
                for p in (self.src / "sub" / ("c" + SUFFIX), self.lib("Sample/sub/c" + SUFFIX)):
                    self.assertIn("first version", p.read_text("utf-8"))
                    self.assertNotIn(self.NOTE, p.read_text("utf-8"))

    def test_library_copy_without_header_is_kept(self):
        self.converted()
        self.lib("Sample/c" + SUFFIX).write_text(self.NOTE, "utf-8")
        self.change()
        self.assertEqual(len(self.kept()), 1)

    def test_forced_conversion_keeps_the_hand_made_copy(self):
        make_pdf(self.src / "h.pdf", [["from the document"]])
        (self.src / ("h" + SUFFIX)).write_text(self.NOTE, "utf-8")
        backdate_tree(self.shares)
        self.run_once()
        w = self.worker()
        w.reg.update_id(self.row("h.pdf")["id"], status="queued_force")
        w.run_once()
        self.assertIn("from the document", (self.src / ("h" + SUFFIX)).read_text("utf-8"))
        self.assertTrue(any("_Retired" in p.as_posix() for p in self.kept()))

    def test_migrate_keeps_a_foreign_file(self):
        self.converted()
        p = self.lib("Sample/TestFolder/c" + SUFFIX)
        p.parent.mkdir()
        p.write_text(self.NOTE, "utf-8")
        (self.shares / "Other").mkdir()
        self.collections = [{"name": "Sample", "paths": ["Sample/TestFolder", "Other"]}]
        self.write_cfg()
        self.worker().migrate_register(confirm=True)
        self.run_once()
        self.assertIn("first version", p.read_text("utf-8"))
        self.assertEqual(len(self.kept()), 1)

    def test_migrate_with_swapped_labels(self):
        for k in "AB":
            (self.shares / "P" / k).mkdir(parents=True)
            make_pdf(self.shares / "P" / k / "x.pdf", [[f"text of {k}"]])
        backdate_tree(self.shares)
        for labels in (("one", "two"), ("two", "one")):
            self.collections = [{"name": "Sample", "paths": [{"path": "P/A", "label": labels[0]}, {"path": "P/B", "label": labels[1]}]}]
            self.write_cfg()
            self.worker().migrate_register(confirm=True)
            self.run_once()
        self.assertIn("text of A", self.lib("Sample/two/x" + SUFFIX).read_text("utf-8"))
        self.assertIn("text of B", self.lib("Sample/one/x" + SUFFIX).read_text("utf-8"))
        self.assertEqual(self.worker().validate()[1], [])

    def test_moves_never_replace_a_file(self):
        from ftc.output import UnsafePath, retire_file, safe_move
        for n in "ab":
            (self.tmp / n).write_text(n)
        with self.assertRaises(UnsafePath):
            safe_move(self.tmp / "a", self.tmp / "b", self.tmp, self.tmp)
        self.assertEqual((self.tmp / "b").read_text(), "b")
        for i in range(3):                       # the same name several times in one second, and as long as a name can be
            p = self.tmp / ("n" * 252 + ".md")
            p.write_text(f"{self.NOTE} {i}")
            retire_file(self.library, p, self.tmp, "Sample", ".", "edited copy")
        self.assertEqual(len(self.kept()), 3)

    def test_no_free_name_stops_the_conversion(self):
        from ftc.output import UnsafePath
        make_pdf(self.src / "c.pdf", [["text"]])
        w = self.worker()
        with mock.patch.object(w, "owner_of", lambda *a: True), self.assertRaises(UnsafePath):
            w.choose_name(w.coll("Sample"), {"id": 1, "rel_path": "c.pdf", "share_rel": "Sample/TestFolder/c.pdf"}, self.src / "c.pdf")

    def test_catalog_stays_inside_the_library(self):
        from ftc.output import UnsafePath, write_catalog
        w = self.worker()
        (self.tmp / "outside").mkdir()
        self.library.mkdir(exist_ok=True)
        (self.library / "Sample").symlink_to(self.tmp / "outside")
        with self.assertRaises(UnsafePath):
            write_catalog(w.cfg, w.reg, w.coll("Sample"))
        self.assertEqual(list((self.tmp / "outside").iterdir()), [])

    def test_read_only_folder_without_copies_beside(self):
        self.collections = [{"name": "Sample", "path": "Sample/TestFolder", "beside": False}]
        self.write_cfg()
        make_pdf(self.src / "c.pdf", [["first version"]])
        backdate_tree(self.shares)
        before = [(p.as_posix(), p.stat().st_mtime_ns) for p in sorted(self.shares.rglob("*"))]
        os.chmod(self.src, 0o555)                # the same as ":ro" in the YAML. Without effect for root, then the list below decides
        try:
            self.run_once()
        finally:
            os.chmod(self.src, 0o755)
        self.assertEqual(self.row("c.pdf")["status"], "success")
        self.assertEqual([(p.as_posix(), p.stat().st_mtime_ns) for p in sorted(self.shares.rglob("*"))], before)


class T31Limits(Env):
    extra_cfg = {"workers": 1, "ocr_daytime_max_pages": 0}

    def test_night_ocr_stops_at_the_end_of_the_window(self):
        from ftc import worker as wm
        for i in range(3):
            make_scanned_pdf(self.src / f"s{i}.pdf", [f"scan number {i} words"], self.tmp)
        backdate_tree(self.shares)
        started, night, real = [], [True], wm.ex.extract

        def extract(*a, **k):
            started.append(a[0].name)
            try:
                return real(*a, **k)
            finally:
                night[0] = False                 # the night ends while the first scan is read
        with mock.patch.object(wm, "in_window", lambda *a, **k: night[0]), mock.patch.object(wm.ex, "extract", extract):
            self.run_once()
        self.assertEqual(len(started), 1)
        self.assertEqual(sorted(r["status"] for r in self.worker().reg.files("Sample")), ["deferred", "deferred", "success"])

    def test_many_deletions_are_held_in_a_large_collection(self):
        for i in range(200):
            (self.src / f"d{i}.pdf").write_bytes(b"%PDF made up " + str(i).encode())
        backdate_tree(self.shares)
        w = self.worker()
        w.scan(w.coll("Sample"))
        for i in range(26):                      # 13 percent, below the share that holds
            (self.src / f"d{i}.pdf").unlink()
        w.scan(w.coll("Sample"))
        self.assertFalse([r for r in w.reg.files("Sample") if r["status"] == "orphan"])

    def test_pandoc_cannot_read_other_files(self):
        from ftc import extract as ex
        secret = self.tmp / "secret.html"
        secret.write_text("<p>TOPSECRET</p>")
        page = f"<p>hello</p><iframe src='{secret}'></iframe><iframe src='file://{secret}'></iframe>"
        (self.src / "a.html").write_text(page)
        m = email.message.EmailMessage()
        m["From"], m["Subject"] = "a@example.test", "x"
        m.set_content(page, subtype="html")
        (self.src / "m.eml").write_bytes(bytes(m))
        backdate_tree(self.shares)
        calls, real = [], ex.run

        def run(cmd, *a, **k):
            calls.append([str(c) for c in cmd])
            return real(cmd, *a, **k)
        with mock.patch.object(ex, "run", run):
            self.run_once()
        pandoc = [c for c in calls if c[0] == "pandoc"]
        self.assertEqual(len(pandoc), 2)
        for c in pandoc:
            self.assertIn("--sandbox", c)
        for n in "am":
            text = self.lib(f"Sample/{n}{SUFFIX}").read_text("utf-8")
            self.assertIn("hello", text)
            self.assertNotIn("TOPSECRET", text)

    def test_half_made_certificate_is_made_again(self):
        from ftc.first_start import prepare
        state = self.tmp / "new/state"
        os.environ["FTC_CONFIG"] = str(state / "config/ftc.yaml")
        env = {"FTC_ADDRESS": "127.0.0.1", "FTC_COMPANY": "", "FTC_SHARES": "/mnt/big", "TZ": "UTC"}
        prepare(env)
        crt = next(state.rglob("*.crt"))
        key = next(state.rglob("*.key"))
        was = key.read_bytes()
        crt.unlink()
        prepare(env)
        self.assertTrue(crt.exists())
        self.assertNotEqual(key.read_bytes(), was)
        self.assertEqual(next(key.parent.glob(key.name + ".*.old")).read_bytes(), was)


class T32WebAndUsers(T09Web):
    for _n in [n for n in dir(T09Web) if n.startswith("test_")]:
        locals()[_n] = None                      # only the set-up of T09Web is wanted here
    del _n

    def cli(self, *args, pw="another pass 2"):
        from ftc.__main__ import main
        with mock.patch("getpass.getpass", lambda *_: pw):
            return main(list(args))

    def test_new_password_ends_sessions(self):
        ck = self.login("viewer1")
        self.assertEqual(self.req("GET", "/", cookie=ck)[0], 200)
        self.assertEqual(self.cli("adduser", "viewer1", "--role", "viewer", "--collections", "Alpha"), 0)
        self.assertEqual(self.req("GET", "/", cookie=ck)[0], 303)

    def test_reader_needs_collections(self):
        self.assertEqual(self.cli("adduser", "newbie"), 1)
        self.assertIsNone(self.login("newbie", "another pass 2"))
        self.assertEqual(self.cli("adduser", "newbie", "--collections", "Alpha"), 0)
        self.assertNotIn("beta.pdf", self.req("GET", "/documents?collection=Beta", cookie=self.login("newbie", "another pass 2"))[2])

    def test_disabled_user_is_out_at_once(self):
        ck = self.login("viewer1")
        self.assertEqual(self.cli("disable-user", "viewer1"), 0)
        self.assertEqual(self.req("GET", "/", cookie=ck)[0], 303)
        self.assertIsNone(self.login("viewer1"))
        self.assertEqual(self.cli("enable-user", "viewer1"), 0)
        self.assertIsNotNone(self.login("viewer1"))
        self.assertEqual(self.cli("disable-user", "nobody"), 1)

    def test_large_original_is_sent_in_pieces(self):
        import tracemalloc
        size = 64 << 20
        with open(self.shares / "S/Alpha/big.pdf", "wb") as f:
            f.truncate(size)
        r = self.worker().reg.upsert("Alpha", "big.pdf", share_rel="S/Alpha/big.pdf", ext=".pdf", size=size, mtime=1.0, status="failed")
        ck = self.login("admin1")
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        tracemalloc.start()
        try:
            con.request("GET", f"/original?id={r['id']}", headers={"Cookie": ck})
            resp, n = con.getresponse(), 0
            while b := resp.read(1 << 16):
                n += len(b)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            con.close()
        self.assertEqual(n, size)
        self.assertLess(peak, 16 << 20)


class T33SilentConnection(Env):
    def test_silent_connection_does_not_stop_the_page(self):
        import socket
        import ssl
        crt, key = self.tmp / "c.crt", self.tmp / "c.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt,
                        "-subj", "/CN=x", "-days", "2"], check=True, capture_output=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = dict(os.environ, FTC_PORT=str(port), FTC_TLS_CERT=str(crt), FTC_TLS_KEY=str(key), PYTHONPATH=str(HERE))
        self.worker()
        p = subprocess.Popen([sys.executable, "-m", "ftc.web"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def get():
            con = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=ssl._create_unverified_context())
            try:
                con.request("GET", "/login")
                return con.getresponse().status
            finally:
                con.close()
        try:
            for _ in range(100):
                try:
                    get()
                    break
                except OSError:
                    time.sleep(0.2)
            with socket.create_connection(("127.0.0.1", port)):
                time.sleep(0.3)
                self.assertIn(get(), (200, 303))
        finally:
            p.terminate()
            p.wait(10)


class T34Safety(Env):
    def queue_lift(self):
        src = self.src / "Lift.pdf"
        make_pdf(src, [["Office lift inspection and maintenance schedule"]])
        old(src)
        w = self.worker()
        w.scan(w.coll("Sample"))
        return w, src

    def test_unknown_versions(self):
        w, src = self.queue_lift()
        copies = [src.with_name("Lift" + SUFFIX), self.lib("Sample", "Lift" + SUFFIX)]
        notes = []
        for i, path in enumerate(copies):
            path.parent.mkdir(exist_ok=True)
            notes.append(f'---\nprocessor: "ftc {common.VERSION}"\n---\nLift inspection {i}')
            path.write_text(notes[-1])
        w.process_batch()
        kept = [p.read_text() for p in self.lib("_Retired").rglob("*.md")]
        self.assertCountEqual(kept, notes)

    def test_quoted_marker(self):
        from ftc.output import is_ftc_file
        p = self.src / ("Lift" + SUFFIX)
        p.write_text('---\nnote: processor: "ftc 1.0.0"\n---\nLift maintenance')
        self.assertFalse(is_ftc_file(p))

    def test_unsafe_reads(self):
        w, src = self.queue_lift()
        target = self.tmp / "Cleaning.pdf"
        src.rename(target)
        src.symlink_to(target)
        with mock.patch.object(w, "convert") as convert:
            w.process_batch()
            convert.assert_not_called()
        with self.assertRaises(OSError):
            sha256_file(src)
        pipe = self.src / "Lift log.pdf"
        os.mkfifo(pipe)
        fd = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
        try:
            with self.assertRaises(OSError):
                common.open_regular(pipe)
        finally:
            os.close(fd)

    def test_manual_link(self):
        w, src = self.queue_lift()
        note = self.tmp / "Cleaning.md"
        note.write_text("Cleaning log")
        src.with_name("Lift" + SUFFIX).symlink_to(note)
        w.process_batch()
        self.assertFalse(self.lib("Sample", "Lift" + SUFFIX).exists())
        self.assertIsNone(w.reg.get("Sample", src.name)["output_origin"])

    def test_uncertain_absence(self):
        w, src = self.queue_lift()
        src.rename(self.tmp / src.name)
        (self.src / "Office.txt").write_text("Lift log")
        with mock.patch.object(common.os, "listdir", side_effect=PermissionError("Lift folder")):
            w.scan(w.coll("Sample"))
        self.assertEqual(w.reg.get("Sample", src.name)["status"], "queued")
        self.assertTrue(w.reg.con.execute("SELECT 1 FROM events WHERE action='scan_incomplete'").fetchone())

    def test_dispatch_limit(self):
        w, src = self.queue_lift()
        w.cfg["max_file_mb"] = 1
        src.write_bytes(b"L" * 1048577)
        with mock.patch.object(w, "convert") as convert:
            w.process_batch()
            convert.assert_not_called()
        row = w.reg.get("Sample", src.name)
        self.assertEqual(row["status"], "too_large")
        self.assertIsNone(row["sha256"])

    def test_dispatch_time(self):
        w, src = self.queue_lift()
        old(src, 1200)
        with mock.patch.object(w, "convert") as convert:
            w.process_batch()
            convert.assert_not_called()
        self.assertEqual(w.reg.get("Sample", src.name)["status"], "retry")

    def test_rehash_failure(self):
        w, src = self.queue_lift()
        row = w.reg.get("Sample", src.name)
        src.write_bytes(b"Lift inspection")
        with mock.patch("ftc.worker.sha256_file", side_effect=OSError("Lift folder")), self.assertRaises(OSError):
            w.source_changed(row, src)
        after = w.reg.get("Sample", src.name)
        self.assertEqual((after["size"], after["mtime"]), (row["size"], row["mtime"]))

    def test_size_recovery(self):
        w, src = self.queue_lift()
        data = src.read_bytes()
        w.cfg["max_file_mb"] = 1
        src.write_bytes(b"L" * 1048577)
        w.scan(w.coll("Sample"))
        self.assertEqual(w.reg.get("Sample", src.name)["status"], "too_large")
        src.write_bytes(data)
        w.scan(w.coll("Sample"))
        self.assertEqual(w.reg.get("Sample", src.name)["status"], "queued")

    def test_catalog_move(self):
        w = self.worker()
        w.run_once()
        dst = self.shares / "Texts" / "Sample" / "_CATALOG.md"
        dst.parent.mkdir(parents=True)
        note = "# Catalog: Lift maintenance"
        dst.write_text(note)
        self.write_cfg(collections=[dict(self.collections[0], library_at="Texts")])
        self.run_once()
        self.assertIn(note, [p.read_text() for p in (self.shares / "Texts/_Retired").rglob("*.md")])
        self.assertTrue(dst.read_text().startswith("# Catalog: Sample\n"))

    def test_support_files(self):
        import datetime
        w = self.worker()
        today = datetime.date.today().isoformat()
        w.cfg["report_time"] = "00:00"
        paths = [self.lib("Sample", "_CATALOG.md"), self.lib("README-for-AI.md"),
                 self.lib("_Reports", f"{today} DocWeb report.md")]
        notes = ["# Catalog: Lift inspection", "Cleaning schedule", "Lift report"]
        for p, note in zip(paths, notes):
            p.parent.mkdir(exist_ok=True)
            p.write_text(note)
        w.run_once()
        w.daily_report()
        self.assertCountEqual([p.read_text() for p in self.lib("_Retired").rglob("*.md")], notes)


class T34Sheets(unittest.TestCase):
    def test_sheet_limits(self):
        from ftc import extract
        sheet = mock.Mock(title="Lift", max_column=101)
        book = mock.Mock(worksheets=[sheet])
        rows = iter([["Lift"] * 101, ["Cleaning"], ["Inspection"], ["Roof"]])
        sheet.iter_rows.return_value = rows
        with mock.patch("openpyxl.load_workbook", return_value=book), mock.patch.object(
                extract, "picture_texts", return_value=({}, [])):
            result = extract.extract_xlsx("Lift.xlsx", {}, 2)
        self.assertEqual(next(rows), ["Roof"])
        self.assertEqual(result["pages"][0]["body"].count("| Lift "), 100)
        self.assertTrue(result["warnings"])
        book.close.assert_called_once()

    def test_sheet_of_unknown_width(self):
        from ftc import extract
        sheet = mock.Mock(title="Cleaning", max_column=None)
        sheet.iter_rows.return_value = iter([["Floor", "Day"], ["Lobby", "Monday"]])
        with mock.patch("openpyxl.load_workbook", return_value=mock.Mock(worksheets=[sheet])), mock.patch.object(
                extract, "picture_texts", return_value=({}, [])):
            result = extract.extract_xlsx("Cleaning.xlsx", {})
        self.assertIn("Lobby", result["pages"][0]["body"])
        self.assertEqual(result["warnings"], [])

    def test_sheet_bytes(self):
        from ftc import extract
        sheet = mock.Mock(title="Lift", max_column=1)
        sheet.iter_rows.return_value = (["Lift" * 8000] for _ in range(800))
        with mock.patch("openpyxl.load_workbook", return_value=mock.Mock(worksheets=[sheet])), mock.patch.object(
                extract, "picture_texts", return_value=({}, [])):
            result = extract.extract_xlsx("Lift.xlsx", {})
        self.assertLessEqual(len(result["pages"][0]["body"].encode()), 20 * 1048576)
        self.assertTrue(result["warnings"])

    def test_long_sheet_is_whole(self):
        from ftc import extract
        sheet = mock.Mock(title="Visits", max_column=2)
        sheet.iter_rows.return_value = iter([["Visit", "Floor"]] + [[f"V{n}", n % 9] for n in range(30000)])
        with mock.patch("openpyxl.load_workbook", return_value=mock.Mock(worksheets=[sheet])), mock.patch.object(
                extract, "picture_texts", return_value=({}, [])):
            result = extract.extract_xlsx("Visits.xlsx", {})
        self.assertTrue("| V29999 |" in result["pages"][0]["body"])
        self.assertEqual(result["warnings"], [])

    def test_sheet_cleanup(self):
        from ftc import extract
        sheet = mock.Mock(max_column=1, ncols=1, nrows=1)
        sheet.iter_rows.side_effect = sheet.row_values.side_effect = ValueError("Lift")
        book = mock.Mock(worksheets=[sheet], nsheets=1)
        book.sheet_by_index.return_value = sheet
        book.sheets.return_value = [sheet]
        for reader, loader, close in [(extract.extract_xls, "xlrd.open_workbook", book.release_resources),
                                      (extract.extract_xlsx, "openpyxl.load_workbook", book.close)]:
            with self.subTest(loader=loader), mock.patch(loader, return_value=book):
                with self.assertRaises(ValueError):
                    reader("Lift", {})
                close.assert_called_once()


class T35WordTables(unittest.TestCase):
    def test_complex_table_is_plain_text(self):
        from ftc import extract
        page = ("<table><tr><th>Lift</th><th>Check</th></tr><tr><td>North<p>monthly</p></td><td>Done &amp; signed</td></tr>"
                "<tr><td colspan='2'>Roof plant<table><tr><td>Fan</td></tr></table></td></tr></table><p>After</p>")
        with tempfile.TemporaryDirectory() as d:
            src, doc = Path(d, "t.html"), Path(d, "Lift.docx")
            src.write_text(page)
            subprocess.run(["pandoc", "-f", "html", "-t", "docx", "-o", str(doc), str(src)], check=True, capture_output=True)
            with mock.patch.object(extract, "picture_texts", return_value=({}, [])):
                body = extract.extract_pandoc(doc, {"per_file_timeout": 60})["pages"][0]["body"]
        self.assertNotRegex(body, r"</?(table|tr|td|th|col|p)\b")
        self.assertIn("| North monthly | Done & signed |", body)
        self.assertIn("Roof plant", body)
        self.assertIn("Fan", body)
        self.assertIn("After", body)


class T34Search(T09Web):
    for _name in [n for n in dir(T09Web) if n.startswith("test_")]:
        locals()[_name] = None

    def test_web_links(self):
        cookie = self.login("viewer1")
        row = self.worker().reg.by_id(self.alpha)
        for route, path in [("text", self.library / row["library_path"]), ("original", self.shares / row["share_rel"])]:
            saved = path.with_name("Lift log" + path.suffix)
            path.rename(saved)
            path.symlink_to(saved)
            status, _, _ = self.req("GET", f"/{route}?id={self.alpha}", cookie=cookie)
            self.assertEqual(status, 404)

    def test_index_warning(self):
        from ftc.register import SearchIndex
        cookie = self.login("viewer1")
        url = "/search?q=lift"
        self.assertIn("Nothing found", self.req("GET", url, cookie=cookie)[2])
        import sqlite3
        broken = mock.Mock()
        broken.execute.side_effect = sqlite3.DatabaseError("Lift index")
        for connection in (None, broken):
            with mock.patch.object(SearchIndex, "__init__", lambda obj, *a, **kw: setattr(obj, "con", connection)):
                page = self.req("GET", url, cookie=cookie)[2]
                self.assertIn("Search index unavailable", page)
                self.assertNotIn("Nothing found", page)


class T34Update(Env):
    def test_mount_permissions(self):
        from deploy import update
        compose = self.state / "config/compose.yaml"
        compose.write_text((HERE / "deploy/compose.yaml").read_text("utf-8"))
        install = update.Install(self.state, 2)
        for changed in update.BOTH:
            def inspect(*args, **kwargs):
                services, live = {}, {}
                for name in update.BOTH:
                    writable = name == "docweb-worker"
                    bind = dict(type="bind", source="/mnt/tank/Documents", target="/shares/Documents", read_only=not writable)
                    services[name.split("-")[1]] = dict(container_name=name, volumes=[bind])
                    mount = dict(Type="bind", Source="/mnt/tank/Documents", Destination="/shares/Documents", RW=writable != (name == changed))
                    live[name] = dict(Config=dict(Image="docweb:" + common.VERSION), Mounts=[mount])
                data = dict(services=services) if args[1] == "compose" else live[args[-1]]
                return mock.Mock(returncode=0, stdout=json.dumps(data))

            with self.subTest(service=changed), mock.patch.object(update, "run", inspect), mock.patch.object(
                    update.shutil, "which", return_value="midclt"), self.assertRaisesRegex(update.Stop, changed + ".*read-only"):
                install.check_running(common.VERSION)


class T34Release(unittest.TestCase):
    def test_documented_count(self):
        count = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]).countTestCases()
        for doc in ("CLAUDE.md", "docs/TECHNICAL.md"):
            self.assertIn(f"{count} tests", (HERE / doc).read_text("utf-8"))


class T37Bilingual(unittest.TestCase):
    """Two-column letters with English on the left and Arabic on the right."""
    ENG = ["Lift service for the north tower", "is due on 12 March 2026", "Please keep the lobby clear",
           "between nine and eleven", "Thank you for your help", "The building office", "Ref: OB/LIFT/2026/0417"]
    ARA = ["صيانة المصاعد في البرج الشمالي", "موعدها 12 مارس 2026", "يرجى إبقاء الردهة خالية",
           "بين التاسعة والحادية عشرة", "شكرا لتعاونكم", "مكتب المبنى", "مرجع OB/LIFT/2026/0417"]

    def words(self, centered=()):
        out, y = [], 100.0
        for e, a in zip(self.ENG, self.ARA):
            x = 100.0
            for t in e.split():
                out.append((x, y, x + 6 * len(t), y + 12, t)); x += 6 * len(t) + 4
            x = 545.0
            for t in a.split():
                out.append((x - 7 * len(t), y, x, y + 12, t)); x -= 7 * len(t) + 4
            y += 18
        for t in centered:                     # one line across the middle of the page, as on a letterhead footer
            out.append((297.5 - 3 * len(t), y + 30, 297.5 + 3 * len(t), y + 42, t)); y += 18
        return out

    def page(self, words, garbled, read=None, ocr="كلام"):
        from ftc import extract as ex
        with (mock.patch.object(ex, "bbox_words", return_value=words),
              mock.patch.object(ex, "arabic_garbled", side_effect=lambda t: garbled and bool(ex.count_arabic(t)) and ocr not in t),
              mock.patch.object(ex, "charge"),
              mock.patch.object(ex, "read_lines", create=True, side_effect=read or (lambda p, n, boxes, *a, **k: ["سطر"] * len(boxes))) as rl,
              mock.patch.object(ex, "ocr_pdf_page", return_value=(ocr + " 99", 80))):
            body, _, flags, warns = ex.bilingual_page("x.pdf", 1, 595, 842, 30, "eng+ara", 300, True, {})
        return body, flags, rl

    def bilingual(self, words, read, garbled_text=None):
        from ftc import extract as ex
        real = ex.arabic_garbled
        with (mock.patch.object(ex, "bbox_words", return_value=words),
              mock.patch.object(ex, "charge"),
              mock.patch.object(ex, "arabic_garbled", side_effect=garbled_text or real),
              mock.patch.object(ex, "read_lines", create=True, side_effect=read),
              mock.patch.object(ex, "ocr_pdf_page", return_value=("كلام 99", 80))):
            return ex.bilingual_page("x.pdf", 1, 595, 842, 30, "eng+ara", 300, True, {})

    def test_bbox_digit_runs_keep_order(self):
        from ftc import extract as ex
        tokens = ["٤٤١٧", "۴۴۱۷", "دقع٤٤١٧", "دقع۴۴۱۷", "دقع4471"]
        xml = "<page>" + "".join(
            f'<word xMin="10" yMin="{y}" xMax="70" yMax="{y + 10}">{t}</word>'
            for y, t in enumerate(tokens, 10)) + "</page>"
        with mock.patch.object(ex, "run", return_value=xml.encode()):
            words = ex.bbox_words("x.pdf", 1, 30)
        self.assertEqual([w[4] for w in words], ["٤٤١٧", "۴۴۱۷", "٤٤١٧عقد", "۴۴۱۷عقد", "4471عقد"])

    def test_centered_ocr_failure_warns_once(self):
        for reading in ("", "مكتتتبالمبنىالشمالي"):
            with self.subTest(reading=reading):
                read = mock.Mock(return_value=[reading])
                _, _, _, warns = self.bilingual(self.words(["مكتبببالمبنىالشمالي"]), read)
                self.assertEqual(len(read.call_args.args[2]), 1)
                self.assertEqual(warns.count("arabic text quality low"), 1)

    def test_short_garbled_centered_line_is_read_by_ocr(self):
        seen = []

        def read(path, n, boxes, *a, **k):
            seen.extend(boxes)
            return ["تحية"] * len(boxes)
        body, _, flags, _ = self.bilingual(self.words(["مكتبببالمبنىالشمالي"]), read)    # long enough to cross the gutter
        self.assertEqual(len(seen), 1)
        self.assertIn("تحية", body.split("#### Across both columns")[1])

    def test_arabic_still_garbled_after_line_ocr_is_warned(self):
        from ftc import extract as ex
        body, _, flags, warns = self.bilingual(self.words(), lambda p, n, boxes, *a, **k: ["ككك"] * len(boxes),
                                               garbled_text=lambda t: bool(ex.count_arabic(t)) and "كلام" not in t)
        self.assertIn("arabic text quality low", warns)

    def test_centered_line_stays_whole(self):
        body, flags, _ = self.page(self.words(["help@example.test"]), garbled=False)
        eng, rest = body.split("#### Arabic")
        self.assertIn("#### Across both columns", rest)
        self.assertIn("help@example.test", rest.split("#### Across both columns")[1])
        self.assertNotIn("example.test", eng)

    def test_garbled_arabic_is_read_line_by_line_in_order(self):
        seen = []

        def read(path, n, boxes, *a, **k):
            seen.extend(boxes)
            return [f"سطر{i}" for i in range(len(boxes))]
        body, flags, _ = self.page(self.words(), garbled=True, read=read)
        ara = body.split("#### Arabic")[1]
        lines = [l for l in ara.splitlines() if l.strip()]
        self.assertEqual(len(lines), len(self.ARA))                       # no line lost
        self.assertEqual([b[1] for b in seen], sorted(b[1] for b in seen))  # page order
        self.assertTrue(lines[0].startswith("سطر0"))
        self.assertIn("OB/LIFT/2026/0417", lines[-1])                    # the reference comes from the text layer
        self.assertTrue(all(b[0] > 290 for b in seen))                    # only the Arabic column was read
        self.assertTrue(any("ocr used" in f for f in flags))

    def test_read_lines_reads_each_box(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "lines.pdf"
            make_pdf(pdf, [["Lift service north tower", "Cleaning rota for May", "Contract renewal notice"]])
            rows = ex.text_rows(ex.bbox_words(pdf, 1, 30))
            boxes = [(min(q[0] for q in r), min(q[1] for q in r), max(q[2] for q in r), max(q[3] for q in r)) for r in rows]
            texts = ex.read_lines(pdf, 1, boxes, 300, 60, "eng")
        self.assertEqual(len(texts), 3)
        for want, got in zip(["Lift", "Cleaning", "Contract"], texts):
            self.assertIn(want, got)

    def test_numbers_are_never_replaced_by_ocr(self):
        self.ARA = ["موعد الصيانة 12 مارس 2026 للمبنى", "مرجع٤٤١٧ للمصعد الثاني"] + self.ARA[2:]
        body, flags, rl = self.page(self.words(), garbled=True, ocr="كلمة",       # OCR reads the words, misses every number
                                    read=lambda p, n, boxes, *a, **k: ["كلمة"] * len(boxes))
        ara = body.split("#### Arabic")[1]
        self.assertEqual(ara.count("12"), 1)
        self.assertEqual(ara.count("2026"), 2)                       # line 1 and the reference line
        self.assertEqual(ara.count("٤٤١٧"), 1)                       # joined to its label, still from the text layer

    def test_kept_words_are_painted_out(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "mask.pdf"
            make_pdf(pdf, [["Cleaning 4471"]])
            (a, b) = ex.bbox_words(pdf, 1, 30)
            texts = ex.read_lines(pdf, 1, [a[:4]], 300, 60, "eng", masks=[[b[:4]]])
        self.assertIn("Cleaning", texts[0])
        self.assertNotRegex(texts[0], r"\d")

    def pdf_result(self, words):
        from ftc import extract as ex
        cfg = {"per_file_timeout": 30, "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 10}}
        text = " ".join(w[4] for w in words)
        with (mock.patch.object(ex, "pdf_info", return_value=(1, {1: (595, 842)})),
              mock.patch.object(ex, "pdftotext_page", return_value=text),
              mock.patch.object(ex, "pages_for_ocr", return_value={}),
              mock.patch.object(ex, "bbox_words", return_value=words),
              mock.patch.object(ex, "charge"),
              mock.patch.object(ex, "read_lines", create=True, side_effect=lambda p, n, boxes, *a, **k: ["سطر"] * len(boxes)),
              mock.patch.object(ex, "ocr_pdf_page", return_value=("صيانة المصاعد في البرج الشمالي " * 5, 80))):
            yield ex

    def test_guard_ocr_page_is_reported(self):
        """Guard: 1.10.4 also lists a page whose garbled Arabic column was read by OCR."""
        from ftc import extract as ex
        for ex in self.pdf_result(self.words()):
            with mock.patch.object(ex, "arabic_garbled", side_effect=lambda t: bool(ex.count_arabic(t)) and "سطر" not in t
                                   and "صيانة المصاعد في البرج الشمالي صيانة" not in t):
                res = ex.extract_pdf(Path("x.pdf"), {"per_file_timeout": 30, "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 10}})
        self.assertEqual(res["ocr_pages"], [1])
        self.assertIn("tesseract", res["engine"])

    def test_centered_ocr_only_is_reported(self):
        from ftc import extract as ex
        words = self.words(["تحية من مكتب المبنى"])
        for ex in self.pdf_result(words):
            with mock.patch.object(ex, "arabic_garbled", side_effect=lambda t: "مكتب المبنى" in t and "صيانة" not in t
                                   and "سطر" not in t):
                res = ex.extract_pdf(Path("x.pdf"), {"per_file_timeout": 30, "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 10}})
        self.assertEqual(res["ocr_pages"], [1])

    def test_guard_single_language_ocr_unchanged(self):
        """Guard: the shared Tesseract reader returns what Tesseract wrote, as in 1.10.4."""
        from ftc import extract as ex
        raw = "\u200eLIFT-7\u200f مكتب_المبنى شكرا» لكم\n"

        def fake(cmd, timeout):
            base = Path(cmd[2])
            base.with_suffix(".txt").write_text(raw, "utf-8")
            base.with_suffix(".tsv").write_text("level\tpage\tblock\tpar\tline\tword\tleft\ttop\twidth\theight\tconf\ttext\n", "utf-8")
            return b""
        with mock.patch.object(ex, "run", side_effect=fake):
            self.assertEqual(ex.ocr_image("x.png", "eng+ara", 30, 300).text, raw)

    def test_clean_ocr(self):
        from ftc.extract import clean_ocr
        self.assertEqual(clean_ocr("\u200eOB/LIFT\u200f مكتب_المبنى، شكرا» لكم"), "OB/LIFT مكتب المبنى، شكرا، لكم")
        self.assertEqual(clean_ocr("«مكتب»"), "«مكتب»")


class T39LineReading(unittest.TestCase):
    """Arabic lines read by OCR: the surer of two readings, wide masks, references in page order."""

    def test_reference_numbers_keep_page_order(self):
        from ftc import extract as ex
        self.assertEqual(ex.numbers_in_order("عقد 4471 / 2026 للمصاعد"), "عقد 2026 / 4471 للمصاعد")
        self.assertEqual(ex.numbers_in_order("الطابق : 12 الشمالي"), "الطابق : 12 الشمالي")
        self.assertEqual(ex.numbers_in_order("بند / 12 / 5"), "بند / 5 / 12")
        self.assertEqual(ex.numbers_in_order("الغرفة 12 5"), "الغرفة 12 5")
        self.assertEqual(ex.numbers_in_order("الغرفة 12 4471 / 2026"), "الغرفة 12 2026 / 4471")

    def test_surer_reading_is_kept(self):
        from ftc import extract as ex
        readings = {300: [("صيانه", 61.0), ("نص اول", 90.0), ("سطر", 70.0), ("", 0.0)],
                    400: [("صيانة", 88.0), ("نص ثان", 40.0), ("", 95.0), ("مصعد", 0.0)]}
        with mock.patch.object(ex, "line_readings", create=True,
                               side_effect=lambda path, n, boxes, dpi, *a: readings[dpi]):
            got = ex.read_lines(Path("x.pdf"), 1, [(0, 0, 9, 9)] * 4, 300, 30)
        self.assertEqual(got, ["صيانة", "نص اول", "سطر", "مصعد"])

    def test_masks_cover_a_wide_margin(self):
        from ftc import extract as ex
        seen = {}

        def fake_run(cmd, timeout, input_bytes=None):
            if cmd[0] == "pdftoppm":
                dpi = int(cmd[cmd.index("-r") + 1])
                w, h = int(200 * dpi / 72), int(60 * dpi / 72)
                Path(cmd[-1] + ".pgm").write_bytes(b"P5\n%d %d\n255\n" % (w, h) + b"\x00" * (w * h))
            else:
                first = Path(cmd[1]).read_text().split()[0]
                data = Path(first).read_bytes()
                w, h, start = ex.pgm_parts(data)
                seen.setdefault(cmd[cmd.index("--dpi") + 1], (w, h, data[start:]))
                Path(cmd[2] + ".txt").write_text("سطر\f", "utf-8")
                Path(cmd[2] + ".tsv").write_text("level\tpage_num\n", "utf-8")
            return b""

        with mock.patch.object(ex, "run", side_effect=fake_run):
            ex.read_lines(Path("x.pdf"), 1, [(20, 20, 180, 40)], 300, 30, masks=[[(100, 25, 120, 35)]])
        w, h, px = seen["300"]
        scale, pad = 300 / 72, 20
        a, c = int((20 - ex.LINE_PAD) * scale), int(17 * scale)
        y = int(30 * scale) - c + pad
        right = int(120 * scale) - a + pad
        self.assertEqual(px[y * w + right + 7], 255)     # 7 pixels beyond the word: still painted white
        self.assertEqual(px[y * w + right + 14], 0)      # 14 pixels beyond: the page again


class T38Columns(unittest.TestCase):
    """English pages set in columns of running text are read column after column, tables stay as they are."""
    def table_words(self, rows=6, lines=2, spacing=40):
        """Three columns of long cells in rows of two lines, no lines drawn: a table without borders."""
        out = []
        for col, x0 in (("item", 50), ("place", 230), ("note", 410)):
            for row in range(rows):
                for line in range(lines):
                    x, y = x0, 100 + spacing * row + 12 * line
                    for t in f"{col} row {row} cell text here".split():
                        out.append((x, y, x + 5 * len(t), y + 10, t))
                        x += 5 * len(t) + 4
        return out

    def words(self):
        out = []
        for col, x0 in (("left", 50), ("right", 320)):
            for i in range(20):
                x = x0
                for t in f"{col} column line {i} keeps going on".split():
                    out.append((x, 100 + 12 * i, x + 6 * len(t), 110 + 12 * i, t))
                    x += 6 * len(t) + 4
        out.append((290, 800, 302, 810, "46"))
        return out

    def extract(self, rules, words=None):
        from ftc import extract as ex
        words = words or self.words()
        rows = {}
        for w in words:
            rows.setdefault(w[1], []).append(w[4])
        layout = "\n".join("   ".join(v) for _, v in sorted(rows.items()))
        cfg = {"per_file_timeout": 30, "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 10}}
        with (mock.patch.object(ex, "pdf_info", return_value=(1, {1: (612, 842)})),
              mock.patch.object(ex, "pdftotext_page", return_value=layout),
              mock.patch.object(ex, "pages_for_ocr", return_value={}),
              mock.patch.object(ex, "bbox_words", return_value=words),
              mock.patch.object(ex, "long_rules", create=True, return_value=rules)):
            return ex.extract_pdf(Path("x.pdf"), cfg)["pages"][0]

    def test_dense_borderless_table_keeps_rows(self):
        page = self.extract(0, self.table_words(rows=10, lines=1, spacing=12))
        self.assertIn("layout (table or columns)", page["flags"])
        self.assertLess(page["body"].index("note"), page["body"].index("item", page["body"].index("item") + 1))

    def test_columns_are_read_one_after_the_other(self):
        page = self.extract(0)
        body = page["body"]
        self.assertIn("columns read in order", page["flags"])
        self.assertNotIn("```", body)
        self.assertLess(body.index("left column line 19"), body.index("right column line 0"))
        self.assertLess(body.index("left column line 3 keeps"), body.index("left column line 4 keeps"))
        self.assertGreater(body.index("46"), body.index("right column line 19"))

    def test_guard_ruled_table_stays_a_layout_block(self):
        """Guard: a page with lines between its rows is kept as the layout block, as in 1.10.4."""
        page = self.extract(3)
        self.assertIn("layout (table or columns)", page["flags"])
        self.assertIn("```", page["body"])

    def test_guard_table_without_lines_stays_a_layout_block(self):
        """Guard: rows that start at the same height in every column are a table, kept as in 1.10.4."""
        page = self.extract(0, self.table_words())
        self.assertIn("layout (table or columns)", page["flags"])

    def test_long_rules_counts_drawn_lines(self):
        from ftc import extract as ex
        w, h = 100, 40
        px = bytearray(b"\xff" * (w * h))
        for y in (5, 6, 20):                       # one line two pixels thick and one thin line
            px[y * w + 10:y * w + 90] = b"\x00" * 80
        px[30 * w + 10:30 * w + 30] = b"\x00" * 20  # too short to count
        with mock.patch.object(ex, "run", return_value=b"P5\n%d %d\n255\n" % (w, h) + bytes(px)):
            self.assertEqual(ex.long_rules(Path("x.pdf"), 1, 10, 90, 30), 2)


class T35Copies(Env):
    def test_late_edit(self):
        from ftc import output
        path = self.src / ("Lift" + SUFFIX)
        path.write_bytes(b"Inspection")
        known = sha256_file(path)
        rename = os.rename

        def edit(src, dst):
            if src == path:
                path.write_bytes(b"Inspection on Monday")
            return rename(src, dst)

        with mock.patch.object(os, "rename", edit):
            atomic_write(path, b"Lift report", self.src, known,
                         lambda old: output.retire_file(self.library, old, self.src, "Lift", "", "edited copy"))
        self.assertEqual(path.read_bytes(), b"Lift report")
        self.assertEqual(next(self.library.rglob("(edited copy)*")).read_bytes(), b"Inspection on Monday")

    def test_late_destination(self):
        dst = self.library / ("Lift" + SUFFIX)
        link = os.link

        def save(src, path, **kwargs):
            if path == dst:
                dst.write_bytes(b"Cleaning")
            return link(src, path, **kwargs)

        with mock.patch.object(os, "link", save), self.assertRaises(FileExistsError):
            atomic_write(dst, b"Inspection", self.library)
        self.assertEqual(dst.read_bytes(), b"Cleaning")

    def test_changed_source(self):
        from ftc import output
        src = self.src / ("Lift" + SUFFIX)
        dst = self.library / src.name
        src.write_bytes(b"Inspection")
        link = os.link

        def copy(path, target, **kwargs):
            if path == src:
                raise OSError(18, "Different floors")
            result = link(path, target, **kwargs)
            if target == dst:
                src.write_bytes(b"Inspection on Monday")
            return result

        with mock.patch.object(os, "link", copy), self.assertRaises(OSError):
            output.safe_move(src, dst, self.src, self.library)
        self.assertEqual(src.read_bytes(), b"Inspection on Monday")
        self.assertEqual(dst.read_bytes(), b"Inspection")


    def test_library_preflight(self):
        from ftc import worker
        make_pdf(self.src / "Lift.pdf", [["Office lift inspection and maintenance schedule"]])
        backdate_tree(self.src)
        self.run_once()
        w = self.worker()
        src = self.library / "Sample" / ("Lift" + SUFFIX)
        dst = self.shares / "Lobby" / "Sample" / src.name
        dst.parent.mkdir(parents=True)
        data = src.read_bytes()
        dst.write_bytes(data)
        move = worker.safe_move

        def late_save(old, new, *args, **kwargs):
            if new == dst:
                dst.write_bytes(b"Lobby lift inspection")
            return move(old, new, *args, **kwargs)

        with mock.patch.object(worker, "safe_move", late_save):
            self.assertIsNone(w.move_library(w.coll("Sample"), [""], "Lobby"))
        self.assertEqual(dst.read_bytes(), data)
        kept = self.shares / "Lobby/_Retired"
        self.assertIn(b"Lobby lift inspection", [p.read_bytes() for p in kept.rglob("*.md")])


class T35Updates(Env):
    def install(self):
        from deploy import update
        (self.state / "config/compose.yaml").write_text("office")
        (self.state / "updates").mkdir()
        return update.Install(self.state, 2)

    def test_stop_required(self):
        from deploy import update
        install = self.install()
        running = mock.Mock(stdout=json.dumps({"State": {"Running": True}}))
        with mock.patch.object(update, "run", return_value=running), mock.patch.object(install, "backup") as backup, \
                mock.patch.object(install, "restore") as restore, mock.patch.object(install, "start"), \
                mock.patch.object(install, "healthy"):
            with self.assertRaisesRegex(update.Stop, "stopped"):
                install.change("undo", "2", "1", self.tmp)
            backup.assert_not_called()
            restore.assert_not_called()

    def test_verified_restore(self):
        from deploy import update
        import sqlite3
        install = self.install()
        worker = self.worker()
        worker.ctl.execute("INSERT INTO sessions(token) VALUES ('lift')")
        worker.ctl.execute("INSERT INTO commands(command) VALUES ('pause')")
        worker.ctl.commit()
        worker.ctl.close()
        worker.reg.con.close()
        backup = install.backup("1")
        install.restore(backup, "1")
        con = sqlite3.connect(self.state / "control/control.db")
        try:
            for table in ("sessions", "commands"):
                self.assertEqual(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
        finally:
            con.close()
        (backup / "ftc.yaml").write_text("lobby")
        with self.assertRaises(update.Stop):
            install.restore(backup, "1")
        (backup / "inventory.json").unlink()
        with self.assertRaises(update.Stop):
            install.restore(backup, "1")

    def test_resume_upgrade(self):
        from ftc import first_start
        worker = self.worker()
        worker.reg.set_state("heartbeat", {"version": "1.0.0"})
        first_start.keep_copy(self.state)
        with mock.patch.object(first_start.shutil, "copy2", side_effect=AssertionError):
            first_start.keep_copy(self.state)
        worker.heartbeat()
        first_start.healthy()
        steps = [json.loads(line) for line in self.cfg_path.with_name("updates.jsonl").read_text().splitlines()]
        self.assertEqual([e["result"] for e in steps], ["pending", "complete", "healthy"])
        self.assertEqual(len({e["backup"] for e in steps}), 1)
        worker.reg.con.close()
        worker.ctl.close()
        first_start.restore_offline(steps[0]["backup"], "1.0.0")
        self.assertEqual(self.worker().reg.get_state("heartbeat")["version"], "1.0.0")


class T35Startup(Env):
    def test_certificate_warning(self):
        from ftc.first_start import prepare
        prepare({"FTC_ADDRESS": "127.0.0.1"})
        pair = {p: p.read_bytes() for p in (self.state / "certs").iterdir()}
        prepare({"FTC_ADDRESS": "127.0.0.2"})
        warning = self.cfg_path.with_name("certificate-warning.txt")
        self.assertIn("127.0.0.2", warning.read_text())
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=1, stdout="IP Address:127.0.0.2")):
            prepare({"FTC_ADDRESS": "127.0.0.2"})
        self.assertIn("30 days", warning.read_text())
        self.assertEqual(pair, {p: p.read_bytes() for p in pair})

    def test_unfinished_files(self):
        worker = self.worker()
        paths = [root / ".ftc-tmp-lift" for root in (self.src, self.library)]
        for path in paths:
            path.write_bytes(b"Lift")
            os.utime(path, (1, 1))
        recent = self.src / ".ftc-tmp-cleaning"
        recent.write_bytes(b"Lobby")
        worker.unfinished()
        self.assertEqual(set(worker.reg.get_state("unfinished")), set(map(str, paths)))
        from ftc import web
        handler = mock.Mock()
        handler.allowed.return_value = []
        handler.command_button.return_value = "Move unfinished files"
        with mock.patch.object(web, "APP", web.App()):
            web.Handler.problems(handler, {"role": "admin"}, {})
            self.assertIn("Move unfinished files", handler.page.call_args.args[2])
            web.Handler.problems(handler, {"role": "viewer"}, {})
            self.assertNotIn(".ftc-tmp-", handler.page.call_args.args[2])
        self.assertTrue(all(path.exists() for path in paths))
        worker.ctl.execute("INSERT INTO commands(command) VALUES ('unfinished')")
        worker.ctl.commit()
        worker.handle_commands()
        self.assertEqual([p.read_bytes() for p in self.library.rglob("(unfinished)*")], [b"Lift", b"Lift"])
        self.assertTrue(recent.exists())
        self.assertFalse(worker.reg.get_state("unfinished"))


class T36Worker(Env):
    def test_image_budget(self):
        from ftc import extract as ex
        w = self.worker()
        path = self.src / "lift.tif"
        import struct
        for count in (6, 5, 0):
            # each page is one directory of 18 bytes: one entry (image width) and the place of the next directory
            path.write_bytes(b"II*\0" + struct.pack("<I", 8) + b"".join(
                struct.pack("<HHHIII", 1, 256, 4, 1, 1, 8 + 18 * i if i < count else 0)
                for i in range(1, count + 1)))
            with mock.patch.object(ex, "run", side_effect=RuntimeError("OCR")) as run:
                with self.assertRaises(RuntimeError if count == 5 else ex.ExtractionError):
                    w.extract_snapshot({"ext": ".tif"}, path, False)
                self.assertEqual(run.called, count == 5)

    def test_repair_budget(self):
        from ftc import extract as ex
        w = self.worker()
        for limit in (0, 1):
            w.cfg["ocr_daytime_max_pages"] = limit
            with (mock.patch.object(ex, "estimate_ocr_pages", return_value=0),
                  mock.patch.object(ex, "pdf_info", return_value=(2, {1: (500, 700), 2: (500, 700)})),
                  mock.patch.object(ex, "pdftotext_page", return_value="Lift inspection " * 10),
                  mock.patch.object(ex, "pages_for_ocr", return_value={}),
                  mock.patch.object(ex, "count_arabic", return_value=50),
                  mock.patch.object(ex, "bbox_words", return_value=[]),
                  mock.patch.object(ex, "find_gutter", return_value=None),
                  mock.patch.object(ex, "arabic_garbled", return_value=True),
                  mock.patch.object(ex, "ocr_pdf_page", return_value=("Lift", 90)) as read):
                with self.assertRaises(ex.ExtractionError) as error:
                    w.extract_snapshot({"ext": ".pdf"}, self.src / "lift.pdf", False)
                self.assertEqual(error.exception.status, "deferred")
                self.assertEqual(read.call_count, limit)

    def test_scan_between_batches(self):
        w = self.worker()
        calls = []

        def batch():
            calls.append("batch")
            if len(calls) == 2:
                w.reg.set_state("next_scan", 0)
                return 1
            return 0

        with (mock.patch.object(w, "scan_all", side_effect=lambda: calls.append("scan")),
              mock.patch.object(w, "process_batch", side_effect=batch),
              mock.patch("ftc.worker.time.sleep", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            w.loop()
        self.assertEqual(calls[:4], ["scan", "batch", "scan", "batch"])

    def test_queue_pause(self):
        w = self.worker()
        w.cfg["workers"] = 1
        for i in range(6):
            (self.src / f"lift{i}.pdf").write_bytes(b"lift")
        w.scan_all()
        ids = sorted(r["id"] for r in w.reg.files())
        for i in ids:
            w.reg.con.execute("UPDATE files SET mtime=id WHERE id=?", (i,))
        w.reg.con.commit()
        self.assertEqual({r["id"] for r in w.due_rows(2)}, {ids[0], ids[-1]})
        w.scan_all()
        def pause(*args):
            (self.state / "PAUSE").touch()
            raise OSError("lift")
        with mock.patch.object(w, "convert", side_effect=pause) as convert:
            w.process_batch()
            self.assertEqual(convert.call_count, 1)

    def test_folder_age(self):
        from ftc.health import worker_health
        w = self.worker()
        w.scan_all()
        key = "scan:" + w.collections()[0]["sources"][0]["path"]
        info = w.reg.get_state(key)
        self.assertTrue(info)
        info["complete"] = "2001-01-01T00:00:00+00:00"
        w.reg.set_state(key, info)
        w.heartbeat()
        self.assertEqual(worker_health(w.cfg)["status"], "attention")

    def test_index_replay(self):
        make_pdf(self.src / "lift.pdf", [["Lift maintenance in the building lobby " * 4]])
        w = self.worker()
        idx = w.index(w.coll("Sample"))
        with mock.patch.object(idx, "replace_file", side_effect=OSError("Lift index")):
            w.run_once()
        r = w.reg.files()[0]
        key = f"pending:{r['id']}"
        self.assertEqual(w.reg.get_state(key), r["sha256"])
        self.assertIn("index", str(w.validate()[1]))
        w.run_once()
        self.assertFalse(w.reg.get_state(key))
        self.assertTrue(idx.search("lift"))


class T36Web(T09Web):
    for _name in [n for n in dir(T09Web) if n.startswith("test_")]:
        locals()[_name] = None

    def test_home_scan(self):
        w = self.worker()
        w.reg.set_state("scan:S/Alpha", {"complete": "2001-01-01T00:00:00+00:00"})
        w.heartbeat()
        page = self.req("GET", "/", cookie=self.login("admin1"))[2].lower()
        for label in ("next scan", "oldest waiting since", "attention", "s/alpha"):
            self.assertIn(label, page)
        self.assertNotIn("oldest waiting since", self.req("GET", "/", cookie=self.login("viewer1"))[2].lower())

    def test_copy_pages(self):
        cookie = self.login("admin1")
        row = self.worker().reg.by_id(self.alpha)
        data = "### Page 1\nLobby\n### Page 2\nLift"
        (self.library / row["library_path"]).write_text(data)
        with mock.patch("ftc.web.regular_bytes", side_effect=OSError("lift")):
            page = self.req("GET", f"/doc?id={self.alpha}&page=2", cookie=cookie)[2]
            self.assertIn("Lift", page)
            self.assertNotIn("Lobby", page)
            self.assertEqual(self.req("GET", f"/text?id={self.alpha}", cookie=cookie)[2], data)

    def test_busy(self):
        from ftc.web import Server, Handler
        with Server(("127.0.0.1", 0), Handler) as server:
            for _ in range(16):
                self.assertTrue(server.slots.acquire(False))
            request = mock.Mock()
            server.process_request(request, ("127.0.0.1", 1))
            self.assertIn(b"503", request.sendall.call_args.args[0])

    def test_more_matches(self):
        w = self.worker()
        w.index(w.coll("Alpha")).replace_file(self.alpha, "lift.pdf", [(i, "lift") for i in range(1, 110)])
        w.reg.set_state(f"pending:{self.alpha}", "lift")
        cookie = self.login("viewer1")
        page = self.req("GET", "/search?q=lift", cookie=cookie)[2]
        for word in ("Showing up to 100", "text from an earlier version", f"document={self.alpha}"):
            self.assertIn(word, page)
        more = self.req("GET", f"/search?q=lift&document={self.alpha}&offset=100", cookie=cookie)[2]
        self.assertIn("p. 109", more)

    def test_scoped_suggestions(self):
        for user in ("viewer1", "admin1"):
            result = self.req("GET", "/suggest?q=alpha&collection=Beta", cookie=self.login(user))[2]
            self.assertEqual(result, "[]")


def made_up_arabic_font():
    """A tiny TrueType font (cmap, maxp, GSUB and outline boxes): U+0621..U+064A are glyphs 1..42, U+FEFB is glyph 60.
    GSUB: beh 8 has the shape 50, which has the stretched shape 51. Lam 36 with alef 7 is glyph 60. Glyph 70 is in no
    table and is a low flat stroke on the baseline (a kashida piece). All other outlines are empty."""
    segs = [(0x621, 0x64A, 1 - 0x621), (0xFEFB, 0xFEFB, 60 - 0xFEFB), (0xFFFF, 0xFFFF, 1)]
    n = len(segs)
    sub = struct.pack(">HHHHHHH", 4, 16 + 8 * n, 0, 2 * n, 0, 0, 0)
    sub += b"".join(struct.pack(">H", e) for _, e, _ in segs) + b"\0\0"
    sub += b"".join(struct.pack(">H", a) for a, _, _ in segs) + b"".join(struct.pack(">H", d & 0xFFFF) for *_, d in segs)
    sub += b"\0\0" * n
    cmap = struct.pack(">HHHHI", 0, 1, 3, 1, 12) + sub
    maxp = struct.pack(">IH", 0x5000, 80)

    def single(a, b):
        return struct.pack(">HHHH", 2, 8, 1, b) + struct.pack(">HHH", 1, 1, a)
    lig = (struct.pack(">HHHH", 1, 8, 1, 14) + struct.pack(">HHH", 1, 1, 36) + struct.pack(">HH", 1, 4)
           + struct.pack(">HHH", 60, 2, 7))
    lookups, body, offs = [(1, single(8, 50)), (1, single(50, 51)), (4, lig)], b"", []
    for kind, table in lookups:
        offs.append(2 + 2 * len(lookups) + len(body))
        body += struct.pack(">HHHH", kind, 0, 1, 8) + table
    gsub = struct.pack(">IHHH", 0x10000, 10, 10, 10) + struct.pack(">H", len(lookups)) + b"".join(
        struct.pack(">H", o) for o in offs) + body
    head = bytearray(54)
    head[18:20], head[50:52] = struct.pack(">H", 1000), struct.pack(">H", 0)        # units per em, short loca
    glyf = struct.pack(">hhhhh", 0, 0, 0, 500, 100) + b"\0\0"                     # glyph 70: 500 wide, 100 high
    loca = b"".join(struct.pack(">H", 0 if g <= 70 else 6) for g in range(81))
    tables = [(b"GSUB", gsub), (b"cmap", cmap), (b"glyf", glyf), (b"head", bytes(head)), (b"loca", loca), (b"maxp", maxp)]
    head, data = struct.pack(">IHHHH", 0x10000, len(tables), 0, 0, 0), b""
    for tag, t in tables:
        head += tag + struct.pack(">III", 0, 12 + 16 * len(tables) + len(data), len(t))
        data += t + b"\0" * (-len(t) % 4)
    return head + data


def make_wrong_map_pdf(path, lines):
    """Arabic PDF the way some old writers make them: a Type0 Identity font whose ToUnicode map gives wrong letters.
    lines: per line, words as glyph lists in visual order (right to left words, first glyph leftmost)."""
    ff = zlib.compress(made_up_arabic_font())
    tu = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap 1 begincodespacerange <0000> <FFFF>"
          b" endcodespacerange 1 beginbfrange <0000> <FFFF> <062F> endbfrange endcmap end end")
    ops = [b"BT /F1 20 Tf"]
    for i, words in enumerate(lines):
        x = 500
        for w in words:
            x -= 10 * len(w) + 10
            ops.append(b"1 0 0 1 %d %d Tm <%s> Tj" % (x, 700 - 30 * i, "".join("%04X" % g for g in w).encode()))
    content = b"\n".join(ops + [b"ET"])
    objs = [b"<< /Type /Font /Subtype /Type0 /BaseFont /AAAAAA+Made /Encoding /Identity-H /DescendantFonts [2 0 R]"
            b" /ToUnicode 5 0 R >>",
            b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /AAAAAA+Made /CIDSystemInfo << /Registry (Adobe)"
            b" /Ordering (Identity) /Supplement 0 >> /FontDescriptor 3 0 R /DW 500 /CIDToGIDMap /Identity >>",
            b"<< /Type /FontDescriptor /FontName /AAAAAA+Made /Flags 4 /FontBBox [0 -200 1000 800] /ItalicAngle 0"
            b" /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 /FontFile2 4 0 R >>",
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(ff) + ff + b"\nendstream",
            b"<< /Length %d >>\nstream\n" % len(tu) + tu + b"\nendstream",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Page /Parent 8 0 R /MediaBox [0 0 612 792] /Contents 6 0 R /Resources << /Font << /F1 1 0 R >> >> >>",
            b"<< /Type /Pages /Kids [7 0 R] /Count 1 >>",
            b"<< /Type /Catalog /Pages 8 0 R >>"]
    write_pdf(path, objs, 9)


class T37FontMaps(unittest.TestCase):
    """1.10.6: Arabic letters from the embedded fonts when the ToUnicode map of the PDF is wrong."""
    CFG = {"per_file_timeout": 30, "ocr": {"languages": "eng+ara", "dpi": 300, "min_chars": 10}}
    # "باب" is beh in its first shape 50, alef 7, beh 8. "سـلام" is seen 19, a kashida piece 70, lam-alef 60, meem 37.
    LINE = [[8, 7, 50], [37, 60, 70, 19]]

    def test_letters_come_from_the_font_and_the_original_stays(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "letter.pdf"
            make_wrong_map_pdf(pdf, [self.LINE] * 6)
            before = pdf.read_bytes()
            page = ex.extract_pdf(pdf, self.CFG, ocr_allowed=False)["pages"][0]
            self.assertEqual(pdf.read_bytes(), before)
            self.assertEqual(os.listdir(td), ["letter.pdf"])
        self.assertEqual(page["plain"].split("\n")[0].strip(), "باب سلام")
        self.assertIn("arabic letters read from the embedded fonts", page["flags"])

    def test_glyph_letters_follow_cmap_and_gsub(self):
        from ftc import pdffonts
        letters = pdffonts.glyph_letters(made_up_arabic_font())
        self.assertEqual((letters[8], letters[50], letters[51], letters[60]), ("ب", "ب", "ب", "\ufefb"))
        self.assertNotIn(70, letters)                                  # in no table
        self.assertIsNone(pdffonts.repaired(b"%PDF-1.4 no fonts"))

    def test_shared_map_with_leading_zeros_is_left_alone(self):
        from ftc import pdffonts
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "letter.pdf"
            make_wrong_map_pdf(pdf, [self.LINE])
            data = pdf.read_bytes()
        self.assertIsNotNone(pdffonts.repaired(data))
        shared = data.replace(b"%%EOF", b"% /Type0 /Identity /ToUnicode 05 0 R\n%%EOF")    # a second user of map 5
        self.assertIsNone(pdffonts.repaired(shared))

    def test_repair_is_an_appended_update(self):
        from ftc import pdffonts
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "letter.pdf"
            make_wrong_map_pdf(pdf, [self.LINE])
            data = pdf.read_bytes()
        fixed = pdffonts.repaired(data)
        self.assertTrue(fixed.startswith(data))
        self.assertIn(b"/Prev", fixed[len(data):])

    def test_split_arabic_boxes_are_one_word(self):
        from ftc import extract as ex
        # "الصيانة" cut at its kashida and once more with the boxes overlapping a little, then a real space
        boxes = [("ةــ", 100, 109), ("نا", 110, 117), ("يصلا", 116.9, 132), ("ىنبملل", 137, 160), ("4471", 164, 184)]
        xml = "<page>" + "".join(f'<word xMin="{a}" yMin="400" xMax="{b}" yMax="415">{t}</word>'
                                 for t, a, b in boxes) + "</page>"
        with mock.patch.object(ex, "run", return_value=xml.encode()):
            words = ex.bbox_words("x.pdf", 1, 30)
        self.assertEqual([w[4] for w in words], ["الصيانة", "للمبنى", "4471"])

    def test_gutter_allows_a_centered_signature_and_footer(self):
        from ftc import extract as ex
        cols = [(50, y, 250, y + 4, "Lift") for y in range(0, 800, 10)] + [(350, y, 550, y + 4, "مصعد") for y in range(0, 800, 10)]
        centered = [(150, 900 + 10 * i, 450, 904 + 10 * i, "Signature") for i in range(5)]
        self.assertEqual(ex.find_gutter(cols + centered[:4], 600), 300)       # 4 of 164 words
        self.assertIsNone(ex.find_gutter(cols + centered, 600))               # 5 of 165 words
        form = [(160, y, 290, y + 4, "Lift") for y in range(0, 90, 10)] + [(310, y, 440, y + 4, "مصعد") for y in range(0, 90, 10)]
        self.assertIsNone(ex.find_gutter(form + [(270, 100, 330, 104, "Head"), (270, 110, 330, 114, "Head")], 600))

    def test_close_arabic_words_stay_apart(self):
        from ftc import extract as ex
        boxes = [("تيب", 0, 20, 0), ("يف", 21.7, 41.7, 0), ("ــ", 45, 48, 0), ("12", 48, 58, 0),   # the smallest real space
                 ("تيبـ", 0, 20, 20), ("يف", 22.5, 42.5, 20)]                                # a tatweel at a real space
        xml = "<page>" + "".join(f'<word xMin="{a}" yMin="{y}" xMax="{b}" yMax="{y + 10}">{t}</word>'
                                 for t, a, b, y in boxes) + "</page>"
        with mock.patch.object(ex, "run", return_value=xml.encode()):
            words = ex.bbox_words("x.pdf", 1, 30)
        self.assertEqual([w[4] for w in words], ["بيت", "في", "12", "بيت", "في"])

    def test_wrong_map_needs_proof(self):
        from ftc import pdffonts
        letters = pdffonts.glyph_letters(made_up_arabic_font())
        right = {g: v for g, v in letters.items() if g < 43}
        right[35] = "\u06a9"                                              # Persian kaf for kaf: the same letter
        self.assertIsNone(pdffonts.merged(letters, right, 80))
        self.assertIsNone(pdffonts.merged(letters, {**right, 8: "\u062f"}, 80))        # one disagreement is no proof
        self.assertIsNone(pdffonts.merged(letters, {**right, 70: "\u0640", 71: "\u0640"}, 80, thin=lambda g: g > 69))
        lam_alef = {**right, 60: "\u0644\u0627"}                          # right, but lam-alef as two letters
        self.assertIsNone(pdffonts.merged(letters, lam_alef, 80))
        self.assertEqual(pdffonts.ligatures(letters, lam_alef), {60: "\ufefb"})
        self.assertEqual(pdffonts.ligatures({**letters, 61: "\ufdf2"}, {61: "\u0627\u0644\u0644\u0647"}), {})   # only lam-alef
        stroke = pdffonts.merged(letters, {**right, 70: "\u062e"}, 80, thin=lambda g: g == 70)   # a kashida named as a letter
        self.assertEqual(stroke[70], pdffonts.TATWEEL)
        wrong = {**right, **{g: "\u062f" for g in (8, 10, 11, 12, 13)}, 70: "\u062f", 71: ".", 72: "\u0628"}   # 5 of 43 wrong
        m = pdffonts.merged(letters, wrong, 80, thin=lambda g: g == 70)   # 70 is a low flat stroke, 72 is not
        self.assertEqual((m[8], m[10], m[35], m[70], m[71], m[72]),
                         ("\u0628", "\u062a", "\u0643", pdffonts.TATWEEL, ".", "\u0628"))

    def test_hostile_font_tables_are_limited(self):
        from ftc import pdffonts
        cov = struct.pack(">HH", 2, 1000) + struct.pack(">HHH", 0, 65535, 0) * 1000
        with self.assertRaises(ValueError):
            pdffonts._coverage(cov, 0, 65536, pdffonts.Budget())
        self.assertIsNone(pdffonts.repaired(b"%PDF-1.4 /FontFile2 /Identity /Encrypt"))
        began = time.monotonic()
        self.assertIsNone(pdffonts.repaired(b"%PDF-1.4 /FontFile2 /Identity " + b"7" * 300000))   # a long run of digits
        self.assertLess(time.monotonic() - began, 2)
        began = time.monotonic()
        pdffonts.old_map(b"beginbfchar " * 200000, pdffonts.Budget())             # blocks that never close
        self.assertLess(time.monotonic() - began, 2)
        pdffonts.old_map(b"beginbfrange " + b"<01><02>[" * 200000 + b"endbfrange", pdffonts.Budget())   # arrays that never close
        self.assertLess(time.monotonic() - began, 4)
        old = pdffonts.old_map(b"1 beginbfrange <0001> <0003> [<0628> <062A> <062B>] endbfrange"
                               b" 1 beginbfrange <0040> <0040> <0628062A062B> endbfrange", pdffonts.Budget())
        self.assertEqual(old, {1: "\u0628", 2: "\u062a", 3: "\u062b", 64: "\u0628\u062a\u062b"})

    def test_unusable_copy_falls_back_to_the_original(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "letter.pdf"
            make_wrong_map_pdf(pdf, [self.LINE] * 6)
            with mock.patch.object(ex.pdffonts, "repaired", return_value=b"%PDF-1.4 broken"):
                page = ex.extract_pdf(pdf, self.CFG, ocr_allowed=False)["pages"][0]
        self.assertNotIn("arabic letters read from the embedded fonts", page["flags"])


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ------------------------------------------------------------------ 1.10.7: failure modes

class T40WebSafety(T09Web):
    def test_text_download_is_audited(self):
        ck = self.login("viewer1")
        self.assertEqual(self.req("GET", f"/text?id={self.alpha}", cookie=ck)[0], 200)
        from ftc.register import control_db
        rows = control_db(self.state).execute("SELECT username, detail FROM audit WHERE action='open_text'").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("viewer1", "Alpha/<script>alpha.pdf")])

    def test_secure_cookies_and_hsts_follow_real_tls(self):
        from ftc import web
        st, h, _ = self.req("POST", "/login", {"username": "admin1", "password": "correct horse 1"})
        self.assertNotIn("Secure", h["Set-Cookie"])
        self.assertNotIn("Strict-Transport-Security", h)
        with mock.patch.object(web, "TLS", True):
            st, h, _ = self.req("POST", "/login", {"username": "admin1", "password": "correct horse 1"})
            self.assertIn("; Secure", h["Set-Cookie"])
            self.assertIn("max-age=", h["Strict-Transport-Security"])
            ck = h["Set-Cookie"].split(";")[0]
            st, h, _ = self.req("POST", "/logout", {"csrf": self.csrf(ck)}, cookie=ck)
            self.assertEqual(st, 303)
            self.assertIn("; Secure", h["Set-Cookie"])

    def test_failed_logins_stay_bounded(self):
        from ftc import web
        now_t = time.time()
        web.FAILED.update({f"ip:10.0.{i // 256}.{i % 256}": (1, now_t - i) for i in range(50)})
        with mock.patch.object(web, "FAILED_MAX", 10):
            self.req("POST", "/login", {"username": "nobody", "password": "wrong"})
            self.assertLessEqual(len(web.FAILED), 10)
            self.assertIn("user:nobody", web.FAILED)


    def test_settings_typo_keeps_the_page_running(self):
        from ftc import web
        ck = self.login("admin1")
        for n, bad in enumerate(("workers: 0\n", "collections: [\n")):
            self.cfg_path.write_text(self.cfg_path.read_text("utf-8") + bad, "utf-8")
            os.utime(self.cfg_path, (time.time() + 5 + n, time.time() + 5 + n))
            self.assertEqual(self.req("GET", "/documents", cookie=ck)[0], 200)
            self.write_cfg()
        self.write_cfg(company="Tower Office")
        os.utime(self.cfg_path, (time.time() + 9, time.time() + 9))
        self.assertEqual(self.req("GET", "/documents", cookie=ck)[0], 200)
        self.assertEqual(web.APP.cfg["company"], "Tower Office")          # a good file is read again


class T40TlsFailsClosed(Env):
    def test_missing_certificate_stops_the_page(self):
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.worker()
        env = dict(os.environ, FTC_PORT=str(port), FTC_TLS_CERT=str(self.tmp / "gone.crt"),
                   FTC_TLS_KEY=str(self.tmp / "gone.key"), PYTHONPATH=str(HERE))
        env.pop("FTC_ADDRESS", None)
        p = subprocess.Popen([sys.executable, "-m", "ftc.web"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            out, _ = p.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            self.fail("the page started without its certificate")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"FTC_TLS_CERT", out)


class T40Worker(Env):
    def test_dashboard_shows_the_document_being_converted(self):
        from ftc.register import Register
        make_pdf(self.src / "lift contract.pdf", [["lift maintenance contract"]])
        backdate_tree(self.shares)
        w = self.worker()
        w.scan_all()
        seen = []

        def slow(row, src, night):
            seen.append(w.current)
            for _ in range(50):
                hb = Register(self.state).get_state("heartbeat") or {}
                if hb.get("current"):
                    seen.append(hb["current"])
                    break
                time.sleep(0.1)
            raise OSError("stop here")

        with mock.patch.object(w, "convert", side_effect=slow):
            w.process_batch()
        want = {"collection": "Sample", "path": "lift contract.pdf"}
        self.assertEqual(seen, [want, want])
        self.assertIsNone(w.current)

    def test_time_runs_out_keeps_a_partial_copy(self):
        from ftc import extract as ex
        w = self.worker()
        calls = []

        def ocr(*a, **k):
            calls.append(a[1])
            ex._LIMIT.end = time.monotonic() - 1          # the document's time is used up after the first page
            return "Lift inspection report " * 5, 90

        with (mock.patch.object(ex, "pdf_info", return_value=(3, {n: (500, 700) for n in (1, 2, 3)})),
              mock.patch.object(ex, "pdftotext_page", return_value="Cleaning schedule " * 10),
              mock.patch.object(ex, "pages_for_ocr", return_value={1: "empty", 2: "empty", 3: "empty"}),
              mock.patch.object(ex, "ocr_pdf_page", side_effect=ocr)):
            res = w.extract_snapshot({"ext": ".pdf"}, self.src / "lift.pdf", True)
        self.assertEqual(calls, [1])
        self.assertEqual(len(res["pages"]), 3)
        self.assertTrue(any("OCR stopped at page 2 of 3" in x for x in res["warnings"]))
        self.assertIn("not read by OCR, time ran out", res["pages"][2]["flags"])
        self.assertIsNone(ex.time_left())          # the next document starts with a fresh limit

    def test_daytime_page_count_is_inside_the_time_limit(self):
        from ftc import extract as ex
        w = self.worker()
        seen = []

        def count(*a):
            seen.append(ex.time_left())
            return 99
        with mock.patch.object(ex, "estimate_ocr_pages", side_effect=count), self.assertRaises(ex.ExtractionError):
            w.extract_snapshot({"ext": ".pdf"}, self.src / "lift.pdf", False)
        self.assertTrue(seen and seen[0] is not None and seen[0] > 0)
        self.assertIsNone(ex.time_left())
        with (mock.patch.object(ex, "pdf_info", return_value=(2, {1: (500, 700), 2: (500, 700)})),
              mock.patch.object(ex, "pdftotext_page", side_effect=ex.OutOfTime()),
              self.assertRaises(ex.OutOfTime)):
            ex.estimate_ocr_pages(self.src / "lift.pdf", 10, 40)

    def test_tool_that_leaves_a_process_behind_still_ends(self):
        from ftc import extract as ex
        script = "import subprocess, sys; c = subprocess.Popen(['sleep', '20']); print(c.pid, flush=True)"
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired) as e:
            ex.run([sys.executable, "-c", script], 2)
        self.assertLess(time.time() - t0, 10)
        pid = int(e.exception.output.split()[0])
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_time_limit_holds_after_the_output_ends(self):
        from ftc import extract as ex
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired):
            ex.run([sys.executable, "-c", "import os, time; os.close(1); time.sleep(20)"], 2)
        self.assertLess(time.time() - t0, 8)

    def test_tool_is_ended_when_a_helper_cannot_start(self):
        from ftc import extract as ex
        made, real = [], ex.subprocess.Popen

        def popen(*a, **k):
            made.append(real(*a, **k))
            return made[-1]
        with mock.patch.object(ex.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(ex.threading.Thread, "start", side_effect=RuntimeError("no thread")), \
                self.assertRaises(RuntimeError):
            ex.run([sys.executable, "-c", "import time; time.sleep(20)"], 30)
        self.assertEqual(len(made), 1)
        self.assertIsNotNone(made[0].returncode)          # ended and reaped, not left running

    def test_pictures_stop_when_time_runs_out(self):
        from ftc import extract as ex
        doc = self.tmp / "lift.docx"
        with zipfile.ZipFile(doc, "w") as z:
            for i in (0, 0, 1, 2):          # the first picture twice: read once, counted twice
                z.writestr(f"word/media/image{len(z.namelist())}.png", (b"picture %d " % i) * (ex.PICTURE_MIN // 8 + 1))
        with mock.patch.object(ex, "image_pages", side_effect=[[], ex.OutOfTime()]) as read:
            texts, warns = ex.picture_texts(doc, {})
        self.assertEqual(read.call_count, 2)
        self.assertEqual(texts, {})
        self.assertTrue(any("after 2 of 4" in w and "per_document_timeout" in w for w in warns), warns)

    def test_reservation_lasts_until_the_snapshot_is_gone(self):
        from ftc import worker as wk
        make_pdf(self.src / "lift.pdf", [["lift"]])
        backdate_tree(self.shares)
        w = self.worker()
        w.scan_all()
        row = w.reg.get("Sample", "lift.pdf")
        held = []
        real = wk.tempfile.TemporaryDirectory

        class Watched(real):
            def __exit__(self, *a):
                held.append(len(wk.Worker._tmp_reserved))
                return super().__exit__(*a)
        with mock.patch.object(wk.tempfile, "TemporaryDirectory", Watched), \
                mock.patch.object(w, "extract_snapshot", return_value={}):
            w.convert(row, self.src / "lift.pdf", True)
        self.assertEqual(held, [1])
        self.assertEqual(wk.Worker._tmp_reserved, {})

    def test_tool_output_and_time_are_bounded(self):
        from ftc import extract as ex
        self.assertEqual(ex.run([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"], 20, b"lift"), b"lift")
        with mock.patch.object(ex, "OUTPUT_MAX", 1000), self.assertRaises(ex.ExtractionError) as e:
            ex.run([sys.executable, "-c", "print('x' * 5000)"], 20)
        self.assertEqual(e.exception.status, "too_large")
        with self.assertRaises(subprocess.TimeoutExpired):
            ex.run([sys.executable, "-c", "import time; time.sleep(30)"], 1)
        with self.assertRaises(subprocess.CalledProcessError):
            ex.run([sys.executable, "-c", "raise SystemExit(3)"], 20)
        ex.start_deadline(1)
        try:
            with mock.patch.object(ex, "GRACE", 0), self.assertRaises(ex.ExtractionError) as e:
                ex.run([sys.executable, "-c", "import time; time.sleep(30)"], 60)
            self.assertIn("per_document_timeout", str(e.exception))
        finally:
            ex.start_deadline(None)

    def test_temporary_space_is_shared_out(self):
        from ftc import worker as wk
        w = self.worker()
        mb = 1048576
        space = shutil._ntuple_diskusage(1000 * mb, 0, 900 * mb)
        with mock.patch.object(wk.shutil, "disk_usage", return_value=space):
            with w.tmp_room("a", 300 * mb):
                with self.assertRaises(wk.TmpFull):
                    with w.tmp_room("b", 300 * mb):
                        pass
                with w.tmp_room("c", 10 * mb):          # a small one still fits beside it
                    pass
            with w.tmp_room("b", 300 * mb):            # room again once the first is done
                pass
            with self.assertRaises(wk.ex.ExtractionError) as e:
                with w.tmp_room("d", 2000 * mb):
                    pass
            self.assertEqual(e.exception.status, "too_large")
            with self.assertRaises(OSError) as e:          # nothing else of ours runs: waiting would not help
                with w.tmp_room("e", 700 * mb):
                    pass
            self.assertNotIsInstance(e.exception, wk.TmpFull)
        self.assertEqual(wk.Worker._tmp_reserved, {})
        make_pdf(self.src / "big.pdf", [["lift"]])
        backdate_tree(self.shares)
        w.scan_all()
        for state in ("queued", "queued_force"):
            w.reg.update_id(w.reg.get("Sample", "big.pdf")["id"], status=state)
            row = w.reg.get("Sample", "big.pdf")
            w.fail(row, wk.TmpFull("waits"))
            again = w.reg.get("Sample", "big.pdf")
            self.assertEqual((again["status"], again["attempts"] or 0), (state, row["attempts"] or 0))
            self.assertIn(again["id"], [r["id"] for r in w.due_rows()])


class T40Exclusions(Env):
    def test_excluded_after_reading_leaves_search_not_the_disk(self):
        (self.src / "Drafts").mkdir()
        make_pdf(self.src / "Drafts/lift draft.pdf", [["unusual lift wording"]])
        make_pdf(self.src / "cleaning.pdf", [["cleaning rota"]])
        backdate_tree(self.shares)
        self.run_once()
        w = self.worker()
        row = w.reg.get("Sample", "Drafts/lift draft.pdf")
        idx = w.index(w.coll("Sample"))
        count = lambda fid: idx.con.execute("SELECT COUNT(*) FROM pages WHERE file_id=?", (fid,)).fetchone()[0]
        self.assertGreater(count(row["id"]), 0)
        self.write_cfg(collections=[dict(self.collections[0], exclude=["Drafts/*"])])
        self.run_once()
        w = self.worker()
        idx = w.index(w.coll("Sample"))
        self.assertEqual(w.reg.get("Sample", "Drafts/lift draft.pdf")["status"], "detached")
        self.assertEqual(count(row["id"]), 0)
        self.assertGreater(count(w.reg.get("Sample", "cleaning.pdf")["id"]), 0)
        self.assertTrue((self.src / "Drafts/lift draft.pdf").exists())
        self.assertTrue((self.src / "Drafts" / ("lift draft" + SUFFIX)).exists())
        for manual in (False, True):          # Convert again on an old page does not bring it back
            w.ctl.execute("INSERT INTO commands(command, args) VALUES ('reprocess', ?)",
                          (json.dumps({"ids": [row["id"]], "include_manual": manual}),))
            w.ctl.commit()
            w.handle_commands()
            self.assertEqual(w.reg.get("Sample", "Drafts/lift draft.pdf")["status"], "detached")
        w.reg.update_id(row["id"], status="queued")          # queued some other way: still never converted
        self.assertNotIn(row["id"], [r["id"] for r in w.due_rows()])
        w.reg.update_id(row["id"], status="detached")
        summary, _, _ = w.migrate_register()
        self.assertEqual(summary.get("restore", 0), 0)
        for cli in (["reprocess", "Sample/Drafts/lift draft.pdf"], ["rebuild", "--confirm"]):
            subprocess.run([sys.executable, "-m", "ftc", *cli], cwd=HERE, check=True, capture_output=True)
            self.assertEqual(self.worker().reg.get("Sample", "Drafts/lift draft.pdf")["status"], "detached", cli)
        self.write_cfg()
        self.run_once()
        self.assertGreater(count(self.worker().reg.get("Sample", "Drafts/lift draft.pdf")["id"]), 0)

    def test_exclusion_works_while_the_folder_is_away(self):
        make_pdf(self.src / "lift.pdf", [["unusual lift wording"]])
        backdate_tree(self.shares)
        self.run_once()
        away = self.src.with_name("away")
        self.src.rename(away)
        try:
            self.write_cfg(collections=[dict(self.collections[0], exclude=["lift.pdf"])])
            self.run_once()
            w = self.worker()
            r = w.reg.get("Sample", "lift.pdf")
            self.assertEqual(r["status"], "detached")
            self.assertEqual(w.index(w.coll("Sample")).con.execute("SELECT COUNT(*) FROM pages WHERE file_id=?", (r["id"],)).fetchone()[0], 0)
        finally:
            away.rename(self.src)
        self.assertTrue((self.src / ("lift" + SUFFIX)).exists())
        self.assertFalse(list(self.library.rglob("_Retired")))


class T41LightTextOnColour(unittest.TestCase):
    """1.10.8: a title in light letters on a coloured band is lost under one threshold for the page. Another reading
    that found it fills the gap, in its place above the text below it."""

    def test_gap_filled_from_local_reading(self):
        from ftc import extract as ex

        def word(x, y, text, line):
            return ex.Word(x, y, x + 20 * len(text), y + 30, text, 92.0, (1, 1, line, 1))

        body = [word(100 + 260 * i, 400 + 60 * n, "cleaning", n) for n in range(6) for i in range(2)]   # under 15 words: not a table
        plain = ex.Reading("\n".join(["cleaning cleaning"] * 6) + "\n", 92, body)
        title = word(100, 100, "Liftrooms", 9)
        local = ex.Reading("Liftrooms\n\ncleaning\n", 85, [title, body[0]])

        def ocr(image, langs, timeout, dpi, *options):
            return local if options == ex.SAUVOLA else plain

        with tempfile.TemporaryDirectory() as td:
            make_pdf(Path(td) / "a.pdf", [["x"]])
            with mock.patch.object(ex, "ocr_image", side_effect=ocr):
                text, conf = ex.ocr_pdf_page(Path(td) / "a.pdf", 1, "eng", 50, 60)
        self.assertEqual(conf, 92)
        self.assertEqual(text.split("\n")[0], "Liftrooms")
        self.assertEqual(text.count("cleaning"), 12)


def make_sideways_table(path):
    """A ruled table: wide cells of upright text and one narrow cell with a label printed bottom to top."""
    rows = "".join(f"0 -22 Td (Cleaning of the lobby and the lifts in block {i} each week) Tj\n" for i in range(18))
    stream = (b"1 w 40 200 540 480 re S 90 200 m 90 680 l S\nBT /F1 11 Tf 100 690 Td " + rows.encode()
              + b"ET\nBT /F1 13 Tf 0 1 -1 0 70 260 Tm (Liftroom Service Code 020) Tj ET")
    objs = [b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Page /Parent 4 0 R /MediaBox [0 0 612 792] /Contents 2 0 R /Resources << /Font << /F1 1 0 R >> >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>", b"<< /Type /Catalog /Pages 4 0 R >>"]
    write_pdf(path, objs, 5)


class T41SidewaysCells(unittest.TestCase):
    """1.10.8: a label printed bottom to top in a narrow cell is read turned a quarter and added to the page."""

    def test_sideways_label_found(self):
        from ftc import extract as ex
        ex.start_deadline(300)
        real = ex.ocr_image

        def ocr(image, langs, timeout, dpi, *options):           # on a poor scan the upright readings miss the cell
            r = real(image, langs, timeout, dpi, *options)
            if "--psm" in options:
                return r
            lines = {}
            for w in r.words:
                if w.x0 > 375:
                    lines.setdefault(w.line, []).append(w.text)
            return ex.Reading("\n".join(" ".join(t) for t in lines.values()) + "\n", r.conf,
                              [w for w in r.words if w.x0 > 375])

        with tempfile.TemporaryDirectory() as td:
            make_sideways_table(Path(td) / "t.pdf")
            with mock.patch.object(ex, "ocr_image", side_effect=ocr):
                text, _ = ex.ocr_pdf_page(Path(td) / "t.pdf", 1, "eng", 300, 120)
        self.assertIn("Service Code 020", text)                     # words of the label in reading order
        self.assertEqual(text.count("Cleaning"), 18)


class T41UnsureWordReadAgain(unittest.TestCase):
    """1.10.8: a reference number in a letter header that the page reading turns into one letter in a wide box is read
    again on its own."""

    def test_header_number_read_again(self):
        from ftc import extract as ex
        ex.start_deadline(300)
        real = ex.ocr_image

        def ocr(image, langs, timeout, dpi, *options):            # on a poor scan the page reading spoils the number
            r = real(image, langs, timeout, dpi, *options)
            if "--psm" in options:
                return r
            words = [w._replace(text="7", conf=77.0) if "/2026" in w.text else w for w in r.words]
            return ex.Reading(r.text.replace("4821/2026", "7"), r.conf, words)

        lines = ["Lift Contract Office", "", "Ref No :        4821/2026", "", "Date :     3 March 2026", ""] + [
            "Cleaning of the lobby and the lifts in block %d each week." % i for i in range(8)]
        with tempfile.TemporaryDirectory() as td:
            make_pdf(Path(td) / "a.pdf", [lines])
            with mock.patch.object(ex, "ocr_image", side_effect=ocr):
                text, _ = ex.ocr_pdf_page(Path(td) / "a.pdf", 1, "eng", 300, 120)
        self.assertIn("4821/2026", text)
        self.assertEqual(text.count("Cleaning"), 8)

    def test_second_of_two_same_words_replaced(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            page = Path(td) / "p.pgm"
            page.write_bytes(b"P5\n400 100\n255\n" + b"\xff" * 40000)
            a = ex.Word(20, 30, 90, 60, "100", 95.0, (1, 1, 1, 1))
            b = ex.Word(200, 30, 270, 60, "100", 40.0, (1, 1, 1, 1))
            again = ex.Reading("108\n", 96, [ex.Word(10, 10, 80, 40, "108", 96.0, (1, 1, 1, 1))])
            with mock.patch.object(ex, "ocr_image", return_value=again):
                r = ex.reread_unsure(page, ex.Reading("100 100\n", 67, [a, b]), "eng", 60, 300)
        self.assertEqual(r.text.split("\n")[0], "100 108")
        self.assertEqual([w.text for w in r.words], ["100", "108"])

    def test_equal_words_fixed_in_turn(self):
        from ftc import extract as ex
        with tempfile.TemporaryDirectory() as td:
            page = Path(td) / "p.pgm"
            page.write_bytes(b"P5\n600 100\n255\n" + b"\xff" * 60000)
            ws = [ex.Word(20 + 180 * i, 30, 90 + 180 * i, 60, "100", c, (1, 1, 1, 1)) for i, c in enumerate((40.0, 50.0, 95.0))]
            again = [ex.Reading(t + "\n", 96, [ex.Word(10, 10, 80, 40, t, 96.0, (1, 1, 1, 1))]) for t in ("101", "102")]
            with mock.patch.object(ex, "ocr_image", side_effect=again):
                r = ex.reread_unsure(page, ex.Reading("100 100 100\n", 62, ws), "eng", 60, 300)
        self.assertEqual(r.text.split("\n")[0], "101 102 100")
