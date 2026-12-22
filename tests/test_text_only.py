"""text-only 协议与自由文本病历（notes）模式测试（FakeLLM，离线）。"""
import json
import os
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from src.agent.decompose import norm_predicate, predicate_from_value_filter
from src.agent.fixed_text import run_fixed_text_patient
from src.agent.loop import CriterionPlan, PlanResult, build_semantic_plan
from src.agent.notes import (MAX_LATEST_CANDIDATES, age_evidence_and_status,
                             list_note_patients, load_patient_docs,
                             parse_structured_candidates, retrieve_candidates,
                             run_text_patient, verify_evidence, _locate_quote)
from src.agent.protocol import load_protocol
from src.agent.retrieve import validate_generated_sql
from src.agent.state import Concept, Criterion, Evidence, Intent
from src.agent.units import normalize_unit
from src.tools.db import Database
from src.tools.terminology import Terminology, load_synonyms

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data/p1/ehr.sqlite"

NOTE1 = """VISIT NOTE
2025-06-01 | Patient ID P1 | 40 y/o F
Charted conditions
Essential hypertension.
Vitals/labs: SBP 150.0 mmHg; BMI 29.0 kg/m2.
Earlier chart excerpt (2022-01-01): SBP 190.0 mmHg; BMI 31.0 kg/m2.
"""
NOTE2 = """VISIT NOTE
2026-01-01 | Patient ID P1 | 41 y/o F
Vitals/labs: SBP 120.0 mmHg; BMI 29.5 kg/m2.
"""
REG = """REGISTRATION ENTRY
Patient ID P1 | Encounter date 2025-06-01
Primary insurance response recorded at registration: Medicare.
"""

TEXT_PROTOCOL = {
    "protocol_id": "PROTO-TEST-TEXT-001",
    "title": "text-only test",
    "version": "0.1",
    "as_of": "2026-12-15",
    "criteria": [
        {"criterion_id": "C-AGE", "kind": "inclusion", "category": "demographic",
         "text": "截至 2026-12-15 年龄至少 18 岁"},
        {"criterion_id": "C-BMI", "kind": "inclusion", "category": "observation",
         "text": "2023-12-15 至 2026-12-15 期间有记录的最新一次 BMI 不低于 30 kg/m2"},
        {"criterion_id": "C-SBP", "kind": "exclusion", "category": "observation",
         "text": "2023-12-15 至 2026-12-15 期间有记录的最新一次收缩压不低于 140 mmHg"},
        {"criterion_id": "C-HTN", "kind": "exclusion", "category": "condition",
         "text": "截至 2026-12-15，病历中曾记录过原发性高血压的诊断"},
    ],
}


class FakeTextLLM:
    """按任务类型 + criterion_id 确定性作答。"""
    model = "fake-text"
    usage = {"prompt": 0, "completion": 0}
    calls = 0

    def chat_json(self, messages, temperature=0.0, max_tokens=800):
        self.calls += 1
        text = "\n".join(m.get("content", "") for m in messages)
        kind = re.search(r"任务类型:\s*(\w+)", text)
        task = kind.group(1) if kind else ""
        if task == "decompose":
            cid = re.search(r"criterion_id:\s*(\S+)", text).group(1)
            return self._decompose(cid)
        if task == "notes_extract":
            return self._extract()
        raise AssertionError(f"unexpected task {task}")

    @staticmethod
    def _decompose(cid):
        tw = {"start": "2023-12-15", "end": "2026-12-15"}
        if cid in ("C-AGE", "INC-01"):
            return {"table": "patients", "search_terms": [], "code_system": None,
                    "time_window": None,
                    "value_filter": {"op": ">=", "value": 18, "unit": "year"},
                    "units": None, "numeric_only": False, "aggregate": None,
                    "predicate": {"field": "age", "op": ">=", "value": 18, "unit": "year"}}
        if cid in ("C-BMI", "INC-02"):
            return {"table": "observations", "search_terms": ["bmi"], "code_system": "LOINC",
                    "time_window": tw,
                    "value_filter": {"op": ">=", "value": 30, "unit": "kg/m2"},
                    "units": "kg/m2", "numeric_only": True, "aggregate": "latest",
                    "predicate": {"field": "value_numeric", "op": ">=", "value": 30, "unit": "kg/m2"}}
        if cid in ("C-SBP", "EXC-01"):
            return {"table": "observations", "search_terms": ["收缩压"], "code_system": "LOINC",
                    "time_window": tw,
                    "value_filter": {"op": ">=", "value": 140, "unit": "mm[Hg]"},
                    "units": "mm[Hg]", "numeric_only": True, "aggregate": "latest",
                    "predicate": {"field": "value_numeric", "op": ">=", "value": 140,
                                  "unit": "mmHg"}}
        if cid == "C-HTN":
            return {"table": "conditions", "search_terms": ["原发性高血压"],
                    "code_system": "SNOMED-CT", "time_window": None,
                    "value_filter": None, "units": None, "numeric_only": False,
                    "aggregate": "any", "predicate": None}
        if cid == "EXC-02":
            return {"table": "patients", "search_terms": [], "code_system": None,
                    "time_window": None,
                    "value_filter": {"op": ">", "value": 70, "unit": "year"},
                    "units": None, "numeric_only": False, "aggregate": None,
                    "predicate": {"field": "age", "op": ">", "value": 70, "unit": "year"}}
        raise AssertionError(cid)

    @staticmethod
    def _extract():
        f1 = "notes/P1/01_2025-06-01_visit_note.txt"
        f2 = "notes/P1/02_2026-01-01_visit_note.txt"
        return {"criteria": {
            "C-AGE": {"evidence": []},
            "C-BMI": {"evidence": [
                {"file": f1, "quote": "BMI 29.0 kg/m2", "line": 6, "date": "2025-06-01",
                 "record_type": "observation", "value": "29.0", "value_numeric": 29.0, "units": "kg/m2"},
                {"file": f1, "quote": "Earlier chart excerpt (2022-01-01): SBP 190.0 mmHg; BMI 31.0 kg/m2.",
                 "line": 7, "date": "2022-01-01", "record_type": "observation",
                 "value": "31.0", "value_numeric": 31.0, "units": "kg/m2"},
                {"file": f2, "quote": "BMI 29.5 kg/m2", "line": 4, "date": "2026-01-01",
                 "record_type": "observation", "value": "29.5", "value_numeric": 29.5, "units": "kg/m2"},
                # 编造的 quote：必须被 verbatim 校验丢弃，不得影响判定
                {"file": f2, "quote": "BMI 45.0 kg/m2", "line": 4, "date": "2026-01-01",
                 "record_type": "observation", "value": "45.0", "value_numeric": 45.0, "units": "kg/m2"},
            ]},
            "C-SBP": {"evidence": [
                {"file": f1, "quote": "SBP 150.0 mmHg", "line": 6, "date": "2025-06-01",
                 "record_type": "observation", "value": "150.0", "value_numeric": 150.0, "units": "mmHg"},
                {"file": f1, "quote": "SBP 190.0 mmHg", "line": 7, "date": "2022-01-01",
                 "record_type": "observation", "value": "190.0", "value_numeric": 190.0, "units": "mmHg"},
                {"file": f2, "quote": "SBP 120.0 mmHg", "line": 4, "date": "2026-01-01",
                 "record_type": "observation", "value": "120.0", "value_numeric": 120.0, "units": "mmHg"},
            ]},
            "C-HTN": {"evidence": [
                {"file": f1, "quote": "Essential hypertension.", "line": 5, "date": "2025-06-01",
                 "record_type": "condition", "description": "Essential hypertension"},
            ]},
        }}


class TestUnitsAndPredicates(unittest.TestCase):
    def test_normalize_unit(self):
        self.assertEqual(normalize_unit("mmHg"), "mm[Hg]")
        self.assertEqual(normalize_unit(" mm[Hg] "), "mm[Hg]")
        self.assertEqual(normalize_unit("kg/m²"), "kg/m2")
        self.assertEqual(normalize_unit("岁"), "year")
        self.assertIsNone(normalize_unit("  "))
        self.assertEqual(normalize_unit("mg/dL"), "mg/dL")

    def test_norm_predicate(self):
        pred = norm_predicate({"field": "value_numeric", "op": ">=", "value": "30",
                               "unit": "kg/m²"})
        self.assertEqual(pred, {"field": "value_numeric", "op": ">=",
                                "value": 30.0, "unit": "kg/m2"})
        age = norm_predicate({"field": "age", "op": ">", "value": 70, "unit": "years"})
        self.assertEqual(age["unit"], "year")
        val = norm_predicate({"field": "value", "op": "=", "value": "Medicare"})
        self.assertEqual(val, {"field": "value", "op": "=", "value": "Medicare"})
        self.assertIsNone(norm_predicate({"field": "bogus", "op": ">=", "value": 1}))
        self.assertIsNone(norm_predicate({"field": "value_numeric", "op": "~", "value": 1}))
        self.assertIsNone(norm_predicate(None))

    def test_predicate_from_value_filter(self):
        demo = Criterion("C1", "inclusion", "demographic", "年龄≥18")
        self.assertEqual(
            predicate_from_value_filter(demo, {"op": ">=", "value": 18, "unit": "year"}, None),
            {"field": "age", "op": ">=", "value": 18, "unit": "year"})
        obs = Criterion("C2", "inclusion", "observation", "BMI≥30")
        self.assertEqual(
            predicate_from_value_filter(obs, {"op": ">=", "value": 30, "unit": "kg/m2"}, None)["field"],
            "value_numeric")
        med = Criterion("C3", "inclusion", "medication", "lisinopril 处方")
        self.assertIsNone(predicate_from_value_filter(
            med, {"op": ">=", "value": 1, "unit": None}, None))


class TestTextOnlyProtocols(unittest.TestCase):
    def test_protocol_files_are_structure_free(self):
        files = sorted((ROOT / "protocols_text").glob("PROTO-*.json"))
        self.assertGreaterEqual(len(files), 7)
        for path in files:
            proto = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(proto.get("text_only"))
            for crit in proto["criteria"]:
                self.assertEqual(set(crit), {"criterion_id", "kind", "category", "text"})
                self.assertNotRegex(crit["text"], r"LOINC|SNOMED|RxNorm|CVX|8\d{3}-\d|59621000")

    @unittest.skipUnless(DB_PATH.is_file(), "P1 db not present")
    def test_semantic_plan_from_text_only_protocol(self):
        proto = load_protocol(ROOT / "protocols_text" / "PROTO-TRIAL-OBESITY-001.json")
        db = Database(str(DB_PATH))
        synonyms = load_synonyms(str(ROOT / "data/synonyms.json"))
        term = Terminology(db, synonyms=synonyms)
        plan = build_semantic_plan(proto, term, FakeTextLLM())
        by = {p.criterion.criterion_id: p for p in plan.plans}
        self.assertEqual(set(by), {"INC-01", "INC-02", "EXC-01", "EXC-02"})
        self.assertEqual(by["INC-01"].criterion.predicate["field"], "age")
        self.assertEqual(by["INC-02"].criterion.predicate["field"], "value_numeric")
        self.assertEqual(by["INC-02"].criterion.time_window,
                         {"start": "2023-12-15", "end": "2026-12-15"})
        self.assertEqual([c for c, _ in by["INC-02"].concept.codes][0], "39156-5")
        self.assertEqual([c for c, _ in by["EXC-01"].concept.codes][0], "8480-6")


class TestTextNotesMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "notes" / "P1").mkdir(parents=True)
        (root / "registration" / "P1").mkdir(parents=True)
        (root / "notes/P1/01_2025-06-01_visit_note.txt").write_text(NOTE1, encoding="utf-8")
        (root / "notes/P1/02_2026-01-01_visit_note.txt").write_text(NOTE2, encoding="utf-8")
        (root / "registration/P1/01_2025-06-01_registration.txt").write_text(REG, encoding="utf-8")
        cls.notes_dir = root
        cls.docs = load_patient_docs(root, "P1")
        cls.llm = FakeTextLLM()
        if DB_PATH.is_file():
            db = Database(str(DB_PATH))
            synonyms = load_synonyms(str(ROOT / "data/synonyms.json"))
            cls.term = Terminology(db, synonyms=synonyms)
        else:
            cls.term = None
        cls.plan = build_semantic_plan(TEXT_PROTOCOL, cls.term, cls.llm)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_note_loader(self):
        self.assertEqual(list_note_patients(self.notes_dir), ["P1"])
        self.assertEqual([d.path for d in self.docs], [
            "notes/P1/01_2025-06-01_visit_note.txt",
            "notes/P1/02_2026-01-01_visit_note.txt",
            "registration/P1/01_2025-06-01_registration.txt",
        ])
        self.assertEqual([d.date for d in self.docs],
                         ["2025-06-01", "2026-01-01", "2025-06-01"])

    def test_locate_quote_and_verbatim_reject(self):
        doc = self.docs[0]
        loc = _locate_quote(doc.text, "BMI  29.0 kg/m2")
        self.assertEqual(loc, ("BMI 29.0 kg/m2", 5))
        self.assertIsNone(_locate_quote(doc.text, "BMI 45.0 kg/m2"))

    def test_verify_rejects_fabricated_evidence(self):
        p = next(x for x in self.plan.plans if x.criterion.criterion_id == "C-BMI")
        raw = FakeTextLLM._extract()["criteria"]["C-BMI"]["evidence"]
        ev = verify_evidence(p, raw, self.docs, self.term, "2026-12-15")
        values = sorted(e.value_numeric for e in ev)
        self.assertEqual(values, [29.0, 29.5, 31.0])  # 45.0 被丢弃
        self.assertTrue(all(e.row_ref.startswith("notes/P1/") for e in ev))

    def test_run_text_patient_end_to_end(self):
        out = run_text_patient("P1", TEXT_PROTOCOL["protocol_id"], self.plan,
                               self.notes_dir, FakeTextLLM(), as_of="2026-12-15",
                               arm="D", terminology=self.term)
        status = {c["criterion_id"]: c["status"] for c in out["criteria"]}
        self.assertEqual(status, {"C-AGE": "met", "C-BMI": "not_met",
                                  "C-SBP": "not_met", "C-HTN": "met"})
        self.assertEqual(out["decision"], "ineligible")
        for c in out["criteria"]:
            self.assertTrue(c["coverage"]["exhaustive"], c["criterion_id"])
        # 年龄按 y/o + 日期推算：2025-06-01 40 岁 / 2026-01-01 41 岁 → 41–42 岁
        age = next(c for c in out["criteria"] if c["criterion_id"] == "C-AGE")
        self.assertIn("41–42", age["reason"])
        # C-BMI 最新 29.5（2026-01-01），不是 2025 的 29.0，也不是窗外 2022 的 31.0
        bmi = next(c for c in out["criteria"] if c["criterion_id"] == "C-BMI")
        self.assertIn("29.5", bmi["reason"])
        self.assertEqual(len(bmi["evidence"]), 3)
        # 证据带 file:line 与逐字 quote
        ev = bmi["evidence"][0]
        self.assertRegex(ev["row_ref"], r"notes/P1/0[12]_.*\.txt:L\d+$")
        self.assertTrue(ev["extra"]["quote"])

    def test_age_ambiguity_is_insufficient(self):
        # 17 y/o @ 2026-01-01 → 2026-12-15 年龄 17–18，>=18 无法确定 → insufficient
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P2").mkdir(parents=True)
            (root / "notes/P2/01_2026-01-01_visit_note.txt").write_text(
                "VISIT NOTE\n2026-01-01 | Patient ID P2 | 17 y/o M\n", encoding="utf-8")
            plan = build_semantic_plan({
                "protocol_id": "PROTO-AGE", "title": "t", "version": "1", "as_of": "2026-12-15",
                "criteria": [{"criterion_id": "C-AGE", "kind": "inclusion",
                              "category": "demographic", "text": "截至 2026-12-15 年龄至少 18 岁"}],
            }, self.term, FakeTextLLM())
            out = run_text_patient("P2", "PROTO-AGE", plan, root, FakeTextLLM(),
                                   as_of="2026-12-15", terminology=self.term)
            self.assertEqual(out["criteria"][0]["status"], "insufficient")
            self.assertEqual(out["decision"], "pending_review")

    def test_latest_text_value_sql_validation(self):
        crit = Criterion("C1", "inclusion", "observation", "主要保险=Medicare")
        intent = Intent("C1", "observations", time_window={"start": "2023-12-15", "end": "2026-12-15"},
                        aggregate="latest",
                        value_filter={"op": "=", "value": "Medicare", "unit": None})
        base = ("SELECT observation_id, date, value FROM observations "
                "WHERE patient_id = :patient_id AND code IN ('76437-3') "
                "AND date BETWEEN '2023-12-15' AND '2026-12-15' ")
        ok = base + "ORDER BY date DESC, observation_id DESC LIMIT 1"
        self.assertEqual(validate_generated_sql(ok, intent, crit), "")
        bad = (base + "AND value = 'Medicare' ORDER BY date DESC, observation_id DESC LIMIT 1")
        self.assertIn("文本取值", validate_generated_sql(bad, intent, crit))





V2_NOTE1 = """ENCOUNTER RECORD

Patient P9. Date of birth: 1980-01-01. Age at encounter: 44 y/o. Sex: F.

Encounter e1 began 2024-05-01T10:00:00Z; class: wellness.

Diagnosis entry 7: Essential hypertension (disorder) (SNOMED 59621000); onset 2019-01-01; no end recorded by assessment date.

Medication order 9: Hydrochlorothiazide 25 MG Oral Tablet (RxNorm 310798); started 2019-01-01T00:00:00Z; reason Essential hypertension (disorder) (code 59621000).

Observations and measurements

Observation entry 1 on 2024-05-01: Systolic Blood Pressure (LOINC 8480-6) = 120.0 mm[Hg]; type numeric; parsed numeric 120.0; category vital-signs.

Observation entry 2 on 2024-05-01: Body mass index (BMI) [Ratio] (LOINC 39156-5) = 33.0 kg/m2; type numeric; parsed numeric 33.0; category vital-signs.
"""
V2_NOTE2 = """ENCOUNTER RECORD

Patient P9. Date of birth: 1980-01-01. Age at encounter: 42 y/o. Sex: F.

Encounter e0 began 2022-05-01T10:00:00Z; class: wellness.

Observations and measurements

Observation entry 0 on 2022-05-01: Systolic Blood Pressure (LOINC 8480-6) = 170.0 mm[Hg]; type numeric; parsed numeric 170.0; category vital-signs.

Observation entry 3 on 2022-05-01: Body mass index (BMI) [Ratio] (LOINC 39156-5) = 35.0 kg/m2; type numeric; parsed numeric 35.0; category vital-signs.
"""


class V2FakeLLM(FakeTextLLM):
    @staticmethod
    def _extract():
        f1 = "notes/P9/002_2024-05-01_visit_record.txt"
        return {"criteria": {
            "C-AGE": {"evidence": []},
            "C-BMI": {"evidence": [
                {"file": f1,
                 "quote": "Body mass index (BMI) [Ratio] (LOINC 39156-5) = 33.0 kg/m2",
                 "line": 17, "date": "2024-05-01", "record_type": "observation",
                 "value": "33.0", "value_numeric": 33.0, "units": "kg/m2"}]},
            "C-SBP": {"evidence": [
                {"file": f1,
                 "quote": "Systolic Blood Pressure (LOINC 8480-6) = 120.0 mm[Hg]",
                 "line": 15, "date": "2024-05-01", "record_type": "observation",
                 "value": "120.0", "value_numeric": 120.0, "units": "mmHg"}]},
            "C-HTN": {"evidence": [
                {"file": f1,
                 "quote": "Diagnosis entry 7: Essential hypertension (disorder) (SNOMED 59621000)",
                 "line": 7, "date": "2019-01-01", "record_type": "condition",
                 "description": "Essential hypertension"}]},
        }}


class TestCompleteCorpusSupport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "notes/P9").mkdir(parents=True)
        (root / "notes/P9/001_2022-05-01_visit_record.txt").write_text(V2_NOTE2, encoding="utf-8")
        (root / "notes/P9/002_2024-05-01_visit_record.txt").write_text(V2_NOTE1, encoding="utf-8")
        cls.docs = load_patient_docs(root, "P9")
        cls.llm = FakeTextLLM()
        if DB_PATH.is_file():
            db = Database(str(DB_PATH))
            cls.term = Terminology(db, synonyms=load_synonyms(str(ROOT / "data/synonyms.json")))
        else:
            cls.term = None
        cls.plan = build_semantic_plan(TEXT_PROTOCOL, cls.term, cls.llm)
        cls.by = {p.criterion.criterion_id: p for p in cls.plan.plans}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_candidates_filter_record_type_window_and_limit(self):
        cands, stats = retrieve_candidates(self.plan.plans, self.docs, "2026-12-15", self.term)
        self.assertEqual(stats["documents_scanned"], 2)
        # 最新数值条款：只要时间窗内候选（2022 的 170 被剔除；只剩 2024-05-01 的 120）
        sbp = cands["C-SBP"].shown
        self.assertEqual([c[3] for c in sbp], ["2024-05-01"])
        self.assertIn("120.0", sbp[0][2])
        bmi = cands["C-BMI"].shown
        self.assertEqual([c[3] for c in bmi], ["2024-05-01"])
        self.assertIn("33.0", bmi[0][2])
        # 诊断条款：只留 Diagnosis entry，不含药物行 reason 的提及
        htn = cands["C-HTN"].shown
        self.assertEqual(len(htn), 1)
        self.assertIn("Diagnosis entry 7", htn[0][2])
        self.assertNotIn("Medication order", htn[0][2])

    def test_dob_exact_age(self):
        out = run_text_patient("P9", TEXT_PROTOCOL["protocol_id"], self.plan,
                               self.tmp.name, V2FakeLLM(), as_of="2026-12-15",
                               terminology=self.term)
        age = next(c for c in out["criteria"] if c["criterion_id"] == "C-AGE")
        self.assertEqual(age["status"], "met")
        self.assertIn("1980-01-01", age["reason"])
        self.assertIn("46 岁", age["reason"])
        self.assertNotIn("区间", age["reason"])
        # 其余判定与旧格式一致：BMI 33（2024）≥30 met；SBP 120 未命中排除；高血压 met
        status = {c["criterion_id"]: c["status"] for c in out["criteria"]}
        self.assertEqual(status, {"C-AGE": "met", "C-BMI": "met",
                                  "C-SBP": "not_met", "C-HTN": "met"})
        self.assertEqual(out["decision"], "ineligible")
        # 2022 的窗外高值（SBP 170 / BMI 35）不得进入数值条款证据
        for c in out["criteria"]:
            if c["criterion_id"] in ("C-BMI", "C-SBP"):
                for e in c["evidence"]:
                    self.assertNotEqual(e["date"], "2022-05-01")
                    self.assertNotIn("170.0", e.get("value") or "")
                    self.assertNotIn("35.0", e.get("value") or "")

    def test_many_docs_candidates_stay_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P10").mkdir(parents=True)
            for i in range(1, 41):
                d = (date(2024, 1, 1) + timedelta(days=i * 20)).isoformat()
                text = (f"ENCOUNTER RECORD\n\nPatient P10. Date of birth: 1970-01-01.\n\n"
                        f"Observation entry {i} on {d}: Systolic Blood Pressure (LOINC 8480-6) "
                        f"= {100 + i}.0 mm[Hg]; type numeric; parsed numeric {100 + i}.0.\n")
                (root / f"notes/P10/{i:03d}_{d}_visit_record.txt").write_text(text, encoding="utf-8")
            docs = load_patient_docs(root, "P10")
            cands, stats = retrieve_candidates(self.plan.plans, docs, "2026-12-15", self.term)
            self.assertEqual(stats["documents_scanned"], 40)
            sbp = cands["C-SBP"].shown
            self.assertLessEqual(len(sbp), MAX_LATEST_CANDIDATES)
            self.assertTrue(cands["C-SBP"].truncated)
            self.assertEqual(len(cands["C-SBP"].matched), 40)
            dates = [c[3] for c in sbp]
            self.assertEqual(dates, sorted(dates, reverse=True))  # 从新到旧
            self.assertIn("140.0", sbp[0][2])  # 最新一条是 i=40 → 140.0





class NoLLM:
    model = "no-llm"
    usage = {"prompt": 0, "completion": 0}
    calls = 0

    def chat_json(self, *a, **k):
        raise AssertionError("deterministic text path should not call LLM")


ENC_NOTE = """ENCOUNTER RECORD

Patient P2. Date of birth: 1980-01-01. Age at encounter: 45 y/o. Sex: F.

Encounter e1 began 2025-06-01T10:00:00Z; class: emergency; recorded as Emergency visit.

Encounter e3 began 2025-07-01T10:00:00Z; class: wellness; recorded as General examination.

Encounter e2 began 2022-01-01T10:00:00Z; class: emergency; recorded as old Emergency visit.
"""


def _enc_plan(proto_id="PROTO-ENC-TEST"):
    tw = {"start": "2024-12-15", "end": "2026-12-15"}
    pred = {"field": "encounter_class", "op": "=", "value": "emergency"}
    crit = Criterion("C-ENC", "exclusion", "temporal",
                     "2024-12-15 至 2026-12-15 有至少一次急诊就诊记录", time_window=tw, predicate=pred)
    intent = Intent("C-ENC", "encounters", time_window=tw, predicate=pred)
    return PlanResult([CriterionPlan(crit, intent, Concept("C-ENC", "", []), "")])


class TestEncounterClassText(unittest.TestCase):
    def test_retrieve_parse_and_adjudicate_encounter_class(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P2").mkdir(parents=True)
            (root / "notes/P2/001_2025-06-01_visit_record.txt").write_text(ENC_NOTE, encoding="utf-8")
            docs = load_patient_docs(root, "P2")
            plan = _enc_plan()
            retr, stats = retrieve_candidates(plan.plans, docs, "2026-12-15", None)
            r = retr["C-ENC"]
            self.assertEqual(len(r.matched), 1)          # 窗外 2022 的 emergency 被过滤
            self.assertIn("2025-06-01", r.matched[0][2])
            ev = parse_structured_candidates(plan.plans[0], r.shown, "2026-12-15")
            self.assertEqual(len(ev), 1)
            self.assertEqual(ev[0].extra["encounter_class"], "emergency")
            self.assertEqual(ev[0].date, "2025-06-01")
            self.assertEqual(ev[0].table, "encounters")
            out = run_text_patient("P2", "PROTO-ENC-TEST", plan, root, NoLLM(),
                                   as_of="2026-12-15", arm="D")
            self.assertEqual(out["criteria"][0]["status"], "met")
            self.assertEqual(out["decision"], "ineligible")
            self.assertTrue(out["criteria"][0]["coverage"]["exhaustive"])

    def test_encounter_class_not_met_when_only_out_of_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P2").mkdir(parents=True)
            (root / "notes/P2/001_2022-01-01_visit_record.txt").write_text(
                "ENCOUNTER RECORD\n\nPatient P2. Date of birth: 1980-01-01.\n\n"
                "Encounter e2 began 2022-01-01T10:00:00Z; class: emergency; recorded as old.\n",
                encoding="utf-8")
            out = run_text_patient("P2", "PROTO-ENC-TEST", _enc_plan(), root, NoLLM(),
                                   as_of="2026-12-15", arm="D")
            self.assertEqual(out["criteria"][0]["status"], "not_met")
            self.assertTrue(out["criteria"][0]["coverage"]["exhaustive"])


FP_NOTE = """ENCOUNTER RECORD

Patient P9. Date of birth: 1980-01-01. Age at encounter: 46 y/o. Sex: F.

Encounter e1 began 2026-01-01T10:00:00Z; class: emergency; recorded as visit.

Encounter e2 began 2025-05-01T10:00:00Z; class: wellness; recorded as visit.

Diagnosis entry 7: Essential hypertension (disorder) (SNOMED 59621000); onset 2023-01-01; no end recorded.

Medication order 9: lisinopril 10 MG Oral Tablet (RxNorm 314076); started 2025-04-01T00:00:00Z; no end recorded.

Observations and measurements

Observation entry 1 on 2026-01-01: Systolic Blood Pressure (LOINC 8480-6) = 135.0 mm[Hg]; type numeric; parsed numeric 135.0.

Observation entry 2 on 2025-01-01: Systolic Blood Pressure (LOINC 8480-6) = 125.0 mm[Hg]; type numeric; parsed numeric 125.0.

Observation entry 3 on 2026-01-01: Body mass index (BMI) [Ratio] (LOINC 39156-5) = 31.0 kg/m2; type numeric; parsed numeric 31.0.

Observation entry 4 on 2025-01-01: Body mass index (BMI) [Ratio] (LOINC 39156-5) = 30.0 kg/m2; type numeric; parsed numeric 30.0.

Observation entry 5 on 2026-01-01: Primary insurance (LOINC 76437-3) = Medicare; type text; category survey.
"""


class TestFixedTextBaseline(unittest.TestCase):
    def test_fixed_text_bp_trend_and_insurance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P9").mkdir(parents=True)
            (root / "notes/P9/001_2026-01-01_visit_record.txt").write_text(FP_NOTE, encoding="utf-8")
            bp = load_protocol(ROOT / "protocols_text/PROTO-HARD-BP-TREND-001.json")
            out = run_fixed_text_patient("P9", bp, root)
            st = {c["criterion_id"]: c["status"] for c in out["criteria"]}
            # 年龄 46>=40 met；最近两次 SBP (135+125)/2=130 >=130 met；最新 135<180 not_met；
            # 窗内 emergency -> met（排除命中）→ ineligible
            self.assertEqual(st, {"INC-01": "met", "INC-02": "met",
                                  "EXC-01": "not_met", "EXC-02": "met"})
            self.assertEqual(out["decision"], "ineligible")
            self.assertEqual(out["arm"], "S")
            self.assertTrue(all(c["coverage"]["exhaustive"] for c in out["criteria"]))
            for c in out["criteria"]:
                self.assertTrue(all(e.get("extra", {}).get("quote") for e in c["evidence"]))
            ins = load_protocol(ROOT / "protocols_text/PROTO-HARD-INSURANCE-001.json")
            out2 = run_fixed_text_patient("P9", ins, root)
            st2 = {c["criterion_id"]: c["status"] for c in out2["criteria"]}
            self.assertEqual(st2, {"INC-01": "met", "INC-02": "met",
                                   "INC-03": "met", "EXC-01": "not_met"})
            self.assertEqual(out2["decision"], "eligible")  # 无住院记录


class TestTextCoverageGate(unittest.TestCase):
    @staticmethod
    def _plan():
        tw = {"start": "2023-12-15", "end": "2026-12-15"}
        pred = {"field": "value_numeric", "op": ">=", "value": 140, "unit": "mm[Hg]"}
        crit = Criterion("C-SBP", "exclusion", "observation",
                         "2023-12-15 至 2026-12-15 最新收缩压 ≥140 mmHg",
                         time_window=tw, predicate=pred)
        intent = Intent("C-SBP", "observations", search_terms=["systolic blood pressure"],
                        code_system="LOINC", time_window=tw, predicate=pred,
                        aggregate="latest", units="mm[Hg]")
        return PlanResult([CriterionPlan(crit, intent,
                                         Concept("C-SBP", "systolic blood pressure",
                                                 [("8480-6", "LOINC")]), "")])

    def test_c_nonexhaustive_vs_d_supplements(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P11").mkdir(parents=True)
            for i in range(10):
                d = (date(2025, 1, 1) + timedelta(days=i * 20)).isoformat()
                text = ("ENCOUNTER RECORD\n\nPatient P11. Date of birth: 1980-01-01.\n\n"
                        f"Observation entry {i + 1} on {d}: Systolic Blood Pressure (LOINC 8480-6) "
                        "= 100.0 mm[Hg]; type numeric; parsed numeric 100.0.\n")
                (root / f"notes/P11/{i + 1:03d}_{d}_visit_record.txt").write_text(text, encoding="utf-8")
            plan = self._plan()
            retr, _ = retrieve_candidates(plan.plans, load_patient_docs(root, "P11"),
                                          "2026-12-15", None)
            self.assertTrue(retr["C-SBP"].truncated)
            self.assertEqual(len(retr["C-SBP"].matched), 10)
            # C：无覆盖门，候选截断 → coverage.exhaustive=false（负向结论为覆盖违规）
            c_out = run_text_patient("P11", "PROTO-GATE", plan, root, NoLLM(),
                                     as_of="2026-12-15", arm="C")
            c_cov = c_out["criteria"][0]["coverage"]
            self.assertEqual(c_out["criteria"][0]["status"], "not_met")
            self.assertFalse(c_cov["exhaustive"])
            self.assertTrue(c_cov["search_scope"]["truncated"])
            self.assertEqual(c_cov["search_scope"]["supplements"], [])
            # D：覆盖门补查（展开到全部命中行）→ exhaustive=true 且记录补查过程
            d_out = run_text_patient("P11", "PROTO-GATE", plan, root, NoLLM(),
                                     as_of="2026-12-15", arm="D")
            d_cov = d_out["criteria"][0]["coverage"]
            self.assertEqual(d_out["criteria"][0]["status"], "not_met")
            self.assertTrue(d_cov["exhaustive"])
            self.assertTrue(d_cov["search_scope"]["supplements"])
            self.assertIn("expand_candidates", d_cov["search_scope"]["supplements"][0])
            self.assertTrue(d_out["trace"]["gate"])

    def test_coverage_scope_records_docs_and_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes/P12").mkdir(parents=True)
            (root / "notes/P12/001_2025-01-01_visit_record.txt").write_text(
                "ENCOUNTER RECORD\n\nPatient P12. Date of birth: 1980-01-01.\n\n"
                "Observation entry 1 on 2025-01-01: Systolic Blood Pressure (LOINC 8480-6) "
                "= 120.0 mm[Hg]; type numeric; parsed numeric 120.0.\n", encoding="utf-8")
            out = run_text_patient("P12", "PROTO-GATE", self._plan(), root, NoLLM(),
                                   as_of="2026-12-15", arm="D")
            scope = out["criteria"][0]["coverage"]["search_scope"]
            self.assertEqual(scope["documents_total"], 1)
            self.assertEqual(scope["documents_searched"], 1)
            self.assertEqual(scope["window"], {"start": "2023-12-15", "end": "2026-12-15"})
            self.assertIn("不代表患者病历本身完整", scope["scope_note"])


if __name__ == "__main__":
    unittest.main()
