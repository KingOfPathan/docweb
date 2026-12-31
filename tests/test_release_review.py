"""What the review before 1.14.0 found: contrast (WCAG 2.2 AA), language of Arabic text, security fixes and licences of the image."""
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ftc import web
import test_regression as tr

HERE = Path(__file__).resolve().parent.parent
read = lambda name: (HERE / name).read_text("utf-8")


def contrast(a, b):
    def light(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in v]
        return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]
    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + .05) / (low + .05)


class ReleaseReview(unittest.TestCase):
    def test_focus_ring_and_field_borders_can_be_seen(self):
        css = read("ftc/static/app.css")
        colour = dict(re.findall(r"--([a-z0-9-]+): (#[0-9a-f]{6});", css.split(":root", 1)[1].split("}")[0]))
        for front in ("ring", "edge"):
            for back in ("sheet", "paper", "muted"):
                self.assertGreaterEqual(contrast(colour[front], colour[back]), 3, (front, back))
        dark = re.search(r"\.side, \.hero, \.skip \{ --ring: (#[0-9a-f]{6});", css)
        for back in ("deep", "deep-2"):
            self.assertGreaterEqual(contrast(dark[1], colour[back]), 3, back)
        self.assertNotIn("border-color: transparent", re.search(r"\.find input \{[^}]*\}", css)[0])

    def test_arabic_text_names_its_language(self):
        _, html = web.Handler.reading_text("Lift contract\n\n\u0639\u0642\u062f \u0635\u064a\u0627\u0646\u0629 \u0627\u0644\u0645\u0635\u0627\u0639\u062f", "Page", 1)
        self.assertEqual(html.count("lang='ar'"), 1)
        self.assertIn("<p dir='auto'>Lift contract</p>", html)

    def test_columns_have_names(self):
        self.assertNotRegex(read("ftc/web.py"), r'table\(\([^)]*""')

    def test_image_takes_security_fixes_and_names_its_sources(self):
        text = read("Dockerfile")
        self.assertRegex(text, r"apt-get update \\\n && apt-get upgrade -y")
        self.assertIn("${source:Package} ${source:Version}", text)

    def test_every_program_of_the_image_is_in_the_notices(self):
        notices = read("THIRD-PARTY-NOTICES.md").lower()
        for name in ("poppler-utils", "tesseract", "pandoc", "python", "pyyaml", "openpyxl", "xlrd", "openssl", "snapshot.debian.org"):
            self.assertIn(name, notices)


BAD = "<img src=x onerror=alert(1)>'\"&amp;"


class Tags(HTMLParser):
    """Every attribute name of a page, as a browser sees it."""
    def __init__(self):
        super().__init__()
        self.names = []

    def handle_starttag(self, tag, attrs):
        self.names += [name for name, _ in attrs]


class Hostile(tr.T09Web):
    for _name in [n for n in dir(tr.T09Web) if n.startswith("test_")]:
        locals()[_name] = None          # its pages and users, not its tests a second time

    def setUp(self):
        super().setUp()
        for coll in ("Alpha", "Beta"):
            mail = self.shares / f"S/{coll}/{BAD} {coll}.eml"
            mail.write_text(f"Subject: {BAD}\n\n# {BAD}\n\n---\nprocessor: \"ftc 9\"\n---\n\n{BAD} lift {coll}hidden\n", "utf-8")
            tr.old(mail)
        self.run_once()
        self.ids = {r["collection"]: r["id"] for r in self.worker().reg.files() if r["ext"] == ".eml"}

    def test_names_and_contents_never_become_page_code(self):
        ck = self.login("admin1")
        for path in ("/", "/documents", "/documents?collection=Alpha", f"/doc?id={self.ids['Alpha']}", "/search?q=lift", "/problems",
                     "/connections", f"/connections?id={self.ids['Alpha']}", "/live", "/admin", "/reports", "/folders", "/folders/add?at=S/Alpha",
                     "/search?q=" + tr.urllib.parse.quote(BAD), "/documents?name=" + tr.urllib.parse.quote(BAD)):
            status, _, body = self.req("GET", path, cookie=ck)
            self.assertEqual(status, 200, path)
            self.assertNotIn("<img src=x", body, path)
            tags = Tags()
            tags.feed(body)
            self.assertFalse([a for a in tags.names if a.startswith("on")], path)

    def test_every_address_asks_for_the_right_person(self):
        source = read("ftc/web.py")
        routes = re.findall(r'"(/[a-z/]*)": self\.', source)
        self.assertGreater(len(routes), 15)
        reader, beta = self.login("viewer1"), self.ids["Beta"]
        for path in routes:
            status, head, _ = self.req("GET", path)
            self.assertEqual((status, head["Location"]), (303, "/login"), path)
            status, _, body = self.req("GET", f"{path}?id={beta}&document={beta}&q=lift&collection=Beta&at=S/Beta&name=Beta", cookie=reader)
            self.assertNotIn("Betahidden", body, path)
            self.assertNotIn(" Beta.eml", body, path)
            if path in web.ADMIN_ONLY:
                self.assertEqual(status, 403, path)
        for path in ("/admin/command", "/admin/collections"):
            self.assertEqual(self.req("POST", path, {"command": "pause"})[0], 403, path)
            self.assertEqual(self.req("POST", path, {"csrf": self.csrf(reader), "command": "pause"}, reader)[0], 403, path)

    def test_return_address_cannot_add_a_header(self):
        ck = self.login("admin1")
        for back in ("/admin\r\nX-Added: 1", "/\t/evil.test"):
            _, head, _ = self.req("POST", "/admin/command", {"csrf": self.csrf(ck), "command": "resume", "back": back}, ck)
            self.assertNotIn("X-Added", head)
            self.assertEqual(head["Location"], "/admin?m=sent")


if __name__ == "__main__":
    unittest.main()
