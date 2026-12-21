"""Regressions found on the P1 hard development split."""
import unittest

from src.agent.decompose import decompose_criterion
from src.agent.loop import CriterionPlan, _adjudicate_one
from src.agent.retrieve import validate_generated_sql
from src.agent.state import Concept, Coverage, Criterion, Evidence, Intent


class StubLLM:
    def chat_json(self, *_args, **_kwargs):
        return {"table": "encounters", "search_terms": ["emergency"],
                "code_system": "SNOMED-CT", "aggregate": "any"}


class HardSemanticsTest(unittest.TestCase):
    def test_encounter_class_is_literal_not_terminology(self):
        c = Criterion("EXC-01", "exclusion", "temporal", "有急诊就诊",
                      predicate={"field": "encounter_class", "op": "=", "value": "emergency"})
        intent = decompose_criterion(c, {"criteria": []}, StubLLM())
        self.assertEqual(intent.search_terms, [])
        self.assertIsNone(intent.code_system)
        plan = CriterionPlan(c, intent, Concept(c.criterion_id, "", []), "")
        cov = Coverage(c.criterion_id, True, tables_queried={"encounters"})
        self.assertEqual(_adjudicate_one(plan, [], cov, None, "patient", None).status, "not_met")

    def test_one_measurement_fails_two_measurement_requirement(self):
        c = Criterion("INC-02", "inclusion", "observation", "最近两次收缩压平均值至少 130",
                      predicate={"field": "last_two_mean", "op": ">=", "value": 130})
        intent = Intent(c.criterion_id, "observations", aggregate="all")
        plan = CriterionPlan(c, intent, Concept(c.criterion_id, "BP", [("8480-6", "LOINC")]), "")
        cov = Coverage(c.criterion_id, True, codes_searched={("8480-6", "LOINC")}, tables_queried={"observations"})
        ev = Evidence(c.criterion_id, "observations", "BP", "", "observations.observation_id=1", value_numeric=140)
        self.assertEqual(_adjudicate_one(plan, [ev], cov, None, "patient", None).status, "not_met")

    def test_two_measurement_sql_must_preserve_latest_two_raw_rows(self):
        c = Criterion("INC-02", "inclusion", "observation", "最近两次收缩压平均值至少 130",
                      predicate={"field": "last_two_mean", "op": ">=", "value": 130})
        intent = Intent(c.criterion_id, "observations", aggregate="all")
        good = ("SELECT observation_id, date, value_numeric FROM observations "
                "WHERE patient_id=:patient_id AND code IN ('8480-6') "
                "ORDER BY date DESC, observation_id DESC LIMIT 2")
        self.assertEqual(validate_generated_sql(good, intent, c), "")
        self.assertIn("LIMIT 2", validate_generated_sql(good.replace("LIMIT 2", "LIMIT 1"), intent, c))
        self.assertIn("阈值", validate_generated_sql(good.replace("ORDER BY", "AND value_numeric >= 130 ORDER BY"), intent, c))


if __name__ == "__main__":
    unittest.main()
