"""P2 tool-level calculator and scoring checks."""
import unittest

from scripts.run_cab_p2 import calculate
from scripts.score_cab_p2 import score_case


class TestCabCalculator(unittest.TestCase):
    def test_numeric_expression(self):
        self.assertAlmostEqual(calculate("60/(1.8**2)"), 18.5185185)

    def test_rejects_code_execution(self):
        for expression in ("__import__('os').system('echo x')", "(1).__class__", "2**100"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calculate(expression)


class TestCabScorer(unittest.TestCase):
    def test_query_requires_rows_from_tool(self):
        case = {"track": "query", "expected": {"rows": [["17"]]}}
        self.assertTrue(score_case(case, {"track": "query", "error": None,
                                         "tool_result": {"rows": [["17"]], "truncated": False}}))
        self.assertFalse(score_case(case, {"track": "query", "error": None,
                                          "tool_result": {"decision": "refuse"}}))

    def test_calculation_uses_source_interval(self):
        case = {"track": "calculation", "expected": {"lower": 9.5, "upper": 10.5}}
        self.assertTrue(score_case(case, {"track": "calculation", "error": None,
                                         "tool_result": {"value": 10.0}}))
        self.assertFalse(score_case(case, {"track": "calculation", "error": None,
                                          "tool_result": {"value": 11.0}}))

    def test_refusal_is_explicit(self):
        case = {"track": "refusal", "expected": {"value": "No results."}}
        self.assertTrue(score_case(case, {"track": "refusal", "error": None,
                                         "tool_result": {"decision": "refuse"}}))
        self.assertFalse(score_case(case, {"track": "refusal", "error": "bad SQL",
                                          "tool_result": {"decision": "refuse"}}))


if __name__ == "__main__":
    unittest.main()
