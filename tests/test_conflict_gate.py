"""Boundary checks using invented, non-cohort examples."""
import unittest

from src.agent.conflict_gate import _alternatives, _sources, apply_consistency
from src.agent.logic_eval import adjudicate_leaf
from src.agent.loop import CriterionPlan, LeafPlan
from src.agent.state import Concept, Coverage, Criterion, Evidence, Intent


def row(ref, quote, table="observations", value=None, day="2026-03-04", file="a.txt"):
    return Evidence("X", table, "", "", str(ref), date=day, value_numeric=value,
                    units="mmHg", extra={"quote": quote, "file": file, "line": ref})


def check_range(a, b, other=None):
    # Same quantity supplies both the lower and upper bound.
    rows = [row(1, "original", value=a), row(2, "same device reading", value=b)]
    if other:
        rows.append(other)
    concept, intent = Concept("X", "test", []), Intent("X", "observations")
    leaves = [LeafPlan(lid, "X", Criterion(lid, "inclusion", "observation", lid, predicate={
        "field": "value_numeric", "op": op, "value": threshold, "unit": "mmHg"}),
        intent, concept) for lid, op, threshold in [("L", ">=", 100), ("H", "<", 150)]]
    logic = {"op": "AND", "children": [{"leaf_id": "L"}, {"leaf_id": "H"}]}
    plan = CriterionPlan(Criterion("X", "inclusion", "observation", "range"), intent,
                         concept, "", logic, leaves)
    state = {"plans": [plan], "plan_leaves": {"X": ["L", "H"]}, "as_of": "2026-11-01",
             "leaf_by_id": {}, "adjud_map": {}, "coverage_map": {}, "evidence_map": {}}
    for leaf in leaves:
        lid = leaf.leaf_id
        state["leaf_by_id"][lid] = leaf
        state["coverage_map"][lid] = cov = Coverage(lid, True)
        state["evidence_map"][lid] = rows
        state["adjud_map"][lid] = adjudicate_leaf(leaf, rows, cov, state["as_of"])
    results, audit = apply_consistency(state, use_gate=True)
    return results["X"].status, len(audit["X"]["worlds"])


class ConflictGateTests(unittest.TestCase):
    def test_ordinary_repeats(self):
        for text in ("measured again", "not the same reading", "subsequent measurement"):
            self.assertFalse(list(_alternatives([row(1, "first", value=111), row(2, text, value=165)])))

    def test_no_unsafe_link(self):
        for other in (row(2, "same reading", value=111), row(2, "same reading", value=165, file="b.txt"),
                      row(2, "same reading", value=165, day="2026-03-05")):
            self.assertFalse(list(_alternatives([row(1, "first", value=111), other])))

    def test_material_conflict_and_order(self):
        self.assertEqual(check_range(100, 150), ("insufficient", 2))
        self.assertEqual(check_range(150, 100), ("insufficient", 2))

    def test_bounds_are_correlated(self):
        self.assertEqual(check_range(80, 175), ("not_met", 2))
        self.assertEqual(check_range(100, 145), ("met", 2))

    def test_later_independent_measurement(self):
        self.assertEqual(check_range(120, 178, row(3, "repeat", value=125, day="2026-04-01")), ("met", 2))

    def test_only_referenced_diagnosis_is_void(self):
        rows = [row(1, "Diagnosis, record ID B-45", "conditions"),
                row(2, "Independent diagnosis", "conditions"),
                row(3, "Signed amendment: entry B-45 was voided", "conditions", day="2026-03-06")]
        self.assertEqual(_sources(rows), {"1": "voided_by:3", "3": "correction_notice"})

    def test_retraction_guard(self):
        for text in ("Unsigned correction: diagnosis B-45 is void",
                     "Signed correction: diagnosis B-46 is void",
                     "Signed correction: diagnosis B-45 is not void"):
            self.assertNotIn("1", _sources([row(1, "Entry reference B-45", "conditions"),
                                            row(2, text, "conditions")]))

    def test_denial_is_not_an_order(self):
        rows = [row(1, "Patient denies taking medication", "medications"),
                row(2, "Rx started today", "medications"),
                row(3, "Patient denies prior use. Prescription issued today.", "medications")]
        self.assertEqual(_sources(rows), {"1": "patient_report_only"})
