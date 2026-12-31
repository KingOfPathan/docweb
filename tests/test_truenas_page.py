"""Check the TrueNAS app page and the instructions that lead to it."""
import re
import unittest
from pathlib import Path

import yaml

if __package__:
    from . import test_install_form as form
else:
    import test_install_form as form


ROOT = Path(__file__).resolve().parents[1]
PROJECT = dict(name="Project page", scheme="https", host="github.com",
               port=443, path="/KingOfPathan/docweb")


def load(filename):
    return yaml.safe_load((ROOT / "deploy" / filename).read_text("utf8"))


class TrueNasPage(unittest.TestCase):
    def check_buttons(self, app, host, port):
        buttons = app["x-portals"]
        for button in buttons:
            self.assertIs(type(button["port"]), int)
            self.assertIn(button["scheme"], ("http", "https"))
            self.assertTrue(button["path"].startswith("/"))
            self.assertTrue(button["name"].strip())
            self.assertTrue(button["host"].strip())
        first = dict(name="Open DocWeb", scheme="https", host=host, port=port, path="/")
        self.assertEqual(buttons, [first, PROJECT])

    def test_buttons(self):
        self.check_buttons(load("install.yaml"), "0.0.0.0", 8095)
        self.check_buttons(load("install-limited.yaml"), "NAS-ADDRESS", 8095)

    def test_rights(self):
        for filename in ("install.yaml", "install-limited.yaml"):
            app = load(filename)
            notes = app["x-notes"]
            self.assertTrue(notes.startswith("![DocWeb]"))
            for service, heading in (("worker", "Worker"), ("web", "Web page")):
                with self.subTest(filename=filename, service=service):
                    section = notes.split("### " + heading + "\n", 1)[1].split("\n### ", 1)[0]
                    rights = re.findall(r"`([A-Z][A-Z0-9_]+)`", section)
                    self.assertCountEqual(rights, app["services"][service]["cap_add"])

    @unittest.skipUnless(form.NODE, "Node is unavailable")
    def test_form_keeps_notes_and_buttons(self):
        expected = load("install-limited.yaml")["x-notes"]
        answers = form.ANSWERS
        expected = expected.replace("NAS-ADDRESS:8095", answers["address"] + ":" + answers["port"])
        expected = expected.replace("/mnt/POOL/apps/docweb", answers["state"])
        expected = expected.replace("/mnt/POOL/TextLibrary", answers["library"])
        for result in form.InstallBuilder().generate([{}, dict(access="some", folders="/mnt/tank/Office")]):
            app = yaml.safe_load(result["text"])
            self.check_buttons(app, answers["address"], int(answers["port"]))
            self.assertEqual(app["x-notes"], expected)

    def test_update_path(self):
        guide = (ROOT / "docs/INSTALL.md").read_text("utf8").replace("*", "")
        self.assertNotIn("select docweb and press update", guide.lower())
        self.assertIn("Only image(s) will be updated", guide)

    def test_beginner_language(self):
        intro, heading, _ = (ROOT / "README.md").read_text("utf8").partition("## Technical details")
        self.assertTrue(heading)
        self.assertNotRegex(intro.lower(), r"markdown|full-text|container|register")
