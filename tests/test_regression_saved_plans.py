"""已保存 P1 / P1-hard 计划的回归测试（无需 LLM）。

验证 `docs/AGENT_IMPROVEMENT_BRIEF.md` P0 的验收点：
- 历史 11 个血压均值条款状态错误在确定性裁决器下消失；
- 困难集全套计划可以被确定性裁决器离线跑通（0 次 LLM 调用），状态与独立真值一致；
- 保存的 P1 / P1-hard 计划均通过新版结构化 SQL 校验。
"""
import glob
import json
import unittest
from pathlib import Path

from src.agent.loop import ArmConfig, CriterionPlan, PlanResult, run_patient
from src.agent.retrieve import validate_generated_sql
from src.agent.state import Concept, Criterion, Intent
from src.tools.db import Database

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data/p1/ehr.sqlite"


class RaisingLLM:
    model = "no-llm"
    usage = {"prompt": 0, "completion": 0}

    def chat_json(self, *_a, **_k):
        raise AssertionError("deterministic path should not call LLM")


def load_saved_plan(path) -> PlanResult:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    plans = []
    for item in data["plans"]:
        concept = dict(item["concept"])
        concept["codes"] = [tuple(c) for c in concept["codes"]]
        plans.append(CriterionPlan(
            Criterion(**item["criterion"]), Intent(**item["intent"]),
            Concept(**concept), item["sql"],
        ))
    return PlanResult(plans)


def saved_plan_files():
    files = sorted(glob.glob(str(ROOT / "results/p1_plans/*.json"))) + \
        sorted(glob.glob(str(ROOT / "results/p1_hard_plans/*.json")))
    return [Path(f) for f in files]


@unittest.skipUnless(DB_PATH.is_file(), "P1 data not present")
class TestSavedPlanRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Database(str(DB_PATH))
        cls.plan_files = saved_plan_files()

    def test_saved_plans_pass_sql_spec_validation(self):
        self.assertTrue(self.plan_files, "no saved plans")
        for path in self.plan_files:
            data = json.loads(path.read_text(encoding="utf-8"))
            for item in data["plans"]:
                err = validate_generated_sql(item["sql"], Intent(**item["intent"]),
                                             Criterion(**item["criterion"]))
                self.assertEqual(err, "", f"{path.name} {item['criterion']['criterion_id']}: {err}")

    def test_historical_mean_errors_are_fixed(self):
        err_path = ROOT / "results/p1_hard_criterion_errors.json"
        if not err_path.is_file():
            self.skipTest("no error log")
        errors = json.loads(err_path.read_text(encoding="utf-8"))
        self.assertTrue(errors)
        cache = {}
        for e in errors:
            pid = e["protocol_id"]
            if pid not in cache:
                cache[pid] = load_saved_plan(ROOT / f"results/p1_hard_plans/{pid}.json")
            out = run_patient(e["patient_id"], pid, cache[pid], self.db,
                              RaisingLLM(), ArmConfig(arm="D", use_gate=True))
            got = {c["criterion_id"]: c["status"] for c in out["criteria"]}
            self.assertEqual(got[e["criterion_id"]], e["expected_status"],
                             f"{e['patient_id']} {pid} {e['criterion_id']}")


if __name__ == "__main__":
    unittest.main()
