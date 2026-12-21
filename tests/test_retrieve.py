"""retrieve 业务校验（validate_generated_sql）单元测试。"""
import unittest

from src.agent.retrieve import codes_in_sql, supplemental_sql, validate_generated_sql
from src.agent.state import Concept, Criterion, Intent


def _intent(aggregate, vf=None):
    return Intent(criterion_id="C", table="observations", aggregate=aggregate,
                  value_filter=vf)


class TestValidateGeneratedSql(unittest.TestCase):
    def test_latest_with_threshold_in_where_rejected(self):
        sql = ("SELECT observation_id, date, value_numeric FROM observations "
               "WHERE patient_id = :patient_id AND code IN ('8480-6') "
               "AND value_numeric >= 140 AND date BETWEEN '2025-01-01' AND '2025-12-31' "
               "ORDER BY date DESC, observation_id DESC LIMIT 1")
        err = validate_generated_sql(sql, _intent("latest", {"op": ">=", "value": 140}))
        self.assertIn("value_numeric", err)

    def test_latest_without_limit_rejected(self):
        sql = ("SELECT observation_id, date, value_numeric FROM observations "
               "WHERE patient_id = :patient_id AND code IN ('8480-6') "
               "ORDER BY date DESC, observation_id DESC")
        err = validate_generated_sql(sql, _intent("latest"))
        self.assertIn("LIMIT 1", err)

    def test_latest_good_sql_passes(self):
        sql = ("SELECT observation_id, date, value_numeric FROM observations "
               "WHERE patient_id = :patient_id AND code IN ('8480-6') "
               "AND value_numeric IS NOT NULL "
               "ORDER BY date DESC, observation_id DESC LIMIT 1")
        self.assertEqual(validate_generated_sql(sql, _intent("latest")), "")

    def test_any_with_threshold_passes(self):
        sql = ("SELECT observation_id, date, value_numeric FROM observations "
               "WHERE patient_id = :patient_id AND code IN ('4548-4') "
               "AND value_numeric < 7.5")
        self.assertEqual(validate_generated_sql(
            sql, _intent("any", {"op": "<", "value": 7.5})), "")

    def test_any_plain_passes(self):
        sql = "SELECT observation_id, date FROM observations WHERE patient_id = :patient_id"
        self.assertEqual(validate_generated_sql(sql, _intent("any")), "")

    def test_supplemental_latest_preserves_latest_measurement(self):
        intent = _intent("latest", {"op": ">=", "value": 140})
        intent.numeric_only = True
        intent.units = "mm[Hg]"
        sql = supplemental_sql(intent, [("8480-6", "LOINC")])
        self.assertIn("code IN ('8480-6')", sql)
        self.assertNotIn("value_numeric >= 140", sql)
        self.assertIn("ORDER BY date DESC, observation_id DESC LIMIT 1", sql)


class TestQuerySpecValidation(unittest.TestCase):
    """结构化查询规格的负例测试（brief P1）。"""

    def test_missing_patient_filter_rejected(self):
        sql = "SELECT observation_id FROM observations WHERE code IN ('8480-6')"
        err = validate_generated_sql(sql, _intent("any"))
        self.assertIn("patient_id", err)

    def test_cross_patient_join_rejected(self):
        sql = ("SELECT o.observation_id FROM patients p JOIN observations o "
               "ON o.code = p.patient_id WHERE p.patient_id = :patient_id")
        err = validate_generated_sql(sql, _intent("any"))
        self.assertIn("JOIN", err)

    def test_join_with_patient_key_allowed(self):
        sql = ("SELECT o.observation_id FROM patients p JOIN observations o "
               "ON o.patient_id = p.patient_id WHERE p.patient_id = :patient_id")
        self.assertEqual(validate_generated_sql(sql, _intent("any")), "")

    def test_missing_time_window_rejected(self):
        c = Criterion("C", "inclusion", "observation", "近期血压",
                      time_window={"start": "2023-12-15", "end": "2026-12-15"})
        sql = "SELECT observation_id FROM observations WHERE patient_id = :patient_id"
        err = validate_generated_sql(sql, _intent("any"), c)
        self.assertIn("时间窗", err)

    def test_present_time_window_allowed(self):
        c = Criterion("C", "inclusion", "observation", "近期血压",
                      time_window={"start": "2023-12-15", "end": "2026-12-15"})
        sql = ("SELECT observation_id FROM observations WHERE patient_id = :patient_id "
               "AND date BETWEEN '2023-12-15' AND '2026-12-15'")
        self.assertEqual(validate_generated_sql(sql, _intent("any"), c), "")

    def test_missing_units_rejected(self):
        c = Criterion("C", "inclusion", "observation", "收缩压",
                      predicate={"field": "value_numeric", "op": ">=", "value": 90, "unit": "mm[Hg]"})
        intent = _intent("latest")
        intent.units = "mm[Hg]"
        sql = ("SELECT observation_id FROM observations WHERE patient_id = :patient_id "
               "ORDER BY date DESC, observation_id DESC LIMIT 1")
        err = validate_generated_sql(sql, intent, c)
        self.assertIn("单位", err)

    def test_units_present_allowed(self):
        c = Criterion("C", "inclusion", "observation", "收缩压",
                      predicate={"field": "value_numeric", "op": ">=", "value": 90, "unit": "mm[Hg]"})
        intent = _intent("latest")
        intent.units = "mm[Hg]"
        sql = ("SELECT observation_id FROM observations WHERE patient_id = :patient_id "
               "AND units = 'mm[Hg]' ORDER BY date DESC, observation_id DESC LIMIT 1")
        self.assertEqual(validate_generated_sql(sql, intent, c), "")


class TestCodesInSql(unittest.TestCase):
    def _concept(self):
        return Concept("C", "bp", [("8480-6", "LOINC")])

    def test_code_only_as_inert_text_is_not_counted(self):
        sql = ("SELECT '8480-6' AS label, observation_id FROM observations "
               "WHERE patient_id = :patient_id")
        self.assertEqual(codes_in_sql(sql, self._concept()), set())

    def test_code_in_in_filter_is_counted(self):
        sql = "SELECT observation_id FROM observations WHERE patient_id = :patient_id AND code IN ('8480-6')"
        self.assertEqual(codes_in_sql(sql, self._concept()), {("8480-6", "LOINC")})

    def test_code_equality_filter_is_counted(self):
        sql = "SELECT observation_id FROM observations WHERE patient_id = :patient_id AND code = '8480-6'"
        self.assertEqual(codes_in_sql(sql, self._concept()), {("8480-6", "LOINC")})


if __name__ == "__main__":
    unittest.main()
