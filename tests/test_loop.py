"""七步闭环 end-to-end 测试：用 P0 真值数据 + FakeLLM 验证 D 臂机制。

不调用真实 LLM；验证：拆分/落地/SQL/裁决/覆盖门/三态 + harness 指标。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from fake_llm import P0FakeLLM  # noqa: E402

from src.agent.llm import LLMError  # noqa: E402
from src.agent.loop import ArmConfig, build_plan, run_patient  # noqa: E402
from src.agent.protocol import load_protocol  # noqa: E402
from src.eval.harness import evaluate  # noqa: E402
from src.tools.db import Database  # noqa: E402
from src.tools.terminology import Terminology  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PROTO = ROOT / "protocols" / "PROTO-BP-001.json"
GT = ROOT / "data" / "ground_truth.json"
DB = ROOT / "data" / "ehr.sqlite"


@unittest.skipUnless(DB.is_file() and GT.is_file(), "P0 data not present")
class TestLoopP0(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.protocol = load_protocol(PROTO)
        cls.db = Database(str(DB))
        cls.term = Terminology(cls.db)
        cls.truth = json.loads(GT.read_text(encoding="utf-8"))
        cls.records = [r for r in cls.truth["records"]
                       if r["protocol_id"] == cls.protocol["protocol_id"]]
        cls.llm = P0FakeLLM()
        cls.plan = build_plan(cls.protocol, cls.db, cls.term, cls.llm)

    def test_plan_grounding(self):
        plans = {p.criterion.criterion_id: p for p in self.plan.plans}
        self.assertEqual(set(plans), {"INC-01", "INC-02", "EXC-01"})
        self.assertEqual(plans["INC-01"].intent.table, "patients")
        self.assertEqual([c for c, _ in plans["INC-02"].concept.codes], ["8480-6"])
        self.assertEqual(plans["EXC-01"].intent.aggregate, "latest")

    def test_all_p0_decisions(self):
        arm = ArmConfig(arm="D", use_gate=True)
        for rec in self.records:
            out = run_patient(rec["patient_id"], self.protocol["protocol_id"],
                              self.plan, self.db, self.llm, arm)
            expected = rec["true_decision"] if rec["evidence_sufficient"] else "pending_review"
            self.assertEqual(out["decision"], expected, rec["patient_id"])
            got_status = {c["criterion_id"]: c["status"] for c in out["criteria"]}
            self.assertEqual(got_status, rec["criteria"], rec["patient_id"])
            for c in out["criteria"]:
                self.assertTrue(c["coverage"]["exhaustive"], c["criterion_id"])

    def test_harness_metrics(self):
        arm = ArmConfig(arm="D", use_gate=True)
        with tempfile.TemporaryDirectory() as tmp:
            outp = Path(tmp) / "out.jsonl"
            with outp.open("w", encoding="utf-8") as f:
                for rec in self.records:
                    out = run_patient(rec["patient_id"], self.protocol["protocol_id"],
                                      self.plan, self.db, self.llm, arm)
                    f.write(json.dumps(out, ensure_ascii=False) + "\n")
            summary = evaluate(GT, outp, Path(tmp) / "results.csv")
        s = summary["D"]
        self.assertEqual(s["n"], 28)
        self.assertEqual(s["n_missing"], 2)
        self.assertEqual(s["n_eligible"], 25)
        self.assertEqual(s["unsupported_decision_rate"], 0.0)
        self.assertEqual(s["false_exclusion_rate"], 0.0)
        self.assertAlmostEqual(s["review_rate"], 2 / 28)

    def test_no_gate_arm_same_pipeline(self):
        arm = ArmConfig(arm="C", use_gate=False)
        rec = self.records[0]
        out = run_patient(rec["patient_id"], self.protocol["protocol_id"],
                          self.plan, self.db, self.llm, arm)
        self.assertEqual(out["arm"], "C")
        self.assertEqual(out["decision"], "pending_review")


if __name__ == "__main__":
    unittest.main()
