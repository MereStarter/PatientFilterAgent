import unittest
from dataclasses import replace
from src.agent.event_gate import apply_event_gate, link_sources
from src.agent.state import Concept, Coverage, Criterion, Evidence, Intent
from src.agent.notes import NoteDoc
from src.agent.loop import CriterionPlan, LeafPlan
from src.agent.logic_eval import adjudicate_leaf


def obs(ref, value=120, text="check", file="chart.txt", **kwargs):
    e = Evidence("sbp","observations","","",ref,code="bp",date="2026-01-01",
                 value_numeric=value,units="mmHg",extra={"file":file,"quote":text})
    return replace(e, **kwargs)


class EventTests(unittest.TestCase):
    def setUp(self):
        self.base = obs("a")
        self.outside = obs("b",185,"same cuff acquisition as chart","outside.txt")
        self.header = {"outside.txt":"Report for the acquisition in chart.txt",
                       "summary.txt":"Archived extract"}

    def test_pointer_with_copy(self):
        copy = obs("c",185,"same cuff acquisition as chart","summary.txt")
        for rows in ([copy,self.base,self.outside],[self.outside,self.base,copy]):
            kept, groups, log = link_sources(rows,self.header)
            self.assertEqual(len(kept),2)
            self.assertEqual(groups,[("a","b")])
            self.assertEqual(log["duplicate_of"],{"c":"b"})
            self.assertTrue(log["events"][0]["cross_file"])

    def test_no_inferred_link_from_day_or_value(self):
        rows = [self.base,obs("x",120,file="other.txt"),obs("c",156,"measured again")]
        kept, groups, _ = link_sources(rows,{})
        self.assertEqual((len(kept),groups),(3,[]))

    def test_different_measurements(self):
        for q in ("repeat reading","not the same reading","independent reading"):
            _, groups, _ = link_sources([self.base,obs("x",140,q,"outside.txt")],self.header)
            self.assertFalse(groups)

    def test_wrong_target(self):
        for changed in [replace(self.base,code="other"),replace(self.base,units="kg"),
                        replace(self.base,date="2026-02-01"),obs("a",file="other.txt")]:
            _, groups, trace = link_sources([changed,self.outside],self.header)
            self.assertFalse(groups)
            self.assertEqual(trace["unresolved"],["b"])

    def test_ambiguous_source(self):
        _, groups, log = link_sources([self.base,obs("c",125),self.outside],self.header)
        self.assertFalse(groups)
        self.assertEqual(log["unresolved"],["b"])

    def test_ids(self):
        rows = [obs("a",105,"Acquisition ID: xyz"),obs("b",172,"Acquisition ID: xyz","out.txt"),
                obs("c",170,"Acquisition ID: aaa","other.txt")]
        _, groups, _ = link_sources(rows,{})
        self.assertEqual(groups,[("a","b")])

    def test_copies_without_primary(self):
        kept, groups, trace = link_sources([obs("a",file="summary.txt"),
                                           obs("x",file="summary.txt")],self.header)
        self.assertEqual(len(kept),1)
        self.assertFalse(groups)
        self.assertEqual(trace["sources"]["a"]["source"],"copy")

    def test_distinct_day_kept(self):
        kept,_,_ = link_sources([self.base,obs("x",file="summary.txt",date="2026-01-02")],self.header)
        self.assertEqual(len(kept),2)

    def test_same_id_agreement(self):
        kept,groups,trace = link_sources([obs("a",103,"Sample ID X1"),obs("b",103,"Sample ID X1","b.txt")],{})
        self.assertEqual((len(kept),groups),(1,[]))
        self.assertEqual(trace["duplicate_of"],{"b":"a"})

    def test_any_high_needs_independent_source(self):
        crit = Criterion("X", "exclusion", "observation", "any result above threshold",
                         predicate={"field":"value_numeric_any","op":">=","value":170,"unit":"mmHg"})
        intent, concept = Intent("X","observations"), Concept("X","pressure",[("bp","LOINC")])
        leaf = LeafPlan("X","X",crit,intent,concept)
        plan = CriterionPlan(crit,intent,concept,"",None,[leaf])
        cov = Coverage("X",True)
        docs = [NoteDoc(path,"notes","2026-01-01",text) for path,text in self.header.items()]
        docs.append(NoteDoc("chart.txt","notes","2026-01-01","Check"))
        rows = [self.base,self.outside,obs("c",185,"same cuff acquisition as chart","summary.txt")]
        for with_repeat in (False, True):
            if with_repeat:
                rows.append(obs("d",191,"independent reading","chart.txt"))
            initial = adjudicate_leaf(leaf,rows,cov,"2026-02-01")
            s = dict(docs=docs, plans=[plan],plan_leaves={"X":["X"]},leaf_by_id={"X":leaf},
                     evidence_map={"X":rows},coverage_map={"X":cov},as_of="2026-02-01",
                     adjud_map={"X":initial})
            answers,audit = apply_event_gate(s,use_gate=True)
            self.assertEqual(answers["X"].status,"met" if with_repeat else "insufficient")
            self.assertEqual(len(audit["X"]["worlds"]),2)
            self.assertEqual(len(s["evidence_map"]["X"]),3 + int(with_repeat))
