"""确定性数值裁决器验收测试（AGENT_IMPROVEMENT_BRIEF P0 验收用例）。"""
import unittest

from src.agent.deterministic import deterministic_adjudicate
from src.agent.state import Concept, Coverage, Criterion, Evidence, Intent

AS_OF = "2026-12-15"


def ev(value, date="2026-06-01", obs_id=1, units="mm[Hg]", code="8480-6", **extra):
    ex = {"observation_id": obs_id, "date": date, "value_numeric": value,
          "units": units, "code": code}
    ex.update(extra)
    return Evidence(
        criterion_id="C", table="observations", description="", query="",
        row_ref=f"observations.observation_id={obs_id}", code=code,
        code_system="LOINC", value=str(value), value_numeric=value,
        units=units, date=date, extra=ex,
    )


def two_crit(cid="C", op=">=", value=130, unit="mm[Hg]", field="last_two_mean"):
    return Criterion(cid, "inclusion", "observation", "最近两次收缩压平均值",
                     time_window={"start": "2023-12-15", "end": AS_OF},
                     predicate={"field": field, "op": op, "value": value, "unit": unit})


def intent(aggregate="all", units="mm[Hg]"):
    return Intent("C", "observations", units=units, aggregate=aggregate)


def concept(codes=(("8480-6", "LOINC"),)):
    return Concept("C", "bp", list(codes))


def cov(exhaustive=True, codes_search=("8480-6",)):
    return Coverage("C", exhaustive,
                    codes_searched={(c, "LOINC") for c in codes_search},
                    tables_queried={"observations"})


class TestLastTwoMean(unittest.TestCase):
    def _status(self, values, **kw):
        evs = [ev(v, obs_id=i + 1, **kw) for i, v in enumerate(values)]
        a = deterministic_adjudicate(two_crit(), intent(), concept(), evs, cov())
        self.assertIsNotNone(a)
        return a

    def test_133_129_mean_131_met(self):
        a = self._status([133, 129])
        self.assertEqual(a.status, "met")
        self.assertIn("131", a.reason)

    def test_131_129_mean_130_boundary_met(self):
        a = self._status([131, 129])
        self.assertEqual(a.status, "met")
        self.assertIn("130", a.reason)

    def test_129_130_mean_129_5_not_met(self):
        a = self._status([129, 130])
        self.assertEqual(a.status, "not_met")
        self.assertIn("129.5", a.reason)

    def test_same_day_order_by_observation_id(self):
        # 同日：id=2 是较新记录（130），id=1 是较早（134）→ 平均 132 -> met
        evs = [ev(134, date="2026-06-01", obs_id=1), ev(130, date="2026-06-01", obs_id=2)]
        a = deterministic_adjudicate(two_crit(), intent(), concept(), evs, cov())
        self.assertEqual(a.status, "met")
        self.assertIn("id=2", a.reason)
        self.assertIn("id=1", a.reason)

    def test_same_day_order_reversed_input_order(self):
        # 输入顺序颠倒也必须按 id 取最新两条
        evs = [ev(130, date="2026-06-01", obs_id=2), ev(134, date="2026-06-01", obs_id=1)]
        a = deterministic_adjudicate(two_crit(), intent(), concept(), evs, cov())
        self.assertEqual(a.status, "met")

    def test_out_of_window_high_value_ignored(self):
        evs = [
            ev(200, date="2026-12-20", obs_id=9),   # 窗外（end 之后）
            ev(200, date="2023-01-01", obs_id=8),   # 窗外（start 之前）
            ev(129, date="2026-05-01", obs_id=3),
            ev(130, date="2026-04-01", obs_id=2),
        ]
        a = deterministic_adjudicate(two_crit(), intent(), concept(), evs, cov())
        self.assertEqual(a.status, "not_met")  # 129+130 /2 = 129.5

    def test_no_prefilter_by_threshold(self):
        # 130+150/2=140; 若先按 >=130 过滤会剩一条→错判 not_met；这里应 met
        a = self._status([150, 110])
        self.assertEqual(a.status, "met")

    def test_single_measurement_not_met(self):
        a = self._status([140])
        self.assertEqual(a.status, "not_met")
        self.assertIn("1", a.reason)

    def test_no_evidence_insufficient(self):
        a = deterministic_adjudicate(two_crit(), intent(), concept(), [], cov())
        self.assertEqual(a.status, "insufficient")

    def test_no_evidence_not_exhaustive_returns_none(self):
        a = deterministic_adjudicate(two_crit(), intent(), concept(), [], cov(False))
        self.assertIsNone(a)

    def test_wrong_unit_ignored_and_insufficient(self):
        evs = [ev(133, units="kPa", obs_id=1), ev(129, units="kPa", obs_id=2)]
        a = deterministic_adjudicate(two_crit(), intent(), concept(), evs, cov())
        self.assertEqual(a.status, "insufficient")

    def test_non_numeric_ignored(self):
        e1 = ev(133, obs_id=1)
        e2 = ev(None, obs_id=2)  # value_numeric None
        e2.value_numeric = None
        a = deterministic_adjudicate(two_crit(), intent(), concept(), [e1, e2], cov())
        self.assertEqual(a.status, "not_met")  # 仅 1 条有效测量


class TestLatestVsPrevious(unittest.TestCase):
    def test_latest_ge_previous(self):
        c = two_crit(field="latest_vs_previous", value=0, op=">=")
        evs = [ev(31, date="2026-06-01", obs_id=2), ev(30, date="2026-05-01", obs_id=1)]
        a = deterministic_adjudicate(c, intent(), concept(), evs, cov())
        self.assertEqual(a.status, "met")

    def test_latest_below_previous(self):
        c = two_crit(field="latest_vs_previous", value=0, op=">=")
        evs = [ev(30, date="2026-06-01", obs_id=2), ev(31, date="2026-05-01", obs_id=1)]
        a = deterministic_adjudicate(c, intent(), concept(), evs, cov())
        self.assertEqual(a.status, "not_met")


class TestLatestNumeric(unittest.TestCase):
    def _crit(self, op=">=", value=140):
        return Criterion("C", "exclusion", "observation", "最新收缩压",
                         time_window={"start": "2023-12-15", "end": AS_OF},
                         predicate={"field": "value_numeric", "op": op,
                                    "value": value, "unit": "mm[Hg]"})

    def test_latest_value_met(self):
        evs = [ev(150, date="2026-05-01", obs_id=1), ev(140, date="2026-06-01", obs_id=2)]
        a = deterministic_adjudicate(self._crit(), intent("latest"), concept(), evs, cov())
        self.assertEqual(a.status, "met")
        self.assertIn("140", a.reason)

    def test_latest_value_not_met(self):
        evs = [ev(139.9, date="2026-06-01", obs_id=2)]
        a = deterministic_adjudicate(self._crit(), intent("latest"), concept(), evs, cov())
        self.assertEqual(a.status, "not_met")

    def test_unit_mismatch_does_not_count(self):
        evs = [ev(160, units="kPa")]
        a = deterministic_adjudicate(self._crit(), intent("latest"), concept(), evs, cov())
        self.assertEqual(a.status, "insufficient")

    def test_no_evidence_exhaustive_insufficient(self):
        a = deterministic_adjudicate(self._crit(), intent("latest"), concept(), [], cov())
        self.assertEqual(a.status, "insufficient")


class TestAge(unittest.TestCase):
    def _crit(self, text="截至 2026-12-15 年龄至少 18 岁"):
        return Criterion("C", "inclusion", "demographic", text,
                         predicate={"field": "age", "op": ">=", "value": 18, "unit": "year"})

    def _patient_ev(self, birthdate, deathdate=None):
        return Evidence("C", "patients", "", "", "patients.patient_id=p",
                        extra={"birthdate": birthdate, "deathdate": deathdate})

    def test_age_boundary_met(self):
        c = self._crit()
        a = deterministic_adjudicate(c, Intent("C", "patients"), Concept("C", "", []),
                                     [self._patient_ev("2008-12-15")], cov())
        self.assertEqual(a.status, "met")
        self.assertIn("18", a.reason)

    def test_age_days_before_birthday_not_met(self):
        c = self._crit()
        a = deterministic_adjudicate(c, Intent("C", "patients"), Concept("C", "", []),
                                     [self._patient_ev("2008-12-16")], cov())
        self.assertEqual(a.status, "not_met")

    def test_age_and_alive(self):
        c = self._crit("截至 2026-12-15 年龄至少 18 岁且仍存活")
        a = deterministic_adjudicate(c, Intent("C", "patients"), Concept("C", "", []),
                                     [self._patient_ev("1970-01-01", "2025-01-01")], cov())
        self.assertEqual(a.status, "not_met")
        a2 = deterministic_adjudicate(c, Intent("C", "patients"), Concept("C", "", []),
                                      [self._patient_ev("1970-01-01", None)], cov())
        self.assertEqual(a2.status, "met")


class TestMisc(unittest.TestCase):
    def test_encounter_class(self):
        c = Criterion("C", "exclusion", "temporal", "有急诊", time_window={"start": "2024-12-15", "end": AS_OF},
                      predicate={"field": "encounter_class", "op": "=", "value": "emergency"})
        intent_ = Intent("C", "encounters")
        e = Evidence("C", "encounters", "", "", "encounters.encounter_id=e1",
                     date="2025-01-01", extra={"encounter_class": "emergency"})
        a = deterministic_adjudicate(c, intent_, Concept("C", "", []), [e], cov())
        self.assertEqual(a.status, "met")
        a2 = deterministic_adjudicate(c, intent_, Concept("C", "", []), [], cov())
        self.assertEqual(a2.status, "not_met")

    def test_latest_text_value(self):
        c = Criterion("C", "inclusion", "observation", "主要保险为 Medicare",
                      time_window={"start": "2023-12-15", "end": AS_OF},
                      predicate={"field": "value", "op": "=", "value": "Medicare"})
        intent_ = Intent("C", "observations", aggregate="latest")
        e = Evidence("C", "observations", "", "", "observations.observation_id=5",
                     date="2026-01-01", value="Medicare", extra={"observation_id": 5, "value": "Medicare"})
        a = deterministic_adjudicate(c, intent_, Concept("C", "", [("76437-3", "LOINC")]), [e], cov())
        self.assertEqual(a.status, "met")


if __name__ == "__main__":
    unittest.main()
