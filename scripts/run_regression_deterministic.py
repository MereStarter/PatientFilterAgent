"""离线回归：用已保存的 P1 / P1-hard 查询计划验证新版确定性裁决器（不调用 LLM）。

- 输入：`results/p1_plans/*.json`、`results/p1_hard_plans/*.json`（冻结的查询计划）
        `data/p1/ehr.sqlite`（可见库）、`data/p1`、`data/p1_hard` 的 test split 真值
- 对 P1 剩余的「主要保险调查回答为 Medicare」条款（无结构化 predicate）用一个离线 stub
  仅按证据文本判定（正式运行仍应由 LLM 解析该非结构化条款）。
- 输出新文件，不改写历史结果：
    results/regression_p1_D_test.jsonl
    results/regression_p1_hard_D_test.jsonl
    results/summary_regression_deterministic.json
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.agent.loop import ArmConfig, CriterionPlan, PlanResult, run_patient  # noqa: E402
from src.agent.state import Concept, Criterion, Intent  # noqa: E402
from src.eval.harness import evaluate  # noqa: E402
from src.tools.db import Database  # noqa: E402


class FallbackLLM:
    """仅在确定性裁决器返回 None 时被调用（当前只应发生在保险调查文本条款）。"""
    model = "deterministic-regression-stub"
    usage = {"prompt": 0, "completion": 0}

    def __init__(self) -> None:
        self.calls = 0

    def chat_json(self, messages, **_kw):
        self.calls += 1
        text = messages[-1]["content"]
        if "回答为" in text and "Medicare" in text:
            ev_part = text.split("【检索到的证据", 1)[-1]
            if "共 0 条" in ev_part.splitlines()[0]:
                return {"status": "insufficient", "reason": "stub: no evidence"}
            before_status = ev_part.split("【status", 1)[0]
            return {"status": "met" if '"Medicare"' in before_status else "not_met",
                    "reason": "stub: survey value"}
        raise RuntimeError(f"unexpected non-deterministic adjudication: {text[:120]}")


def load_saved_plan(path: Path) -> PlanResult:
    data = json.loads(path.read_text(encoding="utf-8"))
    plans = []
    for item in data["plans"]:
        concept = dict(item["concept"])
        concept["codes"] = [tuple(c) for c in concept["codes"]]
        plans.append(CriterionPlan(
            Criterion(**item["criterion"]), Intent(**item["intent"]),
            Concept(**concept), item["sql"],
        ))
    return PlanResult(plans)


def main() -> int:
    # 1) P1-hard：应 0 次 LLM 调用
    hard_llm = FallbackLLM()
    hard_truth = json.loads((ROOT / "data/p1_hard/ground_truth.json").read_text(encoding="utf-8"))
    hard_cohort = json.loads((ROOT / "data/p1_hard/cohort.json").read_text(encoding="utf-8"))
    test_ids = set(hard_cohort["test"])
    hard_records = [r for r in hard_truth["records"] if r["patient_id"] in test_ids]
    plan_dir = ROOT / "results/p1_hard_plans"
    hard_rows = []
    db = Database(str(ROOT / "data/p1/ehr.sqlite"))
    for path in sorted(plan_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        plan = load_saved_plan(path)
        for rec in hard_records:
            if rec["protocol_id"] != data["protocol_id"]:
                continue
            hard_rows.append(run_patient(rec["patient_id"], data["protocol_id"], plan,
                                         db, hard_llm, ArmConfig(arm="D", use_gate=True)))
    (ROOT / "results/regression_p1_hard_D_test.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in hard_rows), encoding="utf-8")

    # 2) P1：只有保险调查文本条款会调用 FallbackLLM
    p1_cohort = json.loads((ROOT / "data/p1/cohort.json").read_text(encoding="utf-8"))
    p1_truth_all = json.loads((ROOT / "data/p1/ground_truth.json").read_text(encoding="utf-8"))
    p1_test_ids = set(p1_cohort["test"])
    p1_records = [r for r in p1_truth_all["records"] if r["patient_id"] in p1_test_ids]
    p1_llm = FallbackLLM()
    p1_rows = []
    for path in sorted((ROOT / "results/p1_plans").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        plan = load_saved_plan(path)
        for rec in p1_records:
            if rec["protocol_id"] != data["protocol_id"]:
                continue
            p1_rows.append(run_patient(rec["patient_id"], data["protocol_id"], plan,
                                       db, p1_llm, ArmConfig(arm="D", use_gate=True)))
    (ROOT / "results/regression_p1_D_test.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in p1_rows), encoding="utf-8")

    # 3) 指标 + 条款状态差异（用 harness 评估新结果）
    def metrics(records, rows, name):
        truth = {"version": "regression", "records": records}
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "truth.json"
            tp.write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
            outp = Path(tmp) / "out.jsonl"
            outp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            m = evaluate(tp, outp, Path(tmp) / "results.csv")
        oracle = {(r["patient_id"], r["protocol_id"]): r for r in records}
        crit_err = 0
        for r in rows:
            o = oracle[(r["patient_id"], r["protocol_id"])]
            if {c["criterion_id"]: c["status"] for c in r["criteria"]} != o["criteria"]:
                crit_err += 1
        backtracks = 0
        for r in rows:
            for s in r.get("trace", {}).get("steps", []):
                if s.get("name") == "coverage" and "回退 0 轮" not in s.get("summary", ""):
                    backtracks += 1
        return {"metrics": m.get("D", {}), "criterion_mismatch_cases": crit_err,
                "nonzero_backtrack_cases": backtracks}

    summary = {
        "note": "离线回归：使用已保存计划 + 新版确定性裁决器；未改写历史结果",
        "p1_hard": {"n": len(hard_rows), "fallback_llm_calls": hard_llm.calls,
                    **metrics(hard_records, hard_rows, "p1_hard")},
        "p1": {"n": len(p1_rows), "fallback_llm_calls": p1_llm.calls,
               **metrics(p1_records, p1_rows, "p1")},
    }
    (ROOT / "results/summary_regression_deterministic.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
