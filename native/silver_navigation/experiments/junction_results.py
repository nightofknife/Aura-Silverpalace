"""Report both overall planning costs and matched, independently verified walks."""
from collections import Counter
from pathlib import Path
from statistics import fmean, median
import csv
import json
import math
import sys

from junction import MODES, read, write, digest, HERE
from results import geometry


def summarize(path):
    meta=read(path/'sample.json')
    assert meta['network']==digest(path.parent/'network.json')
    cases={x['n']:x for x in meta['cases']}
    raw=[json.loads(x) for x in (path/'queries.jsonl').read_bytes().splitlines()]
    q={(x['mode'],x['n'],x['round']):x for x in raw}
    modes=meta.get('modes',list(MODES))
    rounds=sorted({x['round'] for x in raw})
    assert len(cases)==96 and len(raw)==len(q)==len(modes)*len(cases)*len(rounds)
    audits={(x['suite'],x['n']):x for x in read(path/'replay.audit.json')}
    road={(x['suite'],x['n']):x for x in read(path/'replay.road.json')['rows']}
    assert set(audits)==set(road)
    failures=[]
    records={}
    for mode in modes:
        for i,case in cases.items():
            batch=[q[mode,i,r] for r in rounds]
            x=batch[0]
            for b in batch[1:]:
                assert b['joined']==x['joined'] and b['why']==x['why']
                assert b.get('metrics')==x.get('metrics') and b.get('status')==x.get('status')
            report=audits.get((mode,i))
            row=dict(mode=mode,n=i,junction=case['site'],entry=case['i'],exit=case['j'],movement=case['movement'],
                     joined=x['joined'],source=x['why'],reused_m=x['reused_cm']/100,
                     verified=bool(report and report['ok']),wall_ms=fmean(z['ms']for z in batch),
                     precise_ms=fmean(z.get('precision_ms',0)for z in batch),
                     attempt_ms=fmean(z['attempt_ms'] for z in batch))
            if not row['verified']:
                failures.append(dict(mode=mode,n=i,reason=x.get('status','trace') if not report else
                                     (report.get('fault') or 'arrival'),xy=None if not report else report.get('xy')))
            if report:
                obs=road[mode,i]
                row.update(**geometry(x['walk']['points']),min_radius_m=x['metrics']['min_radius_cm']/100,
                           gap_cm=report['clearance_cm'],xy=report['xy'],
                           **{k:obs[k] for k in ('elapsed_s','lane_s','lane_m','lane_slow_s','along_m','cross_m',
                            'drops','entries','fast_s','slow_s','stop_s','inside_max_s')})
            records[mode,i]=row
    valid=[i for i in cases if all(records[k,i]['verified'] for k in modes)]
    def aggregate(k,indices):
        a=[records[k,i]for i in indices]
        def total(key):
            return sum(v[key] for v in a)
        return dict(count=len(a),joined=total('joined'),metres=total('line_m'),reused_m=total('reused_m'),
                    elapsed_s=total('elapsed_s'),fast_pct=100*total('fast_s')/total('elapsed_s'),
                    slow_s=total('slow_s'),lane_s=total('lane_s'),lane_m=total('lane_m'),
                    along_m=total('along_m'),cross_pct=100*total('cross_m')/max(.001,total('lane_m')),
                    inside_max_s=max(r['inside_max_s'] for r in a),drops=total('drops'),
                    turn_over_20=total('turn_over_20'),peak_deg=max(v['peak_deg']for v in a),
                    median_peak_deg=median(v['peak_deg']for v in a),
                    median_min_radius_m=median(v['min_radius_m']for v in a),
                    gap_cm=min(r['gap_cm']for r in a),max_xy_cm=max(r['xy']for r in a),
                    lane_slow_s=total('lane_slow_s'))
    allrows=[]
    for mode in modes:
        enough=[records[mode,i] for i in cases]
        durations=[sum(q[mode,i,r]['ms']for i in cases) for r in rounds]
        first=fmean(durations)
        if mode=='direct':
            ref=first
        # Matched cost using that same request's measured direct cost on a miss,
        # keeping every millisecond spent on rejected attempts. This is supplied
        # separately from the actual wall clock to expose system load variance.
        paired=sum(x['wall_ms'] if x['joined'] or mode=='direct' else x['attempt_ms']+
                   records['direct',x['n']]['wall_ms'] for x in enough)
        allrows.append(dict(mode=mode,wall_ms=first,wall_rounds_ms=durations,mean_ms=first/len(cases),
                            saved_pct=100*(1-first/ref),matched_ms=paired,matched_pct=100*(1-paired/ref),
                            precise_ms=sum(x['precise_ms']for x in enough),
                            precision_queries=sum(x['precise_ms']>0 for x in enough),
                            accepted=sum(x['joined']for x in enough),
                            verified=sum(x['verified']for x in enough),
                            reasons=dict(Counter(x['source']for x in enough)),
                            all=aggregate(mode,valid),
                            turns=aggregate(mode,[i for i in valid if cases[i]['movement']=='turn']),
                            through=aggregate(mode,[i for i in valid if cases[i]['movement']=='through']),
                            by_site={z:aggregate(mode,[i for i in valid if cases[i]['site']==z])
                                     for z in dict.fromkeys(x['site']for x in cases.values())}))
    base,test=('hub','all') if 'hub' in modes else ('fixed','flex')
    if 'crossing' in modes:
        base,test='advance','crossing'
    arms=[i for i in valid if records[base,i]['joined'] and records[test,i]['joined']]
    diff={}
    for b in (base,'direct'):
        ds=[records[test,i]['elapsed_s']-records[b,i]['elapsed_s']for i in valid]
        diff[b]=dict(faster=sum(v<-.025 for v in ds),same=sum(abs(v)<=.025 for v in ds),
                     slower=sum(v>.025 for v in ds),max_loss=max(ds),max_gain=-min(ds))
    output=dict(queries=len(cases),rounds=len(rounds),all_verified=valid,failures=failures,
                matched_hits=arms,hit_only={k:aggregate(k,arms)for k in (base,test,'direct')} if arms else {},
                compared=test,all_versus=diff,modes=allrows)
    write(path/'summary.json',output)
    with (path/'by-query.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(dict.fromkeys(k for v in records.values()for k in v)))
        writer.writeheader()
        writer.writerows(records.values())
    with (path/'comparison.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        rows=[{k:v for k,v in row.items() if not isinstance(v,dict)}|row['all'] for row in allrows]
        writer=csv.DictWriter(stream,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print(path,len(valid),'common valid,',len(arms),'common cached')
    for m in allrows:
        v=m['all']
        print(m['mode'],m['accepted'],round(m['wall_ms']),round(m['saved_pct'],1),
              round(m['matched_pct'],1),round(m['precise_ms']),m['verified'],
              round(v['elapsed_s'],2),round(v['lane_s'],2),v['drops'],round(v['fast_pct'],1),
              round(v['median_min_radius_m'],2),round(v['gap_cm'],2))
    print(diff)
    return output


if __name__=='__main__':
    for directory in sys.argv[1:]:
        summarize(Path(directory))
