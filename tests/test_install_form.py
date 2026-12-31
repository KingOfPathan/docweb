"""Check the offline install page and its actual text builder."""

import json
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

import yaml


DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
PAGE = (DEPLOY / "install-form.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


class PageFields(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = set()
        self.labels = []
        self.current = None
        self.links = []
        self.policy = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for key in ("src", "href"):
            if attrs.get(key):
                self.links.append(attrs[key])
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "content-security-policy":
            self.policy = attrs.get("content", "")
        if tag == "label":
            self.current = {"target": attrs.get("for"), "wrapped": False}
            self.labels.append(self.current)
        if tag in ("input", "select", "textarea", "button"):
            if attrs.get("id"):
                self.fields.add(attrs["id"])
            if self.current is not None:
                self.current["wrapped"] = True

    def handle_endtag(self, tag):
        if tag == "label":
            self.current = None


class InstallPage(unittest.TestCase):
    def test_template_marker(self):
        self.assertEqual(PAGE.count("__INSTALL_YAML__"), 1)

    def test_offline(self):
        page = PageFields()
        page.feed(PAGE)
        self.assertIn("default-src 'none'", [part.strip() for part in page.policy.split(";")])
        for link in page.links:
            self.assertNotRegex(link.strip().lower(), r"^(?:https?:)?//")

    def test_labels(self):
        page = PageFields()
        page.feed(PAGE)
        self.assertTrue(page.labels)
        for label in page.labels:
            if label["target"] is None:
                self.assertTrue(label["wrapped"], label)
            else:
                self.assertIn(label["target"], page.fields)


ANSWERS = dict(
    address="192.168.1.50", root="/mnt/tank", access="all", folders="",
    state="/mnt/fast/apps/docweb", library="/mnt/archive/TextLibrary",
    company='Office "Lifts" #2 $West', zone="UTC", port="9443",
)


@unittest.skipIf(NODE is None, "Node is unavailable")
class InstallBuilder(unittest.TestCase):
    def generate(self, changes):
        start = PAGE.index("*/", PAGE.index("/* build:start")) + 2
        end = PAGE.index("/* build:end */", start)
        template = (DEPLOY / "install-limited.yaml").read_text(encoding="utf-8")
        data = json.dumps([template, [ANSWERS | change for change in changes]])
        script = PAGE[start:end] + "\nconst [template, answers] = " + data + """
        const results = answers.map(answer => {
            const {values, errors} = check(answer)
            return Object.keys(errors).length ? {errors} : {text: build(template, values)}
        })
        process.stdout.write(JSON.stringify(results))
        """
        result = subprocess.run(
            [NODE, "-"], input=script, capture_output=True, encoding="utf-8", timeout=20
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        results = json.loads(result.stdout)
        self.assertEqual(len(results), len(changes))
        return results

    def test_finished_text(self):
        listed = dict(access="some", folders="/mnt/tank/Contracts\n/mnt/tank/Office/Lifts")
        cases = [
            ({"access": "all"}, ["/mnt/tank:/shares"]),
            (listed, ["/mnt/tank/Contracts:/shares/Contracts",
                      "/mnt/tank/Office/Lifts:/shares/Office/Lifts"]),
        ]
        results = self.generate([change for change, _ in cases])
        for (change, mounts), result in zip(cases, results):
            with self.subTest(access=change["access"]):
                self.assertNotIn("errors", result)
                text = result["text"]
                for token in ("POOL", "NAS-ADDRESS", "Your Company"):
                    self.assertNotIn(token, text)
                app = yaml.safe_load(text)
                settings = app["x-settings"]
                self.assertEqual(settings["FTC_COMPANY"], 'Office "Lifts" #2 $$West')
                self.assertEqual(settings["FTC_ADDRESS"], "192.168.1.50")
                self.assertEqual(settings["FTC_SHARES"], "/mnt/tank")
                self.assertEqual(settings["TZ"], "UTC")
                worker = app["services"]["worker"]
                web = app["services"]["web"]
                self.assertEqual(worker["volumes"], mounts + [
                    "/mnt/archive/TextLibrary:/library",
                    "/mnt/fast/apps/docweb:/state",
                ])
                self.assertEqual(web["volumes"], [m + ":ro" for m in mounts] + [
                    "/mnt/archive/TextLibrary:/library:ro",
                    "/mnt/fast/apps/docweb/register:/state/register:ro",
                    "/mnt/fast/apps/docweb/config:/state/config:ro",
                    "/mnt/fast/apps/docweb/control:/state/control",
                    "/mnt/fast/apps/docweb/certs:/certs:ro",
                ])
                portal = app["x-portals"][0]
                self.assertEqual(portal["host"], "192.168.1.50")
                self.assertEqual(portal["port"], 9443)
                self.assertIn("https://192.168.1.50:9443/", app["x-notes"])
                self.assertEqual(web["ports"], ["192.168.1.50:9443:8095"])
                self.assertEqual(web["environment"]["FTC_PORT"], "8095")

    def test_refused_answers(self):
        cases = [
            ("address", "192.0.2.256"),
            ("address", "192.0.02.10"),
            ("address", ""),
            ("root", "/mnt"),
            ("root", r"C:\Office"),
            ("root", "/mnt/tank/../Office"),
            ("root", "/mnt/tank:ro"),
            ("root", '/mnt/tank/"Office"'),
            ("state", "/mnt/fast"),
            ("state", "/mnt/tank/Office"),
            ("library", "/mnt/fast/apps/docweb/Copies"),
            ("library", "/mnt/fast/apps"),
            ("library", "/mnt/tank/Office/Copies"),
            ("company", "Office\nLifts"),
            ("zone", "Office/Lifts"),
            ("port", "1023"),
            ("port", "65536"),
            ("port", "1e4"),
            ("folders", "  "),
            ("folders", "/mnt/tank"),
            ("folders", "/mnt/tank2/Office"),
            ("folders", "/mnt/tank/Office\n/mnt/tank/Office/"),
            ("folders", "/mnt/tank/Office/Lifts\n/mnt/tank/Office"),
        ]
        changes = [dict(access="some", folders="/mnt/tank/Office") | {key: value}
                   for key, value in cases]
        for (key, value), result in zip(cases, self.generate(changes)):
            with self.subTest(field=key, value=value):
                self.assertNotIn("text", result)
                self.assertTrue(result["errors"].get(key), result)
