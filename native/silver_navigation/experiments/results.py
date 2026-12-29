"""Street access density experiment. All matches are decided before replay."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from statistics import fmean
import sys


def read(p):
    return json.loads(p.read_bytes())


def summarize(folder):
    raw=[json.loads(a) for a in (folder/'queries.jsonl').read_bytes().splitlines()]
    meta=read(folder/'sample.json')
    groups=list(dict.fromkeys(q['mode'] for q in raw))
    trials=sorted({q['round'] for q in raw})
    direct={(x['round'],x['n']):x for x in raw if x['mode']=='direct'}
    assert len(direct)==12*len(trials)
    assert len(raw)==len(direct)*len(groups)
    road=read(folder/'replay.road.json')
    audits=read(folder/'replay.audit.json')
    traces=read(folder/'replay.json')['rows']
    assert len(audits)==len(traces)==len(groups)*12
    table=[]
    for name in groups:
        seq=[r for r in raw if r['mode']==name]
        by_round=[[r for r in seq if r['round']==i]for i in trials]
        first=by_round[0]
        assert all([r['n']for r in v]==list(range(1,13)) for v in by_round)
        assert all([(r['joined'],r['length_cm'])for r in v]==
                   [(r['joined'],r['length_cm'])for r in first]for v in by_round)
        trial=[sum(r['ms']for r in v)for v in by_round]
        def paired(r):
            if r['joined'] or name=='direct':
                return r['ms']
            # Estimate the fallback with the measured ordinary query for this
            # case and round. Never discard an unsuccessful join's overhead.
            return r['attempt_ms']+direct[r['round'],r['n']]['ms']
        norm=[sum(paired(r) for r in v)for v in by_round]
        valid=[a for a in audits if a['suite']==name]
        measured=road['totals'][name]
        link=[r for r in first if r['joined']]
        reused=sum(r['reused_cm'] for r in link)/100
        cost=meta['bake_ms']+meta.get('anchor_build_ms',{}).get(name,0)
        wall=fmean(trial)
        if name=='direct':
            base=wall
        table.append(dict(mode=name,anchors=meta['anchors'].get(name,0),n=len(first),
                          joins=len(link),numbers=[r['n']for r in link],reused_m=reused,
                          rounds_ms=trial,mean_ms=wall,normalized_ms=fmean(norm),
                          percent_saved=100*(1-wall/base),normalized_pct=100*(1-fmean(norm)/base),
                          break_even_queries=12*cost/(base-wall) if base>wall else None,
                          fallback_ms=sum(r['attempt_ms']for r in seq if not r['joined'])/len(trials),
                          needs_sim=[r['n'] for r in first if r['motion_review']],
                          min_clearance=min(a['clearance_cm']for a in valid),
                          min_slack=min(a['slack_cm']for a in valid),
                          verified=sum(a['ok']for a in valid),
                          failed=[a['n']for a in valid if not a['ok']],
                          **{k:measured[k] for k in ('elapsed_s','fast_pct','slow_s','lane_m','lane_s',
                                                     'along_m','cross_pct','drops')}))
    result=dict(spine_m=meta['length_cm']/100,spine_knots=meta['knots'],bake_ms=meta['bake_ms'],
                rounds=len(trials),pairs=len(direct)//len(trials),tested=len(audits),
                validated=sum(q['ok']for q in audits),failures=[a for a in audits if not a['ok']],
                unique_walks=len({json.dumps(q['walk'],sort_keys=True) for q in traces}),modes=table)
    (folder/'summary.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    with (folder/'modes.csv').open('w',newline='',encoding='utf-8-sig') as fp:
        w=csv.DictWriter(fp,fieldnames=table[0])
        w.writeheader()
        w.writerows(table)
    with (folder/'by-query.csv').open('w',newline='',encoding='utf-8-sig') as fp:
        w=csv.writer(fp)
        w.writerow(['方案','序号','复用判定','主干复用米','原生毫秒均值','普通规划毫秒均值','普通路线米','候选路线米',
                    '预计需要外部复核','最小余量厘米','通行秒','车道内秒'])
        for name in groups:
            for i in range(1,13):
                q=[r for r in raw if r['mode']==name and r['n']==i]
                v=next(t for t in road['rows']if t['suite']==name and t['n']==i)
                a=next(t for t in audits if t['suite']==name and t['n']==i)
                w.writerow([name,i,q[0]['why'],round(q[0]['reused_cm']/100,2),
                            round(fmean(r['ms'] for r in q),2),round(fmean(direct[t,i]['ms'] for t in trials),2),
                            round(direct[0,i]['length_cm']/100,2),round(q[0]['length_cm']/100,2),
                            q[0]['motion_review'],round(a['clearance_cm'],2),round(v['elapsed_s'],2),round(v['lane_s'],2)])
    return result


if __name__=='__main__':
    for row in summarize(Path(sys.argv[1]))['modes']:
        print(row['mode'],row['joins'],round(row['mean_ms']),round(row['percent_saved'],1),
              round(row['normalized_pct'],1),round(row['elapsed_s'],2),round(row['lane_s'],2),
              round(row['min_clearance'],2),row['needs_sim'])
