"""Offline scoring of R1 one-shot and sealed comparators. No API access."""
from batch_one_shot_r1 import *
from r1_frozen import metrics
import statistics
ARMS=('L','C','D','C++','D++','S')
FIELDS=('correct','criteria','criteria_correct','missing','unsupported','eligible','false_exclusions','reviews','unnecessary_reviews','sufficient_correct')
def save(path,rows):
    with path.open('w',encoding='utf-8-sig',newline='') as fp:
        w=csv.DictWriter(fp,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
def compact(r,t):
    ll=r['arm']=='L'
    valid=r.get('status','ok')=='ok'
    actual=r['decision'] if valid else 'invalid'
    statuses=({i:v['status'] for i,v in r.get('criteria',{}).items()} if ll else
              {v['criterion_id']:v['status'] for v in r['criteria']})
    if valid:assert set(statuses)==set(t['criteria'])
    missing=int(not t['evidence_sufficient'])
    eligible=int(t['true_decision']=='eligible')
    expected='pending_review' if missing else t['true_decision']
    review=int(actual=='pending_review')
    errors=[k for k,v in t['criteria'].items() if statuses.get(k)!=v]
    return dict(patient=t['patient_id'],protocol=t['protocol_id'],arm=r['arm'],expected=expected,decision=actual,
                correct=int(expected==actual),criteria=len(t['criteria']),criteria_correct=len(t['criteria'])-len(errors),
                missing=missing,unsupported=missing*int(actual in ('eligible','ineligible')),eligible=eligible,
                false_exclusions=eligible*int(actual=='ineligible'),reviews=review,unnecessary_reviews=(1-missing)*review,
                sufficient_correct=(1-missing)*int(expected==actual),invalid=int(not valid),invalid_missing=missing*int(not valid),
                false_approvals=int(not eligible and actual=='eligible'),inconsistent=int(r.get('logic_error',0)),
                invalid_refs=r.get('bad_refs',0),ms=r['seconds']*1000 if ll else r['experiment_ms'],wrong=' '.join(errors))
def compare(l,s,x,y,items):
    d=collections.Counter()
    wins=losses=0
    for (p,q),row in sorted(items.items()):
        delta=row[y]['correct']-row[x]['correct']
        d[p]+=delta
        wins+=int(delta>0);losses+=int(delta<0)
    rng=random.Random(20261229)
    vals=list(d.values())
    n=len(items)
    b=sorted(100*sum(rng.choices(vals,k=len(vals)))/n for _ in range(5000))
    return dict(level=l,scope=s,comparison=y+' vs '+x,n=n,patients=len(d),wins=wins,losses=losses,
                delta_pp=100*(wins-losses)/n,low95=b[124],high95=b[4874])
def data(level,patients):
    path=FROZEN/level/'outputs.jsonl.gz'
    ref=read(FROZEN/level/'run.json')
    gold=inputs(level)[1]
    assert sha(path)==ref['outputs'] and sha(gold)==ref['gold']
    truth={(t['patient_id'],t['protocol_id']):t for t in read(gold)['records'] if t['patient_id'] in patients}
    assert len(truth)==len(patients)*7
    items={k:{} for k in truth}
    with gzip.open(path,'rt',encoding='utf-8') as f:
        for r in map(json.loads,f):
            k=(r['patient_id'],r['protocol_id'])
            if k not in truth:continue
            assert r['arm'] not in items[k]
            items[k][r['arm']]=compact(r,truth[k])
    assert all(set(x)==set(ARMS[1:]) for x in items.values())
    return items,truth
def score(mode,n,check=False):
    conf,selected=specification(mode,n)
    stamp=f'{mode}_{n}'
    if not check:
        plan=read(DEST/(stamp+'.json'))
        assert plan['selection']==selected and plan['design_sha']==sha(DEST/'design.json')
    with (FROZEN/'summary.csv').open(encoding='utf-8-sig') as f:
        ref={(r['level'],r['scope'],r['arm']):r for r in csv.DictReader(f)}
    archived={}
    if not check and (DEST/'raw.jsonl.gz').is_file():
        with gzip.open(DEST/'raw.jsonl.gz','rt',encoding='utf-8') as f:
            for r in map(json.loads,f):
                key=(r['corpus'],r['protocol_id'])
                assert key not in archived
                archived[key]=r
        assert len(archived)==3248
    rows=[];deltas=[];pairs=[];cost={};details=[]
    protos={p.stem:read(p) for p in PROTOS}
    for level,patients in selected.items():
        items,truth=data(level,patients)
        if not check:
            for k,v in conf['records'].items():
                pid=v['pid']
                if pid not in patients or level not in v['levels']:continue
                text=gzip.decompress((CACHE/'text'/(k+'.gz')).read_bytes()).decode()
                assert h(text)==k
                for q,proto in protos.items():
                    r=archived[k,q] if archived else read(DEST/'raw'/(k+'_'+q+'.json'))
                    assert (r['corpus'],r['patient_id'],r['protocol_id'],r['arm'])==(k,pid,q,'L')
                    assert r['input_sha']==h(j(payload(text,proto)))
                    if r['status']=='ok':
                        parsed=validate(r['raw'],proto,range(v['docs']))
                        assert all(r[f]==x for f,x in parsed.items())
                    else:assert r['status'] in ('context_limit','output_limit','format_error')
                    cost[k,q]=r
                    val=compact(r,truth[pid,q])
                    items[pid,q]['L']=val
                    details.append(dict(level=level,**val,status=r['status'],corpus=k))
        arms=ARMS[1:] if check else ARMS
        for (p,q),d in sorted(items.items()):
            pairs.append(dict(level=level,patient=p,protocol=q,expected=d['C']['expected'],**{a:d[a]['decision'] for a in arms}))
        for scope in ['all','P1','hard',*protos]:
            sub={k:v for k,v in items.items() if scope in ('all',k[1],'hard' if k[1].startswith('PROTO-HARD-') else 'P1')}
            for arm in arms:
                m=metrics(level,scope,arm,[x[arm] for x in sub.values()])
                if arm!='L' and n==106:
                    for col in ('n',*FIELDS):assert int(ref[level,scope,arm][col])==m[col],(level,scope,arm,col)
                rows.append(m)
                if scope=='all':print(level,arm,m['correct'],m['n'],m['unsupported'],m['invalid'],flush=True)
            if scope in ('all','P1','hard') and not check:
                for x,y in [('L','C'),('L','C++'),('L','D++'),('C','D'),('C++','D++'),('D','D++')]:
                    deltas.append(compare(level,scope,x,y,sub))
    if check:return
    out=DEST/stamp
    out.mkdir(exist_ok=True)
    save(out/'summary.csv',rows)
    save(out/'paired_deltas.csv',deltas)
    save(out/'paired.csv',pairs)
    save(out/'one_shot_details.csv',details)
    stats=dict(cases=len(pairs),unique=len(cost),status=dict(collections.Counter(r['status'] for r in cost.values())),
               model=dict(collections.Counter(r.get('model') for r in cost.values())),
               **{k:sum(r.get(k,0) for r in cost.values()) for k in ('prompt','cached','completion')},
               median_seconds=statistics.median(r['seconds'] for r in cost.values()),
               estimate_cny=round(sum(price(r) for r in cost.values()),6))
    write(out/'usage.json',stats)
    print(stats)
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=PROFILES)
    ap.add_argument('patients',type=int,choices=range(1,107),metavar='1..106')
    ap.add_argument('--check-frozen',action='store_true')
    a=ap.parse_args()
    score(a.mode,a.patients,a.check_frozen)
