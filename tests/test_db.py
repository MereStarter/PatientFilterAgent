"""db（只读 SQLite）单元测试，基于 toy DB。"""
import os
import tempfile
import unittest

from src.tools.db import Database
from src.tools.sql_guard import SqlGuardError
from src.tools.toy_db import build_toy_db


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "toy.sqlite")
        build_toy_db(self.path)
        self.db = Database(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_query_shape(self):
        r = self.db.query("SELECT patient_id, gender FROM patients")
        self.assertEqual(r["columns"], ["patient_id", "gender"])
        self.assertEqual(r["row_count"], 4)
        self.assertFalse(r["truncated"])

    def test_query_rejects_write(self):
        with self.assertRaises(SqlGuardError):
            self.db.query("INSERT INTO patients (patient_id, birthdate) VALUES ('x', '2000-01-01')")

    def test_query_rejects_ddl(self):
        with self.assertRaises(SqlGuardError):
            self.db.query("DROP TABLE patients")

    def test_query_rejects_multi_statement(self):
        with self.assertRaises(SqlGuardError):
            self.db.query("SELECT * FROM patients; SELECT * FROM observations")

    def test_default_limit_applied(self):
        r = self.db.query("SELECT * FROM observations")
        # 5 行 < 默认 LIMIT 50，且未截断
        self.assertEqual(r["row_count"], 5)
        self.assertFalse(r["truncated"])

    def test_truncation(self):
        db2 = Database(self.path, max_rows=2)
        r = db2.query("SELECT * FROM observations")
        self.assertTrue(r["truncated"])
        self.assertEqual(r["row_count"], 2)

    def test_schema(self):
        s = self.db.schema()
        names = {t["name"] for t in s["tables"]}
        self.assertIn("patients", names)
        self.assertIn("observations", names)
        self.assertIn("terminology", names)

    def test_schema_columns(self):
        s = self.db.schema()
        obs = next(t for t in s["tables"] if t["name"] == "observations")
        cols = {c["name"] for c in obs["columns"]}
        self.assertIn("value_numeric", cols)


if __name__ == "__main__":
    unittest.main()
