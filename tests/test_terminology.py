"""terminology（术语映射）单元测试，基于 toy DB。"""
import os
import tempfile
import unittest

from src.tools.db import Database
from src.tools.terminology import Terminology
from src.tools.toy_db import build_toy_db, SYNONYMS


class TestTerminology(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "toy.sqlite")
        build_toy_db(self.path)
        self.term = Terminology(Database(self.path), synonyms=SYNONYMS)

    def tearDown(self):
        self.tmp.cleanup()

    def test_synonym_exact_hit(self):
        r = self.term.search("hba1c")
        self.assertTrue(r)
        self.assertEqual(r[0]["code"], "4548-4")

    def test_substring_match(self):
        r = self.term.search("diabetes")
        codes = {x["code"] for x in r}
        self.assertIn("44054006", codes)
        self.assertIn("46635009", codes)

    def test_synonym_priority_over_substring(self):
        # "t2dm" 只通过同义词命中到 44054006（description 里没有 "t2dm"）
        r = self.term.search("t2dm")
        self.assertEqual([x["code"] for x in r], ["44054006"])

    def test_code_system_filter(self):
        r = self.term.search("hemoglobin", code_system="LOINC")
        self.assertTrue(r)
        self.assertTrue(all(x["code_system"] == "LOINC" for x in r))

    def test_limit(self):
        r = self.term.search("diabetes", limit=2)
        self.assertLessEqual(len(r), 2)

    def test_empty_term(self):
        self.assertEqual(self.term.search(""), [])
        self.assertEqual(self.term.search("   "), [])

    def test_no_match(self):
        self.assertEqual(self.term.search("zzz_nonexistent"), [])

    def test_exact_code_lookup(self):
        r = self.term.search("4548-4", code_system="LOINC")
        self.assertEqual([x["code"] for x in r], ["4548-4"])


if __name__ == "__main__":
    unittest.main()
