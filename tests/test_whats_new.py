import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ftc import web
if __package__:
    from . import test_live_page as live
else:
    import test_live_page as live


class WhatsNew(unittest.TestCase):
    setUp = live.LivePage.setUp
    login = live.LivePage.login
    get = live.LivePage.get

    def test_reader(self):
        self.login("cleaning")
        self.get("/whats-new", 403)

    def test_system(self):
        self.login("manager")
        page = self.get("/admin")
        self.assertIn(f"<a href='/whats-new'>{web.VERSION}</a>", page)
        url = "https://github.com/KingOfPathan/docweb"
        self.assertIn(f"href='{url}' target='_blank' rel='noopener noreferrer'>{url}</a> (needs the internet)", page)

    def test_releases(self):
        self.login("manager")
        page = self.get("/whats-new")
        first = re.search(r"<h2>(.*?)</h2>", page)[1]
        self.assertTrue(first.startswith(web.VERSION))
        self.assertIn("This version", first)
        self.assertIn("href='/admin' aria-current=page", page)
        self.assertIn("<details><summary>Older versions</summary>", page)
        self.assertIn("1.10.8", page.split("<summary>Older versions</summary>")[1])

    def test_markup(self):
        self.login("manager")
        file = Mock()
        file.read_text.return_value = (
            f"## {web.VERSION}\n- **Fix** <script>alert(1)</script>\n  - `code`\n"
            "[bad](javascript:alert(1)) [guide](docs/INSTALL.md) [top](#top) "
            """[safe](https://example.org/' onclick="bad")""")
        with patch.object(web, "CHANGELOG", file):
            page = self.get("/whats-new")
        self.assertIn("<strong>Fix</strong> &lt;script&gt;", page)
        self.assertIn("<ul><li><code>code</code></li></ul></li></ul>", page)
        self.assertNotIn("javascript:", page)
        self.assertIn("guide <a href='#top'>top</a>", page)
        self.assertIn("href='https://example.org/&#x27; onclick=&quot;bad&quot;'>safe</a>", page)

    def test_missing(self):
        self.login("manager")
        with patch.object(web, "CHANGELOG", Path(__file__) / "missing"):
            self.assertIn("The release notes are unavailable.", self.get("/whats-new"))


class Image(unittest.TestCase):
    def test_copy(self):
        root = Path(__file__).parents[1]
        self.assertIn("COPY CHANGELOG.md /opt/ftc/CHANGELOG.md", (root / "Dockerfile").read_text().splitlines())
        self.assertIn("!CHANGELOG.md", (root / ".dockerignore").read_text().splitlines())
