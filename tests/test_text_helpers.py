import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from ftc.common import normalise_for_search, slugify  # noqa: E402


class TestTextHelpers(unittest.TestCase):
    def test_nfkc_and_lowercase(self):
        self.assertEqual(normalise_for_search("ＦＴＣ ① Oﬃce"), "ftc 1 office")

    def test_arabic_letter_variants(self):
        self.assertEqual(normalise_for_search("آ أ إ ٱ ى ة"), "ا ا ا ا ي ه")

    def test_diacritics_and_tatweel(self):
        self.assertEqual(normalise_for_search("مُـعَلِّمٌ"), "معلم")

    def test_ascii_slug(self):
        self.assertEqual(slugify("--Team_A & B 2026!"), "team-a-b-2026")

    def test_distinct_stable_arabic_ids(self):
        for _ in range(2):
            self.assertEqual(slugify("ا"), "c-be0fa08bb8")
            self.assertEqual(slugify("ب"), "c-cb22e4a914")

    def test_empty_and_symbol_only_names(self):
        self.assertEqual(slugify(""), "c-e3b0c44298")
        self.assertEqual(slugify("!!!"), "c-e84c538e7f")
