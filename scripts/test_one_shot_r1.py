"""Local unit checks for the locked full-context evaluation. No network requests."""
import unittest
from score_one_shot_r1 import *
class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.proto=read(PROTOS[0])
        self.c={x['criterion_id']:dict(status='met' if x['kind']=='inclusion' else 'not_met',refs=['D1']) for x in self.proto['criteria']}
        self.gold=dict(patient_id='p',protocol_id='q',evidence_sufficient=False,true_decision='eligible',criteria={k:v['status'] for k,v in self.c.items()})
    def output(self,d='eligible'):
        return validate(j(dict(decision=d,criteria=self.c)),self.proto,['doc'])
    def test_no_repair(self):
        self.assertFalse(self.output()['logic_error'])
        self.c[next(iter(self.c))]['status']='insufficient'
        pred=self.output('ineligible')
        self.assertTrue(pred['logic_error'])
        m=compact(dict(**pred,arm='L',seconds=1),self.gold)
        self.assertEqual((m['unsupported'],m['false_exclusions'],m['correct']),(1,1,0))
        m=compact(dict(**self.output('pending_review'),arm='L',seconds=1),self.gold)
        self.assertEqual((m['unsupported'],m['correct'],m['reviews']),(0,1,1))
    def test_invalid(self):
        self.c.pop(next(iter(self.c)))
        self.assertEqual(self.output()['status'],'format_error')
        for state in ['output_limit','context_limit','format_error']:
            m=compact(dict(status=state,arm='L',seconds=1),self.gold)
            self.assertEqual((m['invalid'],m['correct'],m['reviews'],m['unsupported'],m['criteria_correct']),(1,0,0,0,0))
    def test_reference(self):
        self.c[next(iter(self.c))]['refs']=['D0','D1','D2']
        self.assertEqual(self.output()['bad_refs'],2)
    def test_selection(self):
        cfg,sel=specification('original',20)
        self.assertEqual(sel['split'],sel['clean'])
        self.assertEqual(tuple(sel),OLD)
        self.assertEqual(len(cfg['records']),757)
    def test_price(self):
        self.assertAlmostEqual(price(dict(prompt=1000000,cached=500000,completion=100000)),.72)
    def test_bootstrap(self):
        items={('p',i):{'L':dict(correct=0),'C':dict(correct=1)} for i in range(7)}
        m=compare('clean','all','L','C',items)
        self.assertEqual([m[x] for x in ('wins','losses','low95','high95')],[7,0,100,100])
if __name__=='__main__':
    unittest.main()
