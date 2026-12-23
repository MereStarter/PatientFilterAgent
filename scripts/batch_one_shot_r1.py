"""Run the locked patient-level L baseline with caching, accounting and resumable checkpoints."""
from run_one_shot_r1 import *
PROFILES={'original':OLD,'145':('clean','heavy','split')}
def price(r):
    return (0.8*r.get('prompt',0)-0.7*r.get('cached',0)+2.7*r.get('completion',0))/1e6
def specification(mode,n):
    conf=read(DEST/'design.json')
    assert SYS==conf['system'] and END==conf['end'] and PARAMS==conf['params']
    assert {p.stem:sha(p) for p in PROTOS}==conf['protocols']
    selected={}
    rank=lambda p:h('oneshot-20261223:'+p)
    for level in PROFILES[mode]:
        pts=sorted((x['pid'] for x in conf['records'].values() if level in x['levels']),key=rank)
        assert len(set(pts))==106
        selected[level]=pts[:n]
    return conf,selected
def run(mode,n,budget,workers):
    assert 0<n<=106 and 0<workers<=32 and budget>0
    freeze()
    if (DEST/'raw.jsonl.gz').exists():
        raise RuntimeError('Published outputs already exist. Use score_one_shot_r1.py for offline scoring.')
    conf,selected=specification(mode,n)
    stamp=f'{mode}_{n}'
    target=DEST/(stamp+'.json')
    plan=dict(selection=selected,design_sha=sha(DEST/'design.json'),unit='one patient one protocol',seed='oneshot-20261223',code=h(Path(__file__).with_name('run_one_shot_r1.py').read_text(encoding='utf-8')),score='raw three-state decision, no repair; invalid outputs counted incorrect; coverage reported separately')
    if target.exists():assert read(target)==plan
    else:write(target,plan)
    c=account()
    dest=DEST/'raw';dest.mkdir(exist_ok=True)
    cache=collections.Counter()
    for f in list(dest.glob('*.json'))+list((DEST/'pilot').glob('*.json')):
        r=read(f);cache['cost']+=price(r);cache['prior']+=1
    log=DEST/'requests.jsonl'
    if log.exists():
        for line in log.read_text(encoding='utf-8').splitlines():
            if line:cache['uncertain']+=json.loads(line).get('uncertain',0)
    lock=threading.Lock(); stop=threading.Event()
    tasks=[]
    for k,v in conf['records'].items():
        levels=[l for l in v['levels'] if v['pid'] in selected.get(l,[])]
        if levels:tasks.append((k,v,levels))
    order=['split','new_stress','clean','new_style','new_base','heavy','light','v1']
    tasks.sort(key=lambda t:(min(selected[l].index(t[1]['pid']) for l in t[2]),min(order.index(l) for l in t[2])))
    def note():
        print(datetime.datetime.now().isoformat(timespec='seconds'),dict(cache),flush=True)
    print('target',stamp,'unique requests',len(tasks)*7,'max estimate CNY',budget,flush=True);note()
    def job(t):
        k,v,levels=t
        if stop.is_set():return
        files=[(p,dest/(k+'_'+p.stem+'.json')) for p in PROTOS]
        if all(path.exists() for _,path in files):return
        text=gzip.decompress((CACHE/'text'/(k+'.gz')).read_bytes()).decode()
        assert h(text)==k
        paths=range(v['docs'])
        for p,path in files:
            if path.exists():continue
            proto=read(p)
            # Estimate reserves an uncached charge even for the six follow-up protocols.
            reserve=((len(text.encode())+7500)*.8+1400*2.7)/1e6
            for attempt in range(9):
                if stop.is_set() or (CACHE/'pause').exists():stop.set();return
                with lock:
                    if cache['cost']+cache['uncertain']+cache['reserved']+reserve>budget:
                        print('budget guard',flush=True);stop.set();return
                    cache['reserved']+=reserve
                r=infer(c,text,paths,proto)
                status=r['status']
                with lock:
                    cache['reserved']-=reserve
                    cache[status]+=1
                    cache['cost']+=price(r)
                    for x in ['prompt','cached','completion']:cache[x]+=r.get(x,0)
                    unknown=reserve if status=='network_error' else 0
                    cache['uncertain']+=unknown
                    with log.open('a',encoding='utf8') as f:f.write(j(dict(time=time.time(),corpus=k,protocol=p.stem,status=status,seconds=r['seconds'],uncertain=unknown,code=r.get('code'))) +'\n')
                    if status in ('ok','format_error','output_limit','context_limit'):
                        r.update(corpus=k,patient_id=v['pid'],protocol_id=p.stem,arm='L',input_sha=h(j(payload(text,proto))))
                        temp=path.with_suffix('.part')
                        temp.write_text(j(r),encoding='utf8');temp.replace(path)
                        cache['saved']+=1
                        if cache['saved']%25==0 or cache['saved'] in (1,5,10):note()
                        break
                    if status not in ('http_429','http_408','http_500','http_502','http_503','http_504','network_error') or attempt==8 or cache['network_error']>15:
                        print('stopped',status,r.get('code'),flush=True);stop.set();return
                    if cache[status]%10==1:print('retry',status,r.get('code'),attempt,flush=True)
                stop.wait(min(90,4*(2**attempt))+random.random()*4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(job,t) for t in tasks]
        for f in as_completed(futures):
            try:f.result()
            except Exception:
                stop.set();raise
    note();freeze()
    if stop.is_set():raise SystemExit(2)
    print('COMPLETE',stamp,flush=True)
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=PROFILES)
    ap.add_argument('patients',type=int)
    ap.add_argument('budget',type=float)
    ap.add_argument('workers',type=int)
    a=ap.parse_args()
    run(a.mode,a.patients,a.budget,a.workers)
