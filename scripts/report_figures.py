"""Rebuild the accuracy heatmap, tri-state confusion matrices and one-vs-rest statistics from paired predictions."""
import csv, html, collections, math
from pathlib import Path
root=Path(__file__).resolve().parents[1]
folder=root/'results/one_shot_r1/original_106'
fig=root/'figures'
def read(f):
    with (folder/f).open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.DictReader(stream))
def export(name,results):
    with (folder/name).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,list(results[0]))
        writer.writeheader()
        writer.writerows(results)
levels={'clean':'基础病历','v1':'基础冲突','light':'轻度转抄','heavy':'重度转抄','split':'跨材料冲突'}
methods={'L':'全病历单次推理','C++':'智能体关闭覆盖门','D++':'完整智能体'}
labels={'eligible':'符合','ineligible':'不符合','pending_review':'待复核'}
data=read('paired.csv')
summary={(r['level'],r['arm']):r for r in read('summary.csv') if r['scope']=='all'}
assert len(data)==3710 and len({(r['level'],r['patient'],r['protocol']) for r in data})==3710
mat={};stats={};acc={};cells=[]
for l in levels:
    group=[r for r in data if r['level']==l]
    assert len(group)==742 and set(collections.Counter(r['patient'] for r in group).values())=={7}
    for arm in methods:
        c=mat[l,arm]=collections.Counter((r['expected'],r[arm]) for r in group)
        assert all(i in labels and j in labels for i,j in c)
        acc[l,arm]=sum(c[t,t] for t in labels)
        ref=summary[l,arm]
        assert int(ref['correct'])==acc[l,arm] and math.isclose(float(ref['accuracy']),acc[l,arm]/742)
        for t in labels:
            tp=c[t,t]
            fn=sum(c[t,k] for k in labels if k!=t)
            fp=sum(c[k,t] for k in labels if k!=t)
            tn=len(group)-tp-fn-fp
            assert tp+fn>0 and tn+fp>0
            if t=='pending_review':
                assert (tp+fn,fn,tp+fp,fp)==tuple(int(ref[x]) for x in ['missing','unsupported','reviews','unnecessary_reviews'])
            stats[l,arm,t]=dict(level=l,method=arm,positive=t,n=len(group),tp=tp,fn=fn,fp=fp,tn=tn,
                                sensitivity=tp/(tp+fn),specificity=tn/(tn+fp))
            for j in labels:
                cells.append(dict(level=l,method=arm,expected=t,predicted=j,count=c[t,j],row_n=tp+fn,row_fraction=c[t,j]/(tp+fn)))
export('confusion_counts.csv',cells)
export('sensitivity_specificity.csv',list(stats.values()))
def graphic(H,title,desc):
    return [f'<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="{H}" viewBox="0 0 1080 {H}" role="img" aria-labelledby="title desc" font-family="Microsoft YaHei,Noto Sans CJK SC,sans-serif"><title id="title">{title}</title><desc id="desc">{desc}</desc><rect width="1080" height="{H}" fill="white"/>']
def put(name):
    (fig/name).write_bytes(('\n'.join(svg+['</svg>'])+'\n').encode())
def tx(x,y,s,size=19,c='#17354c',b=False,anchor='middle'):
    svg.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{700 if b else 400}" fill="{c}" text-anchor="{anchor}">{html.escape(str(s))}</text>')
def rect(x,y,w,h,c,r=0):
    svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{c}"/>')
def mix(x,palette):
    x=max(0,min(1,x))*(len(palette)-1)
    i=min(int(x),len(palette)-2)
    a,b=palette[i:i+2]
    return '#'+''.join(f'{round(int(a[j:j+2],16)*(1-x+i)+int(b[j:j+2],16)*(x-i)):02x}' for j in (0,2,4))
def heat(x):
    return mix((x-.5)*2,['f3f9f8','d5efea','95d3c7','4aafa4','167b79','064751'])
svg=graphic(406,'五种病历条件下的三态准确率热图','颜色越深，准确率越高。首行为单次推理，第二行为关闭覆盖门，第三行为完整智能体。每格分母 742。')
tx(18,35,'五种病历条件下的三态准确率',26,b=True,anchor='start')
tx(1060,34,'每格 106 人 × 7 份协议',18,'#475e73',anchor='end')
tx(20,83,'筛查方法',20,b=True,anchor='start')
for i,name in enumerate(levels.values()):
    tx(294+171*i,83,name,20,b=True)
for j,(a,lab) in enumerate(methods.items()):
    y=100+83*j
    rect(12,y,190,78,'#eff4f7',5)
    tx(107,y+46,lab,19,b=True)
    for i,l in enumerate(levels):
        count=acc[l,a];v=count/742;x=294+171*i
        rect(x-83,y,166,78,heat(v),5)
        ink='#ffffff' if v>.86 else '#10374a'
        tx(x,y+34,f'{v:.2%}',25,ink,True)
        tx(x,y+61,f'{count} / 742',17,ink)
tx(17,384,'准确率',17,b=True,anchor='start')
for i in range(101):
    rect(97+3*i,365,3.1,11,heat(.5+i*.005))
for i in range(3):
    tx(98+i*150,398,['50%','75%','100%'][i],15)
tx(1062,383,'同一色标，颜色越深表示准确率越高。下方数字为判对数 / 总数。',17,'#425c6d',anchor='end')
put('one_shot_accuracy.svg')
svg=graphic(635,'跨材料冲突组的三态混淆矩阵','行是金标准（GT），列是预测结果（Predicted）。每格显示组合数和该行比例。下表分别将符合、不符合和待复核视为阳性，计算敏感性和特异性。')
tx(17,36,'跨材料冲突组的三态混淆矩阵',26,b=True,anchor='start')
tx(1060,34,'每种方法 742 个组合',18,'#435d71',anchor='end')
tx(18,69,'按行读取金标准，按列读取预测结果。格内为组合数和该行占比。',18,'#425a6d',anchor='start')
for i,(color,word) in enumerate([('#0c746e','判对'),('#b95423','误判')]):
    rect(805+i*101,52,17,17,color,3);tx(832+i*101,68,word,17,anchor='start')
for i,(a,name) in enumerate(methods.items()):
    x=8+359*i
    rect(x,89,346,44,'#173b53',5)
    tx(x+173,119,name,21,'white',True)
    rect(x+1,140,73,65,'#e8eff5',4)
    tx(x+38,165,'金标准',16,'#173b53',True)
    tx(x+38,190,'GT ↓',17,'#173b53',True)
    rect(x+79,140,266,32,'#e8eff5',4)
    tx(x+212,162,'预测结果  Predicted →',17,'#173b53',True)
    for col,v in enumerate(labels.values()):tx(x+122+90*col,197,v,17,b=True)
    for j,(t,word) in enumerate(labels.items()):
        y=211+67*j
        c=mat['split',a]
        n=sum(c[t,z] for z in labels)
        tx(x+38,y+27,word,17,b=True)
        tx(x+38,y+49,f'n={n}',15,'#526c7f')
        for col,p in enumerate(labels):
            k=c[t,p];f=k/n
            color=('#f1f4f7' if not k else mix(f,['e1f4ee','85cabb','006760'] if t==p else ['fdefdf','f9bf89','a84019']))
            ink='#fff' if f>.72 else ('#677d8e' if k==0 else '#17354c')
            rect(x+79+col*90,y,86,63,color,4)
            tx(x+122+col*90,y+26,k,22,ink,True)
            tx(x+122+col*90,y+49,f'{f:.1%}',16,ink)
    rect(x,428,346,37,'#e9f0f5',4)
    for cx,word in zip([57,171,284],['阳性类别','敏感性','特异性']):tx(x+cx,453,word,17,b=True)
    for j,(t,word) in enumerate(labels.items()):
        y=492+j*38
        if j==2:rect(x,y-25,346,36,'#e3f4ec',4)
        m=stats['split',a,t]
        for cx,val in zip([57,171,284],[word,f"{m['sensitivity']:.2%}",f"{m['specificity']:.2%}"]):
            tx(x+cx,y,val,18,'#075b52' if j==2 else '#24465d',j==2)
tx(18,613,'每次选一类为阳性，其余两类为阴性。以待复核为例，阳性为 483 个应复核组合，阴性为 259 个可直接判定的组合。',17,'#415d71',anchor='start')
put('confusion_matrix.svg')
for a in methods:print(a,[(t,round(stats['split',a,t]['sensitivity']*100,2),round(stats['split',a,t]['specificity']*100,2)) for t in labels])