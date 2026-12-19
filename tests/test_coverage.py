"""覆盖门（coverage）单元测试：纯规则、零 LLM。"""
import unittest

from src.agent.coverage import (
    build_coverage, compute_decision, gate_ok, missing_docs,
)
from src.agent.state import Adjudication, Concept, Criterion, Intent


def _crit(kind="inclusion", category="observation", cid="C1", text="x"):
    return Criterion(criterion_id=cid, kind=kind, category=category, text=text)


def _intent(table="observations"):
    return Intent(criterion_id="C1", table=table)


def _concept(codes=(("8480-6", "LOINC"),)):
    return Concept(criterion_id="C1", term="sbp", codes=list(codes))


class TestCoverage(unittest.TestCase):
    def test_exhaustive_when_all_codes_and_tables(self):
        c = build_coverage(
            _crit(), _intent(), _concept(),
            tables_queried={"observations"},
            codes_searched={("8480-6", "LOINC")},
        )
        self.assertTrue(c.exhaustive)
        self.assertEqual(c.to_output()["codes_searched"], ["8480-6"])

    def test_not_exhaustive_when_code_missing(self):
        c = build_coverage(
            _crit(), _intent(), _concept(),
            tables_queried={"observations"}, codes_searched=set(),
        )
        self.assertFalse(c.exhaustive)
        self.assertIn("未查编码", c.gap_note)

    def test_not_exhaustive_when_table_missing(self):
        c = build_coverage(
            _crit(), _intent(), _concept(),
            tables_queried=set(), codes_searched={("8480-6", "LOINC")},
        )
        self.assertFalse(c.exhaustive)
        self.assertIn("未查表", c.gap_note)

    def test_no_codes_demographic(self):
        c = build_coverage(
            _crit(category="demographic"), _intent("patients"), _concept(codes=()),
            tables_queried={"patients"}, codes_searched=set(),
        )
        self.assertTrue(c.exhaustive)

    def test_gate_blocks_negative_without_exhaustive(self):
        c = build_coverage(
            _crit(), _intent(), _concept(),
            tables_queried={"observations"}, codes_searched=set(),
        )
        self.assertFalse(gate_ok("not_met", c))
        self.assertFalse(gate_ok("expired", c))
        self.assertFalse(gate_ok("insufficient", c))
        self.assertTrue(gate_ok("met", c))  # 正面结论不要求穷尽

    def test_gate_ok_with_exhaustive(self):
        c = build_coverage(
            _crit(), _intent(), _concept(),
            tables_queried={"observations"}, codes_searched={("8480-6", "LOINC")},
        )
        for st in ("met", "not_met", "expired", "insufficient"):
            self.assertTrue(gate_ok(st, c))


class TestDecisionRule(unittest.TestCase):
    def _run(self, crits, adjs):
        return compute_decision(crits, adjs)

    def test_all_met_inclusion(self):
        c = [_crit()]
        a = [Adjudication("C1", "met", "")]
        self.assertEqual(self._run(c, a), "eligible")

    def test_inclusion_not_met(self):
        c = [_crit()]
        a = [Adjudication("C1", "not_met", "")]
        self.assertEqual(self._run(c, a), "ineligible")

    def test_inclusion_expired(self):
        c = [_crit()]
        a = [Adjudication("C1", "expired", "")]
        self.assertEqual(self._run(c, a), "ineligible")

    def test_insufficient_becomes_pending(self):
        c = [_crit()]
        a = [Adjudication("C1", "insufficient", "")]
        self.assertEqual(self._run(c, a), "pending_review")

    def test_exclusion_met_ineligible(self):
        c = [_crit(kind="exclusion")]
        a = [Adjudication("C1", "met", "")]
        self.assertEqual(self._run(c, a), "ineligible")

    def test_exclusion_not_met_not_triggered(self):
        c = [_crit(kind="exclusion")]
        a = [Adjudication("C1", "not_met", "")]
        self.assertEqual(self._run(c, a), "eligible")

    def test_exclusion_expired_does_not_trigger(self):
        c = [_crit(kind="exclusion")]
        a = [Adjudication("C1", "expired", "")]
        self.assertEqual(self._run(c, a), "eligible")

    def test_pending_overrides_ineligible(self):
        c = [_crit(cid="INC-1"), _crit(cid="EXC-1", kind="exclusion")]
        a = [Adjudication("INC-1", "not_met", ""),
             Adjudication("EXC-1", "insufficient", "")]
        self.assertEqual(self._run(c, a), "pending_review")

    def test_missing_docs_lists_insufficient(self):
        c = [_crit(), _crit(cid="C2")]
        a = [Adjudication("C1", "met", ""), Adjudication("C2", "insufficient", "")]
        docs = missing_docs(c, a)
        self.assertEqual(len(docs), 1)
        self.assertIn("C2", docs[0])


if __name__ == "__main__":
    unittest.main()
