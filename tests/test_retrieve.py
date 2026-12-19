"""retrieve 业务校验（validate_generated_sql）单元测试。"""
import unittest

from src.agent.retrieve import validate_generated_sql
from src.agent.state import Intent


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


if __name__ == "__main__":
    unittest.main()
