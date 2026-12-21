"""Deliberately omit one coded BMI lookup on a development patient.

This diagnostic is separate from the held-out P1 S/C/D metrics. It verifies
that the coverage gate detects an incomplete query and performs a coded retry.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.run_p1_agent import get_plan  # noqa: E402
from src.agent.llm import LLMClient  # noqa: E402
from src.agent.loop import ArmConfig, run_patient  # noqa: E402
from src.agent.protocol import load_protocol  # noqa: E402
from src.tools.db import Database  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--plan-file", type=Path, required=True)
    ap.add_argument("--patient", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cohort = json.loads(Path("data/p1/cohort.json").read_text(encoding="utf-8"))
    if args.patient not in cohort["development"]:
        raise ValueError("Coverage probe patient must be in the development split")
    protocol = load_protocol(Path("protocols/PROTO-TRIAL-HEALTHY-001.json"))
    db = Database("data/p1/ehr.sqlite")
    plan = get_plan(args.plan_file, protocol, db, LLMClient())
    plan = copy.deepcopy(plan)
    target = next(p for p in plan.plans if p.criterion.criterion_id == "INC-04")
    original_sql = target.sql
    original_code = "'39156-5'"
    if target.sql.count(original_code) != 1:
        raise ValueError("Expected one BMI code filter in the saved plan")
    target.sql = target.sql.replace(original_code, "'999999'")
    if target.sql == original_sql:
        raise AssertionError("Probe did not alter the SQL")
    outputs = {}
    for arm in ("C", "D"):
        client = LLMClient()
        outputs[arm] = run_patient(args.patient, protocol["protocol_id"], plan, db, client,
                                   ArmConfig(arm=arm, use_gate=arm == "D"))
        outputs[arm]["trace"]["model_calls"] = client.calls
    c = next(r for r in outputs["C"]["criteria"] if r["criterion_id"] == "INC-04")
    d = next(r for r in outputs["D"]["criteria"] if r["criterion_id"] == "INC-04")
    if not (c["coverage"]["exhaustive"] is False and d["coverage"]["exhaustive"] is True
            and any("39156-5" in e["query"] for e in d["evidence"])):
        raise AssertionError("Coverage gate did not recover the deliberately omitted code")
    result = {
        "type": "development_split_coverage_probe",
        "perturbation": {"criterion_id": "INC-04", "omitted_code": "39156-5",
                         "replacement_code": "999999", "original_sql": original_sql,
                         "perturbed_sql": target.sql},
        "outputs": outputs,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({arm: {"decision": outputs[arm]["decision"],
                            "INC-04_status": next(r["status"] for r in outputs[arm]["criteria"]
                                                  if r["criterion_id"] == "INC-04"),
                            "INC-04_exhaustive": next(r["coverage"]["exhaustive"]
                                                      for r in outputs[arm]["criteria"]
                                                      if r["criterion_id"] == "INC-04")}
                      for arm in ("C", "D")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
