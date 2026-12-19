"""sql_guard 单元测试。"""
import unittest

from src.tools.sql_guard import SqlGuardError, validate, ensure_limit


class TestValidate(unittest.TestCase):
    def test_select_ok(self):
        self.assertEqual(validate("SELECT * FROM patients"), "SELECT * FROM patients")

    def test_pragma_table_info_ok(self):
        self.assertEqual(validate("PRAGMA table_info(patients)"), "PRAGMA table_info(patients)")

    def test_case_insensitive(self):
        self.assertEqual(validate("select patient_id from patients"), "select patient_id from patients")

    def test_reject_insert(self):
        with self.assertRaises(SqlGuardError):
            validate("INSERT INTO patients (patient_id) VALUES ('x')")

    def test_reject_update(self):
        with self.assertRaises(SqlGuardError):
            validate("UPDATE patients SET gender='F'")

    def test_reject_drop(self):
        with self.assertRaises(SqlGuardError):
            validate("DROP TABLE patients")

    def test_reject_multi_statement(self):
        with self.assertRaises(SqlGuardError):
            validate("SELECT * FROM patients; DROP TABLE patients")

    def test_reject_empty(self):
        with self.assertRaises(SqlGuardError):
            validate("")

    def test_reject_comment_only(self):
        with self.assertRaises(SqlGuardError):
            validate("-- just a comment")


class TestEnsureLimit(unittest.TestCase):
    def test_appends(self):
        self.assertEqual(
            ensure_limit("SELECT * FROM patients"), "SELECT * FROM patients LIMIT 50"
        )

    def test_keeps_existing(self):
        self.assertEqual(
            ensure_limit("SELECT * FROM patients LIMIT 10"), "SELECT * FROM patients LIMIT 10"
        )

    def test_keeps_offset(self):
        self.assertEqual(
            ensure_limit("SELECT * FROM patients LIMIT 10 OFFSET 5"),
            "SELECT * FROM patients LIMIT 10 OFFSET 5",
        )

    def test_custom_default(self):
        self.assertEqual(ensure_limit("SELECT 1", default=7), "SELECT 1 LIMIT 7")

    def test_pragma_untouched(self):
        self.assertEqual(ensure_limit("PRAGMA table_info(x)"), "PRAGMA table_info(x)")


if __name__ == "__main__":
    unittest.main()
