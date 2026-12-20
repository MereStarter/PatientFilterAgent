"""Boundary cases for the separate synthetic Medicare claim-review rules."""
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_psa_claim_review.py"
spec = importlib.util.spec_from_file_location("psa_claim_review", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ClaimReviewRulesTest(unittest.TestCase):
    def case(self):
        return {
            "hcpcs_code": "G0103", "diagnosis_code": "Z12.5", "sex": "M",
            "birthdate": "1970-12-15", "service_date": "2026-12-15",
            "part_b_active": True, "order_provider_type": "MD",
            "order_documented": True, "orderer_manages_result": True,
            "service_performed": True, "prior_history_complete": True,
            "prior_covered_g0103_date": None,
        }

    def test_calendar_month_boundary(self):
        case = self.case()
        case["prior_covered_g0103_date"] = "2025-12-31"
        self.assertEqual(module.claim_status(case)["EXC-01"], "not_met")
        self.assertEqual(module.decision(module.claim_status(case)), "eligible")
        case["prior_covered_g0103_date"] = "2026-01-01"
        self.assertEqual(module.claim_status(case)["EXC-01"], "met")
        self.assertEqual(module.decision(module.claim_status(case)), "ineligible")

    def test_age_begins_day_after_50th_birthday(self):
        case = self.case()
        case["birthdate"] = "1976-12-15"
        self.assertEqual(module.claim_status(case)["INC-04"], "not_met")
        case["birthdate"] = "1976-12-14"
        self.assertEqual(module.claim_status(case)["INC-04"], "met")

    def test_missing_order_requires_review_even_with_other_denial(self):
        case = self.case()
        case["diagnosis_code"] = "Z00.00"
        case["order_documented"] = None
        self.assertEqual(module.decision(module.claim_status(case)), "pending_review")

    def test_missing_prior_history_requires_review(self):
        case = self.case()
        case["prior_history_complete"] = None
        self.assertEqual(module.claim_status(case)["EXC-01"], "insufficient")
        self.assertEqual(module.decision(module.claim_status(case)), "pending_review")


if __name__ == "__main__":
    unittest.main()
