"""Offline paired city benchmark. Same DLL, same poses, no cached predictions."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import csv
import json
from pathlib import Path
from statistics import fmean
import sys
from time import perf_counter

from baseline import HERE, digest, sources, write
from results import geometry, read
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.navigation_time import MotionScorer
from plans.silver_city.src.services.route_rollouts import open_workers

sys.path.insert(0, str(HERE.parent))
from bindings import NativePlanner
from routing import resolve
from experiments.check import main as verify


def measure(args):
    target = args.results
    target.mkdir(parents=True,exist_ok=False)
    cases = read(HERE/'cases.json')
    dll = args.bundle/'silver_navigation.dll'
    folder = args.bundle/'map'
    frozen = sources()
    if len(cases['field'])!=6 or args.rounds<2:
        raise ValueError('Expected six historical poses and at least two rounds')
    reference = {}
    if args.reference:
        earlier=read(args.reference)
        if earlier['mesh_revision']!=cases['revision']:
            raise ValueError('Reference uses a different map')
        reference={r['n']:r for r in earlier['rows'] if r['suite']=='field'}
        assert len(reference)==6
    cfg = dict(mesh_revision=cases['revision'],source_sha256=frozen,
               cases=cases['field'],rounds=args.rounds,workers=4,
               dll_sha256=digest(dll),street_sha256=digest(folder/'streets.bin'),
               reference_sha256=digest(args.reference) if args.reference else None)
    actor=FixedWalker()
    workers=open_workers(actor,'Munin',4)
    if workers is None:
        raise RuntimeError('Expected four offline workers')
    try:
        scorer=MotionScorer(actor,pool=workers)
        def evaluate(batch):
            result=scorer.evaluate(batch)
            if result['cached']:
                raise RuntimeError('Unexpected cached prediction')
            return result['results']
        started=perf_counter()
        with NativePlanner(dll,folder,revision=cases['revision']) as nav:
            cfg['load_s']=perf_counter()-started
            cfg['street_info']=nav.street_info
            assert nav.street_info['loaded'] and nav.street_info['mode']==1
            warm=resolve(nav,cases['warmup'],evaluate=evaluate,precision='required')
            assert warm['status']=='ok'
            write(target/'sample.json',cfg)
            print('loaded and warmed',round(cfg['load_s'],3),flush=True)
            prior={}
            with (target/'queries.jsonl').open('w',encoding='utf8') as stream:
                for iteration in range(args.rounds):
                    totals={'plain':0.,'city':0.}
                    for sample in cases['field']:
                        number=sample['n']
                        order=('plain','city') if (number+iteration)%2 else ('city','plain')
                        for mode in order:
                            with nav.plain_search() if mode=='plain' else nullcontext():
                                scorer.cache.clear()
                                out=resolve(nav,sample['args'],evaluate=evaluate)
                            if out['status']!='ok':
                                raise ValueError((number,mode,out['status'],out.get('reason')))
                            c=out['selected']
                            key=mode,number
                            if key in prior:
                                assert (c['walk'],c['corridor'])==prior[key],key
                            else:
                                prior[key]=c['walk'],c['corridor']
                            if reference and mode=='plain':
                                assert c['walk']==reference[number]['walk'] and c['corridor']==reference[number]['corridor'],number
                            totals[mode]+=out['wall_s']
                            street=out['street']
                            assert bool(street['mode'])==(mode=='city')
                            row=dict(n=number,mode=mode,round=iteration,pin=sample['pin'],
                                     wall_s=out['wall_s'],precision_s=out['precision_s'],core_s=out['core_s'],
                                     checked=out['checked'],street=street,stats=out['stats'],metrics=c['metrics'],
                                     index=c['index'],fallback=out.get('fallback'),recovery=out.get('recovery'))
                            if not iteration:
                                row.update(walk=c['walk'],corridor=c['corridor'],prediction=out['result'])
                            stream.write(json.dumps(row,separators=(',',':'),allow_nan=False)+'\n')
                        stream.flush()
                    print('round',iteration+1,totals,flush=True)
        if sources()!=frozen:
            raise RuntimeError('Reference service source changed while measuring')
    finally:
        workers.shutdown(wait=True)
    verify(target,None)
    assert sources()==frozen
    summarize(target)


def summarize(target):
    cfg=read(target/'sample.json')
    count=cfg['rounds']
    raw=[json.loads(v)for v in (target/'queries.jsonl').read_bytes().splitlines()]
    q={(x['mode'],x['n'],x['round']):x for x in raw}
    assert len(q)==len(raw)==12*count
    audit=read(target/'replay.audit.json')
    roads=read(target/'replay.road.json')
    motion=read(target/'replay.json')['rows']
    assert len(audit)==len(motion)==len(roads['rows'])==12
    data={}
    for a,b,c in zip(audit,roads['rows'],motion,strict=True):
        key=(a['suite'],a['n'])
        assert key==(b['suite'],b['n'])==(c['suite'],c['n'])
        row=q[key+(0,)]
        if row['prediction'] is not None:
            assert c['result']==row['prediction']
        data[key]=(a,b)
    report=dict(load_s=cfg['load_s'],rounds=count,mesh_revision=cfg['mesh_revision'],
                matched_prior=bool(cfg['reference_sha256']),policies={})
    table=[]
    for mode in ('plain','city'):
        rows=[]
        for i in range(1,7):
            timed=[q[mode,i,j]for j in range(count)]
            first=timed[0]
            a,b=data[mode,i]
            street=first['street']
            origin=('trunk' if street['hit'] else
                    'comparison' if street['proposals'] and first['stats']['topologies']==street['proposals']
                    and first['stats']['expansions']==street['expansions'] else 'ground')
            row=dict(n=i,pin=first['pin'],mode=mode,origin=origin,
                     planning_ms=1000*fmean(t['wall_s']for t in timed),
                     core_ms=1000*fmean(t['core_s']for t in timed),
                     precision_ms=1000*fmean(t['precision_s']for t in timed),
                     good=a['ok'],xy_cm=a['xy'],z_cm=a['z'],gap_cm=a['clearance_cm'],
                     slack_cm=a['slack_cm'],checked=first['checked'],speed_turn_radius_m=first['metrics']['min_radius_cm']/100,
                     street_edges=len(street['edge_ids']),street_span_m=street['span_cm']/100,
                     retained_m=street['retained_cm']/100,
                     **geometry(first['walk']['points']),
                     **{k:b[k] for k in ('elapsed_s','lane_s','lane_m','along_m','cross_m','drops','fast_s',
                                          'slow_s','stop_s','inside_max_s','entries')})
            rows.append(row)
            table.append(row)
        rounds=[sum(q[mode,i,j]['wall_s']for i in range(1,7))for j in range(count)]
        summary=dict(rounds_s=rounds,mean_s=fmean(rounds),
                     **{k:sum(x[k]for x in rows)for k in ('core_ms','precision_ms','street_span_m',
                                                       'retained_m','line_m','turn_over_20','turn_deg','good')},
                     **roads['totals'][mode],gap_cm=min(x['gap_cm']for x in rows),
                     slack_cm=min(x['slack_cm']for x in rows),xy_cm=max(x['xy_cm']for x in rows),
                     peak_deg=max(x['peak_deg']for x in rows),
                     street_hits=[x['n']for x in rows if x['street_edges']])
        report['policies'][mode]=dict(total=summary,stations=rows)
    before,after=(report['policies'][k]['total']for k in ('plain','city'))
    report['saved_pct']=100*(1-after['mean_s']/before['mean_s'])
    report['elapsed_delta_s']=after['elapsed_s']-before['elapsed_s']
    write(target/'comparison.json',report)
    with (target/'stations.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)
    print('planning',before['mean_s'],after['mean_s'],'change',report['saved_pct'])
    print('simulation',before['elapsed_s'],after['elapsed_s'],'trunks',after['street_hits'])
    if not all(r['good'] for r in table):
        raise RuntimeError('Independent verification failed')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle',type=Path)
    parser.add_argument('results',type=Path)
    parser.add_argument('--rounds',type=int,default=4)
    parser.add_argument('--reference',type=Path)
    measure(parser.parse_args())
