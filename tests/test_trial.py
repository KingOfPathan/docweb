"""Live conversion checks for the test report."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from ftc import common, extract, trial


class TestTrial(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "trial"
        self.folder.mkdir()
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.root)))
        self.cfg = deepcopy(common.DEFAULTS)
        self.cfg.update(ocr_daytime_max_pages=0, _remaining=0)
        for key in ("shares_root", "library_root", "state_dir"):
            self.cfg[key] = str(self.root / key)

    def run_trial(self):
        before = deepcopy(self.cfg)
        with mock.patch.object(extract, "start_deadline", wraps=extract.start_deadline) as limit:
            rows = trial.run(self.cfg, self.folder)
        self.assertEqual(limit.call_args_list, [mock.call(120), mock.call(None)])
        self.assertIsNone(extract.time_left())
        self.assertEqual(self.cfg, before)
        self.assertEqual(list(self.root.iterdir()), [self.folder])
        self.assertEqual([row["name"] for row in rows],
                         ["PDF with text", "Scanned page", "Word", "Excel", "Web page"])
        for row in rows:
            self.assertEqual(set(row), {"name", "ok", "seconds", "problem"})
            self.assertIsInstance(row["ok"], bool)
            self.assertIsInstance(row["seconds"], float)
            self.assertEqual(row["seconds"], round(row["seconds"], 1))
        return rows

    def test_real_tools(self):
        self.assertEqual(extract.check_tools(), [])
        rows = self.run_trial()
        for row in rows:
            self.assertTrue(row["ok"], row)
            self.assertEqual(row["problem"], "")
        self.assertEqual({p.suffix for p in self.folder.iterdir()},
                         {".pdf", ".png", ".docx", ".xlsx", ".html"})

    def test_broken_pandoc(self):
        real_run = extract.run

        def broken(cmd, *args, **kwargs):
            if cmd[0] == "pandoc":
                raise extract.ExtractionError("failed", "Pandoc stopped")
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(extract, "run", side_effect=broken):
            rows = self.run_trial()
        for row in rows:
            failed = row["name"] in ("Word", "Web page")
            self.assertEqual(row["ok"], not failed, row)
            self.assertEqual(row["problem"], "ExtractionError: Pandoc stopped." if failed else "")

    def test_wrong_text(self):
        with mock.patch.object(extract, "extract", return_value=extract.single("stairs", "sample")):
            rows = self.run_trial()
        for row in rows:
            self.assertFalse(row["ok"], row)
            self.assertIn("found 0", row["problem"])

    def test_scan_accepts_three_words(self):
        result = extract.single("LI FT\nCleaning CON TRACT", "sample")
        with mock.patch.object(extract, "extract", return_value=result) as read:
            rows = self.run_trial()
        self.assertEqual([row["ok"] for row in rows], [False, True, False, False, False])
        self.assertIs(read.call_args_list[1].kwargs["ocr_allowed"], True)
