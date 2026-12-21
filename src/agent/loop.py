"""七步闭环编排（loop）：

① 拆条(decompose) → ② 概念落地表(ground) → ③ 检索(retrieve) → ④ 证据表
→ ⑤ 判定(adjudicate) → ⑥ 覆盖自检(回退) → ⑦ 输出三态

前 3 步与具体患者无关，按协议预计算一次（``build_plan``）；
每名患者只需执行 SQL + 判定 + （可选）覆盖门。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Any, Optional

from .adjudicate import adjudicate_criterion
from .coverage import build_coverage, compute_decision, gate_ok, missing_docs
from .decompose import decompose_protocol
from .ground import ground_protocol
from .llm import LLMClient
from .retrieve import (
    codes_in_sql, generate_sql, rows_to_evidence, run_sql,
    supplemental_sql, tables_in_sql,
)
from .state import Adjudication, Concept, Coverage, Criterion, Evidence, Intent
from ..tools.db import Database
from ..tools.terminology import Terminology

MAX_BACKTRACK = 2


@dataclass
class ArmConfig:
    """消融臂开关（同一份代码，arm_config 控制启用哪些模块）。"""
    arm: str = "D"
    use_gate: bool = True        # ⑥ 覆盖门（D=开；C/无门对照=关）


@dataclass
class CriterionPlan:
    criterion: Criterion
    intent: Intent
    concept: Concept
    sql: str


@dataclass
class PlanResult:
    plans: list[CriterionPlan] = field(default_factory=list)


def build_plan(protocol: dict, db: Database, terminology: Terminology,
               llm: LLMClient) -> PlanResult:
    """步骤 ① 拆条 + ② 概念落地 + ③ SQL 生成（每协议一次）。"""
    schema = db.schema()
    criteria = [
        Criterion(
            criterion_id=c["criterion_id"], kind=c["kind"],
            category=c["category"], text=c["text"],
            time_window=c.get("time_window"), predicate=c.get("predicate"),
        )
        for c in protocol["criteria"]
    ]
    intents = decompose_protocol(protocol, llm)
    concepts = ground_protocol(intents, terminology)
    intent_by_id = {i.criterion_id: i for i in intents}
    concept_by_id = {c.criterion_id: c for c in concepts}

    # Protocol text is authoritative when it names exact terminology codes.
    # Do not let a failed English synonym search silently create an empty ledger.
    for crit in criteria:
        explicit = re.findall(r"\b(LOINC|SNOMED-CT|RxNorm|CVX)\s+([A-Za-z0-9][A-Za-z0-9.-]*)",
                              crit.text, flags=re.IGNORECASE)
        if explicit:
            codes = []
            for system, code in explicit:
                canonical = {"loinc": "LOINC", "snomed-ct": "SNOMED-CT",
                             "rxnorm": "RxNorm", "cvx": "CVX"}[system.lower()]
                matches = terminology.search(code, code_system=canonical, limit=20)
                if not any(row["code"] == code for row in matches):
                    raise ValueError(f"协议明示编码不在术语表中: {crit.criterion_id} {canonical} {code}")
                codes.append((code, canonical))
            concept_by_id[crit.criterion_id].codes = list(dict.fromkeys(codes))

    plans: list[CriterionPlan] = []
    for crit in criteria:
        intent = intent_by_id[crit.criterion_id]
        concept = concept_by_id[crit.criterion_id]
        sql = ""
        last_err = ""
        for attempt in range(2):
            try:
                sql, _ = generate_sql(crit, intent, concept, schema, llm, feedback=last_err)
                # 探测执行（不存在的 patient_id → 0 行；只验证语法与列名）
                params = {"patient_id": "__probe__"} if ":patient_id" in sql else None
                db.query(sql, params=params)
                break
            except Exception as e:  # noqa: BLE001 - SQL 错误则反馈重试一次
                sql = ""
                last_err = str(e)[:160]
                if attempt == 1:
                    raise RuntimeError(
                        f"无法为 {crit.criterion_id} 生成可执行 SQL: {last_err}"
                    ) from e
        plans.append(CriterionPlan(criterion=crit, intent=intent, concept=concept, sql=sql))
    return PlanResult(plans=plans)


# ---------------------------------------------------------------------------


def _query_once(plan: CriterionPlan, db: Database, patient_id: str):
    """执行一条 SQL → (证据行, 查过的表, 查过的编码)。"""
    result = run_sql(db, plan.sql, patient_id)
    ev = rows_to_evidence(
        plan.criterion.criterion_id, plan.intent, plan.concept,
        result["columns"], result["rows"], plan.sql,
    )
    return ev, tables_in_sql(plan.sql), codes_in_sql(plan.sql, plan.concept)


def _supplement(plan: CriterionPlan, missing_codes: list[tuple[str, str]],
                db: Database, patient_id: str, evidence: list[Evidence],
                tables: set[str], codes: set[tuple[str, str]]) -> bool:
    """覆盖门回退：把缺失编码补进查询（确定性 SQL 模板）。"""
    sup_sql = supplemental_sql(plan.intent, missing_codes)
    if not sup_sql:
        return False
    result = run_sql(db, sup_sql, patient_id)
    evidence.extend(rows_to_evidence(
        plan.criterion.criterion_id, plan.intent, plan.concept,
        result["columns"], result["rows"], sup_sql,
    ))
    tables |= tables_in_sql(sup_sql)
    codes |= codes_in_sql(sup_sql, plan.concept)
    return True


def _coverage_summary(plans, coverage_map) -> str:
    bad = [p.criterion.criterion_id for p in plans
           if not coverage_map[p.criterion.criterion_id].exhaustive]
    return f"未穷尽条款: {bad if bad else '无'}"


def _adjudicate_one(plan: CriterionPlan, evidence: list[Evidence],
                    coverage: Coverage, db: Database, patient_id: str,
                    llm: LLMClient) -> Adjudication:
    """Resolve documented-record absence after the complete coded search.

    These P1 clauses ask whether a coded record exists in the visible EHR.
    Observation absence remains insufficient because measurements can be missing.
    """
    criterion = plan.criterion
    if len(evidence) == 1 and coverage.exhaustive and \
            (criterion.predicate or {}).get("field") in ("last_two_mean", "latest_vs_previous"):
        return Adjudication(criterion.criterion_id, "not_met",
                            "已查完整时间窗，只有一次有效测量，不满足至少两次要求")
    if not evidence and coverage.exhaustive and criterion.category == "temporal" \
            and plan.intent.table == "encounters" \
            and (criterion.predicate or {}).get("field") == "encounter_class":
        return Adjudication(criterion.criterion_id, "not_met",
                            "已检索完整时间窗，病历中未记录该就诊类别")
    if not evidence and coverage.exhaustive and plan.concept.codes:
        if criterion.category in ("condition", "procedure"):
            return Adjudication(criterion.criterion_id, "not_met",
                                "已检索完整编码集合，病历中未记录该诊断或操作")
        if criterion.category == "medication":
            window = plan.intent.time_window or criterion.time_window or {}
            start = window.get("start")
            if start:
                start = date.fromisoformat(start).isoformat()
                codes = ",".join("'" + code.replace("'", "''") + "'" for code, _ in plan.concept.codes)
                sql = ("SELECT medication_id, patient_id, encounter_id, start, stop, code, "
                       "description FROM medications WHERE patient_id = :patient_id "
                       f"AND code IN ({codes}) AND start < '{start}' "
                       "ORDER BY start DESC, medication_id DESC LIMIT 1")
                result = run_sql(db, sql, patient_id)
                old = rows_to_evidence(criterion.criterion_id, plan.intent, plan.concept,
                                       result["columns"], result["rows"], sql)
                if old:
                    evidence.extend(old)
                    return Adjudication(criterion.criterion_id, "expired",
                                        "仅找到时间窗之前的相关处方记录")
            return Adjudication(criterion.criterion_id, "not_met",
                                "已检索完整编码集合，病历中未记录窗口内相关处方")
    return adjudicate_criterion(criterion, plan.intent, evidence, llm)


def run_patient(patient_id: str, protocol_id: str, plan_res: PlanResult,
                db: Database, llm: LLMClient,
                arm: Optional[ArmConfig] = None) -> dict[str, Any]:
    """对一名患者执行 ③④⑤⑥⑦ 步，返回 CONTRACT §4 的 AgentOutput 字典。"""
    arm = arm or ArmConfig()
    plans = plan_res.plans
    evidence_map: dict[str, list[Evidence]] = {}
    coverage_map: dict[str, Coverage] = {}
    adjudications: dict[str, Adjudication] = {}
    tables_map: dict[str, set[str]] = {}
    codes_map: dict[str, set[tuple[str, str]]] = {}
    backtracks = 0

    # ③ 检索 + ④ 证据表
    for p in plans:
        cid = p.criterion.criterion_id
        ev, tables, codes = _query_once(p, db, patient_id)
        evidence_map[cid] = ev
        tables_map[cid] = tables
        codes_map[cid] = codes
        coverage_map[cid] = build_coverage(p.criterion, p.intent, p.concept, tables, codes)

    # ⑤ 判定
    for p in plans:
        cid = p.criterion.criterion_id
        adjudications[cid] = _adjudicate_one(
            p, evidence_map[cid], coverage_map[cid], db, patient_id, llm,
        )

    # ⑥ 覆盖自检（覆盖门 + 回退；无门臂跳过）
    if arm.use_gate:
        for _ in range(MAX_BACKTRACK):
            bad = [
                p for p in plans
                if not gate_ok(adjudications[p.criterion.criterion_id].status,
                               coverage_map[p.criterion.criterion_id])
            ]
            if not bad:
                break
            changed = False
            for p in bad:
                cid = p.criterion.criterion_id
                cov = coverage_map[cid]
                missing = [c for c in p.concept.codes if c not in cov.codes_searched]
                if missing and _supplement(p, missing, db, patient_id,
                                           evidence_map[cid], tables_map[cid], codes_map[cid]):
                    changed = True
                    coverage_map[cid] = build_coverage(
                        p.criterion, p.intent, p.concept, tables_map[cid], codes_map[cid],
                    )
                    adjudications[cid] = _adjudicate_one(
                        p, evidence_map[cid], coverage_map[cid], db, patient_id, llm,
                    )
            backtracks += 1
            if not changed:
                break

    if arm.use_gate:
        unresolved = [p.criterion.criterion_id for p in plans
                      if not gate_ok(adjudications[p.criterion.criterion_id].status,
                                     coverage_map[p.criterion.criterion_id])]
        if unresolved:
            raise RuntimeError(f"覆盖门未通过，禁止输出未穷尽裁决: {unresolved}")

    # ⑦ 输出三态
    criteria = [p.criterion for p in plans]
    adj_list = [adjudications[p.criterion.criterion_id] for p in plans]
    decision = compute_decision(criteria, adj_list)
    miss = missing_docs(criteria, adj_list)

    criteria_out = []
    for p in plans:
        cid = p.criterion.criterion_id
        criteria_out.append({
            "criterion_id": cid,
            "status": adjudications[cid].status,
            "reason": adjudications[cid].reason,
            "evidence": [e.to_output() for e in evidence_map[cid]],
            "coverage": coverage_map[cid].to_output(),
        })

    n_evidence = sum(len(v) for v in evidence_map.values())
    steps = [
        {"step": 1, "name": "decompose", "summary": f"拆解 {len(plans)} 条条款"},
        {"step": 2, "name": "ground", "summary": "; ".join(
            f"{p.criterion.criterion_id}->{[c for c, _ in p.concept.codes]}" for p in plans)},
        {"step": 3, "name": "retrieve", "summary": f"执行 {len(plans)} 条 SQL，共 {n_evidence} 条证据"},
        {"step": 5, "name": "adjudicate", "summary": "; ".join(
            f"{cid}={a.status}" for cid, a in adjudications.items())},
    ]
    if arm.use_gate:
        steps.append({"step": 6, "name": "coverage",
                      "summary": f"回退 {backtracks} 轮；{_coverage_summary(plans, coverage_map)}"})
    return {
        "patient_id": patient_id,
        "protocol_id": protocol_id,
        "arm": arm.arm,
        "model": llm.model,
        "decision": decision,
        "criteria": criteria_out,
        "missing_docs": miss,
        "trace": {
            "steps": steps,
            "token_usage": {"prompt": llm.usage.get("prompt", 0),
                            "completion": llm.usage.get("completion", 0)},
        },
    }
