"""The page Guides: both documents and the diagrams, to open and to download."""
import http.client
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from ftc import web
from ftc.common import sha256_file
if __package__:
    from . import test_live_page as live
else:
    import test_live_page as live

ROOT = Path(__file__).parents[1]


class Guides(unittest.TestCase):
    setUp = live.LivePage.setUp
    login = live.LivePage.login
    get = live.LivePage.get

    def fetch(self, path, cookie=True):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        conn.request("GET", path, headers={"Cookie": self.cookie} if cookie else {})
        answer = conn.getresponse()
        body = answer.read()
        conn.close()
        return answer, body

    def test_everyone_gets_every_file(self):
        self.login("cleaning")
        page = self.get("/guides")
        self.assertIn("href='/guides' aria-current=page", page)
        names = set(re.findall(r"href='/guide\?name=([a-z-]+)&amp;download=1'", page))
        self.assertEqual(names, set(web.GUIDES))
        for name, (file, *_) in web.GUIDES.items():
            for more, way in (("", "inline"), ("&download=1", "attachment")):
                answer, body = self.fetch(f"/guide?name={name}{more}")
                self.assertEqual((answer.status, body), (200, (ROOT / "docs" / file).read_bytes()), name)
                self.assertEqual(answer.getheader("Content-Disposition"), f'{way}; filename="{Path(file).name}"')
                self.assertEqual(answer.getheader("Content-Type"), "application/pdf" if file.endswith(".pdf") else "image/png")
            self.assertTrue(body.startswith(b"%PDF" if file.endswith(".pdf") else b"\x89PNG"), name)

    def test_nothing_else(self):
        self.login("manager")
        for name in ("", "?name=", "?name=..%2FCHANGELOG.md", "?name=pdf", "?name=images%2F05-home.png", "?name=%2Fetc%2Fpasswd"):
            self.get("/guide" + name, 404)

    def test_sign_in_needed(self):
        for path in ("/guides", "/guide?name=technical"):
            answer, _ = self.fetch(path, cookie=False)
            self.assertEqual((answer.status, answer.getheader("Location")), (303, "/login"))

    def test_missing(self):
        self.login("cleaning")
        with patch.object(web, "DOCS", ROOT / "missing"):
            self.assertIn("The guides are missing in this installation.", self.get("/guides"))
            self.get("/guide?name=technical", 404)


class Files(unittest.TestCase):
    def test_image(self):
        """What the page offers must be let into the image."""
        self.assertIn("COPY docs /opt/ftc/docs", (ROOT / "Dockerfile").read_text().splitlines())
        rules = [x[1:] for x in (ROOT / ".dockerignore").read_text().splitlines() if x.startswith("!docs/")]
        for file, *_ in web.GUIDES.values():
            path = Path("docs") / file
            self.assertTrue(any(path.match(r) for r in rules), file)

    def test_pdfs_are_current(self):
        """A PDF made before the last change of its document or a picture must not be released."""
        docs = ROOT / "docs"
        made = dict(reversed(line.split("  ")) for line in (docs / "pdf/made-from.txt").read_text("utf8").splitlines())
        files = [docs / "TECHNICAL.md", docs / "WALKTHROUGH.md", *docs.glob("images/*.png"), *docs.glob("pdf/*.pdf")]
        self.assertEqual(made, {f.relative_to(docs).as_posix(): sha256_file(f) for f in files}, "make the PDFs again")

    def test_pdfs_tell_no_time_zone(self):
        for f in (ROOT / "docs/pdf").glob("*.pdf"):
            self.assertEqual(set(re.findall(rb"D:\d{14}([^)]*)", f.read_bytes())), {b"+00'00'"}, f.name)


if __name__ == "__main__":
    unittest.main()
