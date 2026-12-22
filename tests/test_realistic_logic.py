"""真实风格 v2 条款：逻辑树、相对时间窗、洗脱/活动诊断边界、叙事文书解析、配对 C/D。"""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from src.agent.decompose import (age_logic_from_text, logic_leaves, normalize_logic,
                                 relative_window_from_text, rule_logic_from_text)
from src.agent.logic_eval import adjudicate_leaf, combine_logic
from src.agent.loop import LeafPlan, build_leaf_plans
from src.agent.notes import (load_patient_docs, parse_structured_candidates,
                             retrieve_candidates, run_text_paired)
from src.agent.protocol import load_protocol
from src.agent.state import Concept, Criterion, Evidence, Intent

ROOT = Path(__file__).resolve().parents[1]


class FakeTerm:
    DESC = {
        "8480-6": "Systolic Blood Pressure",
        "39156-5": "Body mass index (BMI) [Ratio]",
        "76437-3": "Primary insurance",
        "59621000": "Essential hypertension (disorder)",
        "314076": "lisinopril 10 MG Oral Tablet",
    }

    def search(self, term, code_system=None, limit=20):
        desc = self.DESC.get(str(term))
        if desc is None:
            return []
        return [{"code": str(term), "description": desc, "code_system": code_system or "LOINC"}]


def _crit(text, category, kind="inclusion", cid="C1", pred=None, tw=None):
    return Criterion(cid, kind, category, text, time_window=tw, predicate=pred)


def _leaf_plan(text, category, pred, tw=None, cid="L1", codes=(), kind="inclusion"):
    crit = _crit(text, category, cid=cid, pred=pred, tw=tw, kind=kind)
    intent = Intent(cid, "observations" if category == "observation" else
                    ("medications" if category == "medication" else
                     ("conditions" if category == "condition" else "patients")),
                    time_window=tw, predicate=pred)
    return LeafPlan(cid, cid, crit, intent, Concept(cid, "", list(codes)))


def _ev(table, date_str, **kw):
    extra = {"date": date_str}
    extra.update(kw.get("extra", {}))
    return Evidence(criterion_id="L1", table=table, description="", query="q",
                    row_ref=f"{table}:{date_str}:{kw.get('value', '')}",
                    value=kw.get("value"), value_numeric=kw.get("value_numeric"),
                    units=kw.get("units"), date=date_str, extra=extra)


class TestRuleParsing(unittest.TestCase):
    def test_relative_windows_match_frozen_truth_calendar(self):
        as_of = "2026-12-15"
        self.assertEqual(relative_window_from_text("筛选前 12 个月内有测量", as_of),
                         {"start": "2025-12-15", "end": "2026-12-15"})
        self.assertEqual(relative_window_from_text("筛选前 6 个月内有急诊", as_of),
                         {"start": "2026-06-15", "end": "2026-12-15"})
        self.assertEqual(relative_window_from_text("筛选前 90 天内任一次", as_of),
                         {"start": "2026-09-16", "end": "2026-12-15"})
        self.assertEqual(relative_window_from_text("筛选前 8 周内仍使用", as_of),
                         {"start": "2026-10-20", "end": "2026-12-15"})
        self.assertEqual(relative_window_from_text("筛选前 12 周内使用过", as_of),
                         {"start": "2026-09-22", "end": "2026-12-15"})
        self.assertEqual(relative_window_from_text("筛选前至少 4 周已有", as_of),
                         {"start": "2026-11-17", "end": "2026-12-15"})

    def test_age_range_logic(self):
        tree = age_logic_from_text("筛选时年龄为 25 至 75 周岁（含两端）。")
        leafs = logic_leaves(tree)
        self.assertEqual([l["predicate"]["op"] for l in leafs], [">=", "<="])
        self.assertEqual([l["predicate"]["value"] for l in leafs], [25, 75])

    def test_composite_trees_from_protocol_texts(self):
        obs = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-OBESITY-R1.json")
        tree = rule_logic_from_text(_crit(obs["criteria"][1]["text"], "observation"), "2026-12-15")
        self.assertEqual(tree["op"], "OR")
        leaves = logic_leaves(tree)
        self.assertEqual(len(leaves), 4)
        preds = [(l["predicate"]["field"], l["predicate"].get("op"), l["predicate"].get("value"))
                 for l in leaves]
        self.assertIn(("condition_any", None, None), preds)
        self.assertIn(("value_numeric", ">=", 30.0), preds)
        self.assertIn(("value_numeric", ">=", 27.0), preds)
        self.assertIn(("value_numeric", "<", 30.0), preds)
        met = load_protocol(ROOT / "protocols_realistic/PROTO-HARD-METABOLIC-R1.json")
        tree2 = rule_logic_from_text(_crit(met["criteria"][1]["text"], "observation"), "2026-12-15")
        self.assertEqual(tree2["op"], "AND")
        self.assertEqual(sorted(l["category"] for l in logic_leaves(tree2)), ["observation", "observation"])
        self.assertTrue(all(l["time_window"]["start"] == "2025-12-15" for l in logic_leaves(tree2)))

    def test_washout_and_active_condition_rules(self):
        healthy = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-HEALTHY-R1.json")
        by = {c["criterion_id"]: c for c in healthy["criteria"]}
        t = rule_logic_from_text(_crit(by["EXC-02"]["text"], "medication", kind="exclusion"), "2026-12-15")
        self.assertEqual(t["predicate"], {"field": "medication_washout", "weeks": 8})
        self.assertEqual(t["category"], "medication")
        t2 = rule_logic_from_text(_crit(by["EXC-01"]["text"], "condition", kind="exclusion"), "2026-12-15")
        self.assertEqual(t2["predicate"], {"field": "condition_any"})
        htn = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-HTN-R1.json")
        hb = {c["criterion_id"]: c for c in htn["criteria"]}
        t3 = rule_logic_from_text(_crit(hb["INC-02"]["text"], "condition"), "2026-12-15")
        self.assertEqual(t3["predicate"], {"field": "condition_active"})
        t4 = rule_logic_from_text(_crit(hb["INC-04"]["text"], "medication"), "2026-12-15")
        self.assertEqual(t4["predicate"], {"field": "medication_stable", "min_weeks": 4,
                                           "must_cover_as_of": True})


class TestLeafBoundaries(unittest.TestCase):
    def test_medication_washout_and_stable_stop_boundaries(self):
        wash = _leaf_plan("wash", "medication", {"field": "medication_washout", "weeks": 8})
        from src.agent.state import Coverage
        cov = Coverage("L1", True)

        def med(start, stop):
            return _ev("medications", start, extra={"start": start, "stop": stop})

        # stop 为空 → 仍用药 → met
        self.assertEqual(adjudicate_leaf(wash, [med("2025-01-01", None)], cov, "2026-12-15").status, "met")
        # cutoff = 2026-10-20；stop 10-21 (> cutoff) → met
        self.assertEqual(adjudicate_leaf(wash, [med("2025-01-01", "2026-10-21")], cov, "2026-12-15").status, "met")
        # stop 恰为 cutoff（恰满 8 周）→ 已完成洗脱 → expired
        self.assertEqual(adjudicate_leaf(wash, [med("2025-01-01", "2026-10-20")], cov, "2026-12-15").status, "expired")
        # stop 更早 → expired
        self.assertEqual(adjudicate_leaf(wash, [med("2025-01-01", "2026-10-19")], cov, "2026-12-15").status, "expired")
        # 完全没有处方 → not_met
        self.assertEqual(adjudicate_leaf(wash, [], cov, "2026-12-15").status, "not_met")

        stable = _leaf_plan("stable", "medication",
                            {"field": "medication_stable", "min_weeks": 4, "must_cover_as_of": True})
        start_cut = "2026-11-17"
        self.assertEqual(adjudicate_leaf(stable, [med("2026-11-16", None)], cov, "2026-12-15").status, "met")
        self.assertEqual(adjudicate_leaf(stable, [med(start_cut, None)], cov, "2026-12-15").status, "met")
        self.assertEqual(adjudicate_leaf(stable, [med("2026-11-18", None)], cov, "2026-12-15").status, "not_met")
        # 开始够早但结束 < 筛选日 → 不覆盖
        self.assertEqual(adjudicate_leaf(stable, [med("2026-11-01", "2026-12-14")], cov, "2026-12-15").status, "not_met")
        # stop 恰为筛选日 → 仍覆盖
        self.assertEqual(adjudicate_leaf(stable, [med("2026-11-01", "2026-12-15")], cov, "2026-12-15").status, "met")

    def test_condition_active_vs_any(self):
        from src.agent.state import Coverage
        cov = Coverage("L1", True)
        any_l = _leaf_plan("any", "condition", {"field": "condition_any"})
        act_l = _leaf_plan("act", "condition", {"field": "condition_active"})

        def cond(onset, stop):
            return _ev("conditions", onset, extra={"onset": onset, "stop": stop})

        self.assertEqual(adjudicate_leaf(any_l, [cond("2024-01-01", "2025-01-01")], cov, "2026-12-15").status, "met")
        self.assertEqual(adjudicate_leaf(act_l, [cond("2024-01-01", "2025-01-01")], cov, "2026-12-15").status, "not_met")
        self.assertEqual(adjudicate_leaf(act_l, [cond("2024-01-01", None)], cov, "2026-12-15").status, "met")
        self.assertEqual(adjudicate_leaf(act_l, [cond("2024-01-01", "2026-12-15")], cov, "2026-12-15").status, "met")
        self.assertEqual(adjudicate_leaf(act_l, [cond("2027-01-01", None)], cov, "2026-12-15").status, "not_met")

    def test_numeric_composite_boundaries_bmi_htn(self):
        proto = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-OBESITY-R1.json")
        item = [c for c in proto["criteria"] if c["criterion_id"] == "INC-02"][0]
        crit = Criterion(item["criterion_id"], item["kind"], item["category"], item["text"])
        tree = normalize_logic(rule_logic_from_text(crit, "2026-12-15"), crit)
        from src.agent.decompose import _assign_leaf_ids, enrich_logic
        tree = enrich_logic(tree, crit, "2026-12-15")
        _assign_leaf_ids(tree, "INC-02")
        intent = Intent("INC-02", "observations", logic=tree)
        concept = Concept("INC-02", "", [])
        logic, leaves = build_leaf_plans(crit, intent, concept, FakeTerm())
        by_id = {lf.leaf_id: lf for lf in leaves}

        def eval_case(bmi, htn):
            evs = []
            if bmi is not None:
                evs.append(Evidence("x", "observations", "", "q", "obs", code="39156-5",
                                    value=str(bmi), value_numeric=bmi, units="kg/m2",
                                    date="2026-06-01", extra={"observation_id": 1, "value": str(bmi)}))
            if htn:
                evs.append(Evidence("x", "conditions", "", "q", "cond", code="59621000",
                                    value=None, value_numeric=None, units=None,
                                    date="2020-01-01", extra={"onset": "2020-01-01", "stop": None}))
            res = {lid: adjudicate_leaf(lf, evs, type("Cov", (), {"exhaustive": True})(), "2026-12-15")
                   for lid, lf in by_id.items()}
            return combine_logic(logic, res)[0]

        # BMI 边界 + 诊断有/无
        self.assertEqual(eval_case(26.9, True), "not_met")
        self.assertEqual(eval_case(27.0, True), "met")
        self.assertEqual(eval_case(27.0, False), "not_met")
        self.assertEqual(eval_case(29.9, True), "met")
        self.assertEqual(eval_case(29.9, False), "not_met")
        self.assertEqual(eval_case(30.0, False), "met")
        self.assertEqual(eval_case(30.0, True), "met")
        # 无 BM 测量：依赖缺失 → insufficient（不得伪装成 not_met）
        self.assertEqual(eval_case(None, True), "insufficient")

    def test_age_range_boundaries(self):
        proto = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-HEALTHY-R1.json")
        item = [c for c in proto["criteria"] if c["criterion_id"] == "INC-01"][0]
        crit = Criterion(item["criterion_id"], item["kind"], item["category"], item["text"])
        tree = normalize_logic(rule_logic_from_text(crit, "2026-12-15"), crit)
        from src.agent.decompose import _assign_leaf_ids, enrich_logic
        tree = enrich_logic(tree, crit, "2026-12-15")
        _assign_leaf_ids(tree, "INC-01")
        logic, leaves = build_leaf_plans(
            crit, Intent("INC-01", "patients", logic=tree), Concept("INC-01", "", [FakeTerm()]), FakeTerm())
        by_id = {lf.leaf_id: lf for lf in leaves}
        from src.agent.state import Coverage

        def eval_age(age):
            # 由 DOB 与 as_of 反推一个出生日期
            asof = date(2026, 12, 15)
            # 用年末出生避免生日边界歧义：直接构造 birth 使 age(asof)=给定年龄
            birth = date(asof.year - age, 1, 1)
            ev = Evidence("x", "patients", "", "q", "p", value=birth.isoformat(),
                          date="2026-01-01", extra={"birthdate": birth.isoformat()})
            res = {lid: adjudicate_leaf(lf, [ev], Coverage(lid, True), "2026-12-15")
                   for lid, lf in by_id.items()}
            return combine_logic(logic, res)[0]

        self.assertEqual(eval_age(24), "not_met")
        self.assertEqual(eval_age(25), "met")
        self.assertEqual(eval_age(75), "met")
        self.assertEqual(eval_age(76), "not_met")

    def test_unsupported_leaf_is_explicit(self):
        from src.agent.state import Coverage
        lf = _leaf_plan("weird", "observation", {"field": "weird_field"})
        adj = adjudicate_leaf(lf, [], Coverage("L1", True), "2026-12-15")
        self.assertEqual(adj.status, "insufficient")
        self.assertIn("不支持的子条件", adj.reason)


class TestNarrativeParsingAndPaired(unittest.TestCase):
    def test_narrative_parse_all_record_types(self):
        note = """ENCOUNTER RECORD

Patient P1. Date of birth: 1980-01-01. Age at encounter: 45 y/o. Sex: F.

On 2025-06-01T10:00:00Z, the patient had a emergency encounter recorded as Emergency visit.

Diagnoses
A diagnosis of Essential hypertension (disorder) was entered with onset 2024-01-01. Resolution recorded 2025-01-15.

Medication history
The chart records an order for lisinopril 10 MG Oral Tablet beginning 2025-02-01T00:00:00Z. Stop date 2025-03-01T00:00:00Z.

Results and vital signs
On 2025-06-01, Systolic Blood Pressure was recorded as 138.0 mm[Hg].
On 2025-06-01, Body mass index (BMI) [Ratio] was recorded as 29.5 kg/m2.
On 2025-06-01, Primary insurance was recorded as Medicare.
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P1").mkdir(parents=True)
            (root / "notes/P1/001_2025-06-01_visit_record.txt").write_text(note, encoding="utf-8")
            docs = load_patient_docs(root, "P1")
            terms = FakeTerm()
            tw = {"start": "2023-12-15", "end": "2026-12-15"}
            sbp = _leaf_plan("SBP", "observation", {"field": "value_numeric", "op": ">=", "value": 90,
                                                   "unit": "mm[Hg]"}, tw=tw, cid="SBP", codes=[("8480-6", "LOINC")])
            bmi = _leaf_plan("BMI", "observation", {"field": "value_numeric", "op": ">=", "value": 30,
                                                   "unit": "kg/m2"}, tw=tw, cid="BMI", codes=[("39156-5", "LOINC")])
            ins = _leaf_plan("INS", "observation", {"field": "value", "op": "=", "value": "Medicare"},
                             tw=tw, cid="INS", codes=[("76437-3", "LOINC")])
            htn_a = _leaf_plan("HTN_ANY", "condition", {"field": "condition_any"},
                               cid="HTN_ANY", codes=[("59621000", "SNOMED-CT")])
            htn_act = _leaf_plan("HTN_ACT", "condition", {"field": "condition_active"},
                                 cid="HTN_ACT", codes=[("59621000", "SNOMED-CT")])
            med = _leaf_plan("LIS", "medication", {"field": "medication_washout", "weeks": 8},
                             cid="LIS", codes=[("314076", "RxNorm")])
            enc = _leaf_plan("ENC", "temporal", {"field": "encounter_class", "op": "=", "value": "emergency"},
                             tw={"start": "2024-12-15", "end": "2026-12-15"}, cid="ENC")
            units = [sbp, bmi, ins, htn_a, htn_act, med, enc]
            retr, _ = retrieve_candidates(units, docs, "2026-12-15", terms)
            for u in units:
                self.assertTrue(retr[u.leaf_id].shown, u.leaf_id)
            ev_sbp = parse_structured_candidates(sbp, retr[sbp.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_sbp[0].value_numeric, 138.0)
            self.assertEqual(ev_sbp[0].units, "mm[Hg]")
            ev_bmi = parse_structured_candidates(bmi, retr[bmi.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_bmi[0].value_numeric, 29.5)
            ev_ins = parse_structured_candidates(ins, retr[ins.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_ins[0].value, "Medicare")
            ev_cond = parse_structured_candidates(htn_a, retr[htn_a.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_cond[0].extra["onset"], "2024-01-01")
            self.assertEqual(ev_cond[0].extra["stop"], "2025-01-15")
            self.assertEqual(adjudicate_leaf(htn_a, ev_cond, type("Cov", (), {"exhaustive": True})(), "2026-12-15").status, "met")
            self.assertEqual(adjudicate_leaf(htn_act, ev_cond, type("Cov", (), {"exhaustive": True})(), "2026-12-15").status, "not_met")
            ev_med = parse_structured_candidates(med, retr[med.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_med[0].extra["start"], "2025-02-01")
            self.assertEqual(ev_med[0].extra["stop"], "2025-03-01")
            ev_enc = parse_structured_candidates(enc, retr[enc.leaf_id].shown, "2026-12-15", terms)
            self.assertEqual(ev_enc[0].extra["encounter_class"], "emergency")

    def test_paired_cd_supplements_shared_initial(self):
        # 10 条窗内 SBP（>候选上限 8），最新 100 → EXC-01 应为 not_met；C 截断非穷尽，D 补查后穷尽
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P2").mkdir(parents=True)
            for i in range(10):
                d = (date(2025, 1, 1).replace(day=1) if False else date(2025, 1 + i, 15)).isoformat()
                txt = ("Patient P2. Date of birth: 1980-01-01.\n\n"
                       f"Results and vital signs\n{d} — Systolic Blood Pressure: 100.0 mm[Hg].\n")
                (root / f"notes/P2/{i + 1:03d}_{d}_visit_record.txt").write_text(txt, encoding="utf-8")
            tw = {"start": "2023-12-15", "end": "2026-12-15"}
            crit = _crit("筛选前 12 个月内最近一次收缩压达到或超过 140 mmHg", "observation",
                         kind="exclusion", cid="C-SBP",
                         pred={"field": "value_numeric", "op": ">=", "value": 140, "unit": "mm[Hg]"}, tw=tw)
            from src.agent.state import Coverage
            logic = {"type": "leaf", "leaf_id": "C-SBP.L1", "label": "SBP>=140",
                     "category": "observation", "table": "observations",
                     "predicate": crit.predicate, "time_window": tw, "units": "mm[Hg]",
                     "search_terms": ["systolic blood pressure"], "code_system": "LOINC",
                     "aggregate": "latest", "numeric_only": True}
            leaf_crit = Criterion("C-SBP.L1", "exclusion", "observation", "SBP>=140",
                                  time_window=tw, predicate=crit.predicate)
            leaf = LeafPlan("C-SBP.L1", "C-SBP", leaf_crit,
                            Intent("C-SBP.L1", "observations", search_terms=["systolic blood pressure"],
                                   code_system="LOINC", time_window=tw, predicate=crit.predicate,
                                   aggregate="latest", units="mm[Hg]"),
                            Concept("C-SBP.L1", "systolic blood pressure",
                                    [("8480-6", "LOINC")]))
            from src.agent.loop import CriterionPlan, PlanResult
            plan = PlanResult([CriterionPlan(crit, Intent("C-SBP", "observations", predicate=crit.predicate),
                                             Concept("C-SBP", "", []), "", logic, [leaf])])

            class NoLLM:
                model = "no-llm"
                usage = {"prompt": 0, "completion": 0}
                calls = 0

                def chat_json(self, *a, **k):
                    raise AssertionError("should not call LLM")

            c_out, d_out = run_text_paired("P2", "PROTO-T", plan, root, NoLLM(),
                                           as_of="2026-12-15", terminology=FakeTerm())
            c_crit = c_out["criteria"][0]
            d_crit = d_out["criteria"][0]
            self.assertEqual(c_crit["status"], "not_met")
            self.assertEqual(d_crit["status"], "not_met")
            self.assertFalse(c_crit["coverage"]["exhaustive"])
            self.assertFalse(c_crit["coverage"]["search_scope"]["truncated"] is False)
            self.assertEqual(c_crit["coverage"]["search_scope"]["supplements"], [])
            self.assertTrue(d_crit["coverage"]["exhaustive"])
            self.assertTrue(d_crit["coverage"]["search_scope"]["supplements"])
            self.assertIn("expand_candidates", d_crit["coverage"]["search_scope"]["supplements"][0])
            self.assertTrue(c_out["trace"]["paired_shared_initial"])
            self.assertTrue(d_out["trace"]["paired_shared_initial"])
            self.assertEqual(c_out["decision"], d_out["decision"])
            # 补查前后证据/状态/候选逐项入 trace
            self.assertTrue(d_out["trace"]["supplement_diff"])
            diff = next(iter(d_out["trace"]["supplement_diff"].values()))
            self.assertIn("before", diff)
            self.assertIn("after", diff)
            self.assertGreaterEqual(diff["after"]["candidate_lines"], diff["before"]["candidate_lines"])
            self.assertFalse(diff["after"]["exhaustive"] is False)


class TestStressCases(unittest.TestCase):
    def test_wrong_table_is_corrected_by_predicate(self):
        raw = {"type": "leaf", "label": "BMI>=30", "category": "demographic",
               "table": "patients", "predicate": {"field": "value_numeric", "op": ">=",
                                                   "value": 30, "unit": "kg/m2"}}
        crit = _crit("x", "observation")
        node = normalize_logic(raw, crit)
        self.assertEqual(node["category"], "observation")
        self.assertEqual(node["table"], "observations")

    def test_rule_tree_obesity_washout_window_exact(self):
        proto = load_protocol(ROOT / "protocols_realistic/PROTO-TRIAL-OBESITY-R1.json")
        item = [c for c in proto["criteria"] if c["criterion_id"] == "EXC-02"][0]
        tree = rule_logic_from_text(_crit(item["text"], "medication", kind="exclusion"), "2026-12-15")
        self.assertEqual(tree["time_window"], {"start": "2026-09-22", "end": "2026-12-15"})
        self.assertEqual(tree["predicate"], {"field": "medication_washout", "weeks": 12})

    def test_missing_concept_not_mixed_with_no_matches(self):
        from src.agent.loop import CriterionPlan, PlanResult
        from src.agent.notes import run_text_patient
        from src.agent.state import Coverage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P3").mkdir(parents=True)
            (root / "notes/P3/001_2025-01-01_visit_record.txt").write_text(
                "Patient P3. Date of birth: 1980-01-01.\n\nMedication history\n"
                "Prescription started 2025-01-01: lisinopril 10 MG Oral Tablet. No stop date documented.\n",
                encoding="utf-8")
            docs = load_patient_docs(root, "P3")
            # A) 无可落地编码，但 search_terms 可做药名文本穷尽检索 → searchable=True
            lf_text = _leaf_plan("phen", "medication", {"field": "medication_washout", "weeks": 12},
                                 cid="phen", codes=[])
            lf_text.intent.search_terms = ["phentermine", "orlistat"]
            retr, _ = retrieve_candidates([lf_text], docs, "2026-12-15", FakeTerm())
            self.assertTrue(retr["phen"].searchable)
            self.assertEqual(retr["phen"].matched, [])
            out = run_text_patient("P3", "PROTO-X", PlanResult(
                [CriterionPlan(lf_text.criterion, lf_text.intent, lf_text.concept, "",
                               {"type": "leaf", "leaf_id": "phen"}, [lf_text])]),
                root, _NoLLM(), as_of="2026-12-15", arm="D", terminology=FakeTerm())
            crit = out["criteria"][0]
            self.assertEqual(crit["status"], "not_met")
            self.assertTrue(crit["coverage"]["exhaustive"])
            self.assertIn("phentermine", crit["coverage"]["search_scope"]["search_terms"])

            # B) 既无编码也无检索词 → 不能声称覆盖穷尽；D 臂转待复核并保留缺口
            lf_none = _leaf_plan("none", "medication", {"field": "medication_washout", "weeks": 12},
                                 cid="none", codes=[])
            lf_none.intent.search_terms = []
            retr2, _ = retrieve_candidates([lf_none], docs, "2026-12-15", FakeTerm())
            self.assertFalse(retr2["none"].searchable)
            plan2 = PlanResult([CriterionPlan(lf_none.criterion, lf_none.intent, lf_none.concept, "",
                                              {"type": "leaf", "leaf_id": "none"}, [lf_none])])
            c_out = run_text_patient("P3", "PROTO-Y", plan2, root, _NoLLM(),
                                     as_of="2026-12-15", arm="C", terminology=FakeTerm())
            self.assertFalse(c_out["criteria"][0]["coverage"]["exhaustive"])
            self.assertIn("未落地任何检索概念", c_out["criteria"][0]["coverage"]["gap_note"])
            d_out = run_text_patient("P3", "PROTO-Y", plan2, root, _NoLLM(),
                                     as_of="2026-12-15", arm="D", terminology=FakeTerm())
            self.assertEqual(d_out["criteria"][0]["status"], "insufficient")
            self.assertEqual(d_out["decision"], "pending_review")


class _NoLLM:
    model = "no-llm"
    usage = {"prompt": 0, "completion": 0}
    calls = 0

    def chat_json(self, *a, **k):
        raise AssertionError("should not call LLM")


if __name__ == "__main__":
    unittest.main()
