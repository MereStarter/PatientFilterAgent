"""Main CLI routing, real retrieval, and offline/online boundaries."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.agent import run
from src.agent.note_cache import OfflineClient, frozen_inputs
from src.agent.protocol import load_protocol

ROOT = Path(__file__).resolve().parents[1]
R1 = ROOT / "protocols_realistic/PROTO-HARD-BP-TREND-R1.json"


class EventCLITests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.patient = self.root / "notes/sample"
        self.patient.mkdir(parents=True)
        self.out = self.root / "out.jsonl"
        (self.patient/"chart.txt").write_text(
            "Date of birth: 1970-01-01\n2026-11-10 Systolic Blood Pressure: 115 mm[Hg].\n",
            encoding="utf8")
        (self.patient/"other.txt").write_text(
            "Outside report for the acquisition in chart.txt\n"
            "2026-11-10 same cuff acquisition: Systolic Blood Pressure: 185 mm[Hg].\n",
            encoding="utf8")
        self.notes = ["--notes-dir", str(self.root), "--patient", "sample"]
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def cli(self, *flags, protocol=R1):
        return run.main(["--protocol", str(protocol), "--out", str(self.out), *flags])

    def screen(self, *flags):
        with patch.object(run, "LLMClient", side_effect=AssertionError("must stay offline")):
            self.assertEqual(self.cli(*self.notes, "--offline", *flags), 0)
        return json.loads(self.out.read_text(encoding="utf8"))

    def test_default_d_and_t_alias(self):
        row = self.screen()
        self.assertEqual(row["arm"], "D++")
        self.assertTrue(row["trace"]["gate"])
        self.assertTrue(row["trace"]["offline"])
        self.assertNotIn("paired_shared_initial", row["trace"])
        self.assertEqual(row["trace"]["model_calls"], 0)
        c = next(c for c in row["criteria"] if c["criterion_id"] == "EXC-01")
        self.assertEqual(c["status"], "insufficient")
        event = row["trace"]["event_audit"]["EXC-01"]["leaves"]["EXC-01"]["events"][0]
        self.assertTrue(event["cross_file"])
        self.assertEqual(row, self.screen("--arm", "D"))
        self.assertEqual(row, self.screen("--arm", "T"))

    def test_c_never_runs_supplement_and_d_deduplicates_after_expansion(self):
        for i in range(16):
            (self.patient/f"z{i}.txt").write_text(
                "Archived extract\n2026-11-10 same cuff acquisition: Systolic Blood Pressure: 185 mm[Hg].\n",
                encoding="utf8")
        with patch("src.agent.event_gate._supplement_state", side_effect=AssertionError("C expanded")):
            c = self.screen("--arm","C")
        self.assertEqual(c["arm"], "C++")
        self.assertFalse(c["trace"]["gate"])
        self.assertFalse(c["trace"]["supplements"])
        self.assertIn("event_audit", c["trace"])
        d = self.screen()
        self.assertTrue(d["trace"]["supplements"])
        leaf = d["trace"]["event_audit"]["EXC-01"]["leaves"]["EXC-01"]
        self.assertEqual(len(leaf["duplicate_of"]),16)
        self.assertEqual(len(leaf["used"]),2)
        self.assertEqual(next(x["status"] for x in d["criteria"] if x["criterion_id"]=="EXC-01"),
                         "insufficient")

    def test_legacy_runs_original_cd_not_plus_variants(self):
        with patch.object(run, "run_event_patient", side_effect=AssertionError("unexpected event gate")):
            for arm in ("C","D","T"):
                row = self.screen("--legacy","--arm",arm)
                self.assertEqual(row["arm"], "C" if arm=="C" else "D")
                self.assertEqual(row["trace"]["gate"], arm!="C")
                self.assertNotIn("event_audit", row["trace"])
                self.assertNotIn("consistency_audit", row["trace"])
                self.assertEqual(next(c["status"] for c in row["criteria"] if c["criterion_id"]=="EXC-01"),
                                 "met")

    def test_online_planning_uses_selected_model_and_term_db(self):
        plan, terms = frozen_inputs(load_protocol(R1))
        with (patch.object(run,"LLMClient",return_value=OfflineClient()) as client,
              patch.object(run,"Database") as db,
              patch.object(run,"Terminology",return_value=terms),
              patch.object(run,"build_semantic_plan",return_value=plan) as planner):
            self.assertEqual(self.cli(*self.notes,"--model","demo","--db","test.sqlite"),0)
            db.assert_called_once_with("test.sqlite")
            client.assert_called_with(model="demo")
            planner.assert_called_once()
        row = json.loads(self.out.read_text(encoding="utf8"))
        self.assertEqual(row["arm"],"D++")
        self.assertFalse(row["trace"]["offline"])
        self.assertIn("event_audit",row["trace"])

    def test_offline_rejects_changed_protocol(self):
        spec = load_protocol(R1)
        spec["criteria"][0]["text"] += " amended"
        path = self.root/"changed.json"
        path.write_text(json.dumps(spec),encoding="utf8")
        self.assertEqual(self.cli(*self.notes,"--offline",protocol=path),2)
        self.assertFalse(self.out.exists())

    def test_no_online_fallback(self):
        with patch("src.agent.notes.parse_structured_candidates",return_value=[]), \
             patch.object(run,"LLMClient",side_effect=AssertionError("network client created")):
            self.assertEqual(self.cli(*self.notes,"--offline"),2)
        self.assertEqual(self.out.read_text(encoding="utf8"),"")

    def test_unsupported_combinations(self):
        for flags in (["--legacy"],["--offline"],["--arm","T"],
                      [*self.notes,"--offline","--model","demo"],
                      [*self.notes,"--arm","S","--legacy"],[*self.notes,"--arm","S","--offline"]):
            with self.subTest(flags=flags), self.assertRaises(SystemExit) as exc:
                self.cli(*flags)
            self.assertEqual(exc.exception.code,2)
        self.assertFalse(self.out.exists())

    def test_fixed_notes_requires_neither_database_nor_model(self):
        with (patch.object(run,"Database",side_effect=AssertionError("unexpected db")),
              patch.object(run,"LLMClient",side_effect=AssertionError("unexpected model"))):
            self.assertEqual(self.cli(*self.notes,"--arm","S",
                                      protocol=ROOT/"protocols_text/PROTO-TRIAL-HTN-001.json"),0)
        self.assertEqual(json.loads(self.out.read_text(encoding="utf8"))["arm"],"S")

    def test_sql_dispatch_still_defaults_to_d(self):
        with (patch.object(run,"Database"),patch.object(run,"Terminology"),
              patch.object(run,"LLMClient"),patch.object(run,"build_plan"),
              patch.object(run,"run_patient",return_value={"decision":"eligible"}) as sql):
            self.assertEqual(self.cli("--patient","sample"),0)
            self.assertIs(sql.call_args.args[-1],run.ARM_CONFIGS["D"])
