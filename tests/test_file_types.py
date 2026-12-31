"""1.15.0: search only in documents of a chosen file type."""
import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import test_live_page as live                       # noqa: E402

from ftc import web                                  # noqa: E402
from ftc.common import file_types                    # noqa: E402
from ftc.register import SearchIndex                 # noqa: E402


class FileTypes(unittest.TestCase):
    setUp_, login, get = live.LivePage.setUp, live.LivePage.login, live.LivePage.get

    def setUp(self):
        self.setUp_()
        slug = {c["name"]: c["slug"] for c in web.APP.cfg["collections"]}
        self.index = {n: SearchIndex(web.APP.state, slug[n]) for n in slug}
        for i in self.index.values():
            self.addCleanup(i.con.close)
        for coll, name in (("Contracts", "Lobby.pdf"), ("Contracts", "Lobby scan.PDF"), ("Contracts", "Lobby plan.docx"),
                           ("Contracts", "Lobby photo.jpeg"), ("Contracts", "Lobby old.doc"), ("Lifts", "Lobby prices.xlsx")):
            self.add(coll, name, ["The lobby is cleaned"])

    def add(self, coll, name, pages):
        r = self.reg.upsert(coll, name, share_rel=f"Office/{coll}/{name}", ext=Path(name).suffix.lower(), size=1, mtime=1.0,
                            sha256=name, status="success", output_origin="ftc")
        self.index[coll].replace_file(r["id"], name, list(enumerate(pages, 1)))
        return r["id"]

    def found(self, address):
        """Names of the documents in the text part of the result."""
        return sorted(set(re.findall(r"<article class='hit'>.*?<b dir='auto'>([^<]+)</b>", self.get(address), re.S)))

    def test_what_a_person_types(self):
        for text, want in (("", ()), ("pdf", (".pdf",)), (" .PDF ", (".pdf",)), ("*.pdf; docx,pdf", (".pdf", ".docx")),
                           ("jpg", (".jpg", ".jpeg", ".jfif")), ("tif", (".tif", ".tiff")), ("htm", (".html", ".htm")),
                           ("PowerPoint", (".pptx", ".ppt"))):
            self.assertEqual(file_types(text), (want, []), text)
        self.assertEqual(file_types("pdf, msg %"), ((".pdf",), ["msg", "%"]))

    def test_search(self):
        self.login("manager")
        every = ["Lobby old.doc", "Lobby photo.jpeg", "Lobby plan.docx", "Lobby prices.xlsx", "Lobby scan.PDF", "Lobby.pdf"]
        self.assertEqual(self.found("/search?q=lobby"), every)
        self.assertEqual(self.found("/search?q=lobby&type="), every)
        self.assertEqual(self.found("/search?q=lobby&type=.pdf"), ["Lobby scan.PDF", "Lobby.pdf"])
        self.assertEqual(self.found("/search?q=lobby&type=jpg,+excel"), ["Lobby photo.jpeg", "Lobby prices.xlsx"])
        self.assertEqual(self.found("/search?q=lobby&type=doc"), ["Lobby old.doc"])
        page = self.get("/search?q=lobby&type=xlsx")
        self.assertIn("name='type' list='types' value='xlsx'", page)
        self.assertNotIn("Lobby.pdf", page)                       # also not under "In the file name"

    def test_only_separators_and_no_word(self):
        self.login("manager")
        self.assertEqual(len(self.found("/search?q=lobby&type=,;")), 6)
        self.assertIn("Lobby.pdf", self.get("/documents?collection=Contracts&name=lobby&type=,;"))
        self.assertIn("/documents?type=pdf", self.get("/search?type=pdf"))

    def test_match_behind_many_pages_of_another_type(self):
        self.add("Contracts", "Rounds.pdf", ["cleaned cleaned cleaned"] * 150)
        self.login("manager")
        self.assertEqual(self.found("/search?q=cleaned&type=docx"), ["Lobby plan.docx"])

    def test_paging_and_ways_keep_the_type(self):
        number = self.add("Contracts", "Rounds.pdf", ["stairs"] * 150)
        self.login("manager")
        self.assertIn(f"&amp;type=pdf&amp;document={number}", self.get("/search?q=stairs&type=pdf"))
        self.assertIn("&amp;type=pdf&amp;document=", self.get(f"/search?q=stairs&type=pdf&document={number}").split("More matches")[0])
        self.assertIn("Search all file types", self.get("/search?q=stairs&type=docx"))

    def test_unknown_type_says_so(self):
        self.login("manager")
        for kind, words in (("msg", "does not read msg files"), ("xyz", "does not know the file type xyz"),
                            ("pdf,<script>", "&lt;script&gt;"), ("%25", "does not know the file type %")):
            for page in ("/search?q=lobby&type=", "/documents?type="):
                text = self.get(page + kind)
                self.assertIn(words, text)
                self.assertNotIn("Lobby.pdf", text)
                self.assertNotIn("<script>", text)

    def test_last_searches_and_suggestions(self):
        self.login("manager")
        self.get("/search?q=lobby&type=excel")
        self.assertIn("<a href='/search?q=lobby&amp;type=excel' dir='auto'>lobby (excel)</a>", self.get("/search"))
        self.assertEqual([d["name"] for d in json.loads(self.get("/suggest?q=lobby&type=excel"))], ["Lobby prices.xlsx"])
        self.assertEqual(json.loads(self.get("/suggest?q=lobby&type=xyz")), [])

    def test_browse(self):
        self.login("manager")
        page = self.get("/documents?collection=Contracts&type=pdf")
        self.assertIn("Lobby scan.PDF", page)
        self.assertNotIn("Lobby plan.docx", page)

    def test_rights_stay(self):
        self.login("cleaning")
        self.assertEqual(self.found("/search?q=lobby&type=pdf"), [])
        self.assertEqual(self.found("/search?q=lobby&type=pdf,excel&collection=Contracts"), ["Lobby prices.xlsx"])


if __name__ == "__main__":
    unittest.main()
