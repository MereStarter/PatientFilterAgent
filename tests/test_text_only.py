"""text-only 协议与自由文本病历（notes）模式测试（FakeLLM，离线）。"""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from src.agent.decompose import norm_predicate, predicate_from_value_filter
from src.agent.loop import CriterionPlan, PlanResult, build_semantic_plan
from src.agent.notes import (list_note_patients, load_patient_docs,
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
        self.assertEqual(len(files), 4)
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
                               arm="T", terminology=self.term)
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


if __name__ == "__main__":
    unittest.main()
