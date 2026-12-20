"""S 臂（固定 SQL 基线）在 P0 28 例上的验证。"""
import json
import tempfile
import unittest
from pathlib import Path

from src.agent.fixed_sql import run_proto_bp_001
from src.eval.harness import evaluate
from src.tools.db import Database

ROOT = Path(__file__).resolve().parents[1]
GT = ROOT / "data" / "ground_truth.json"
DB = ROOT / "data" / "ehr.sqlite"


@unittest.skipUnless(DB.is_file() and GT.is_file(), "P0 data not present")
class TestFixedSqlP0(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Database(str(DB))
        cls.records = json.loads(GT.read_text(encoding="utf-8"))["records"]

    def test_all_decisions(self):
        for rec in self.records:
            out = run_proto_bp_001(rec["patient_id"], self.db)
            expected = rec["true_decision"] if rec["evidence_sufficient"] else "pending_review"
            self.assertEqual(out["decision"], expected, rec["patient_id"])
            got = {c["criterion_id"]: c["status"] for c in out["criteria"]}
            self.assertEqual(got, rec["criteria"], rec["patient_id"])

    def test_harness_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            outp = Path(tmp) / "out.jsonl"
            with outp.open("w", encoding="utf-8") as f:
                for rec in self.records:
                    out = run_proto_bp_001(rec["patient_id"], self.db)
                    f.write(json.dumps(out, ensure_ascii=False) + "\n")
            s = evaluate(GT, outp, Path(tmp) / "results.csv")["S"]
        self.assertEqual(s["n"], 28)
        self.assertEqual(s["unsupported_decision_rate"], 0.0)
        self.assertEqual(s["false_exclusion_rate"], 0.0)
        self.assertAlmostEqual(s["review_rate"], 2 / 28)


if __name__ == "__main__":
    unittest.main()
