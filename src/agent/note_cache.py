"""Read cached text plans without invoking a planner or modifying the cache."""
from __future__ import annotations

import json
from pathlib import Path

from .loop import CriterionPlan, LeafPlan, PlanResult
from .state import Concept, Criterion, Intent
from ..tools.terminology import Terminology, load_synonyms

ROOT = Path(__file__).resolve().parents[2]


def decode_plan(data: dict) -> PlanResult:
    def concept(item):
        fields = dict(item["concept"])
        fields["codes"] = [tuple(c) for c in fields["codes"]]
        return Concept(**fields)

    plans = []
    for item in data["plans"]:
        crit = Criterion(**item["criterion"])
        intent = Intent(**item["intent"])
        leaves = [LeafPlan(lf["leaf_id"], lf["criterion_id"], Criterion(**lf["criterion"]),
                           Intent(**lf["intent"]), concept(lf))
                  for lf in item.get("leaves") or []]
        if not leaves:
            leaves = [LeafPlan(crit.criterion_id, crit.criterion_id, crit, intent, concept(item))]
        plans.append(CriterionPlan(crit, intent, concept(item), "", item.get("logic"), leaves))
    return PlanResult(plans=plans)


class OfflineExtractionRequired(RuntimeError):
    pass


class OfflineClient:
    model = "qwen3.8-flash"
    calls = 0
    usage = {}

    def chat_json(self, *args, **kwargs):
        raise OfflineExtractionRequired("文书需要模型抽取，--offline 不允许联网。请配置模型后去掉 --offline。")


def frozen_inputs(protocol: dict) -> tuple[PlanResult, Terminology]:
    cache = ROOT / "results/optimized_ef0c9b7_qwen/plans"
    path = next((p for p in cache.glob("PROTO-*-R1.json") if p.stem == protocol["protocol_id"]), None)
    if path is None:
        raise ValueError("--offline 仅支持仓库内 7 份冻结的 R1 文书协议")
    data = json.loads(path.read_text(encoding="utf-8"))
    criteria = [entry["criterion"] for entry in data["plans"]]
    if (data["model"] != OfflineClient.model or data["mode"] != "notes"
            or data["protocol_id"] != protocol["protocol_id"]
            or protocol.get("as_of") != "2026-12-15"
            or len(criteria) != len(protocol["criteria"])
            or any(cached.get(k) != v for c, cached in zip(protocol["criteria"], criteria)
                   for k, v in c.items())
            or protocol != json.loads((ROOT / "protocols_realistic" / path.name).read_text(encoding="utf-8"))):
        raise ValueError("--offline 请求的协议与冻结计划不一致")
    rows = json.loads((ROOT / "data/event_gate_v3/terminology.json").read_text(encoding="utf-8"))
    return decode_plan(data), Terminology(rows=rows, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
