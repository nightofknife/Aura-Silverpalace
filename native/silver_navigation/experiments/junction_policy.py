"""Measure complete new P4 route decisions including the ordinary fallback.

The admission rule uses geometry only. No result of the independent movement
simulation is available when a curve is accepted or rejected. Each direct or
fallback solve has an empty prediction cache and an already warmed worker pool.
"""
import argparse
import json
import math
from pathlib import Path
from time import perf_counter as clock
from collections import defaultdict

from junction import NativePlanner, Surface, read, write, digest, sources, REV, MODES, HERE
from junction_trial import prepare, trial, request
from routing import resolve
from junction_recovery import recover, crossing
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.navigation_time import MotionScorer
from plans.silver_city.src.services.route_rollouts import open_workers


def reject(m,q):
    if m['min_radius_cm'] < 450/math.radians(100):
        return 'turn'
    if m['verify_motion']:
        return 'uncertain'
    if m['along_cm']>100 or m['lane_cm']>.35*m['length_cm']:
        return 'lane'
    if m['length_cm']>1.28*math.dist(q['start'][:2],q['end'][:2])+200:
        return 'detour'
    return ''


def evaluate(nav,surf,net,scorer,q,mode,select=trial,diverse=False):
    # Intentionally no memoized endpoint query, even in later timed rounds.
    scorer.cache.clear()
    t=clock()
    c,why,reused=(None,'direct',0.) if mode=='direct' else select(surf,net,q,mode)
    if c is not None:
        skip=reject(c['metrics'],q)
        if skip:
            c=None
            why=skip
    attempted=clock()-t
    joined=c is not None
    precise=0.
    status='ok'
    extra=()
    recovery=0.
    if not joined:
        out=resolve(nav,request(q),evaluate=lambda x:scorer.evaluate(x)['results'])
        status=out['status']
        c=out.get('selected')
        precise=out.get('precision_s',0.)
        if not c and diverse:
            start=clock()
            c,extra=recover(nav,request(q),scorer,out)
            recovery=clock()-start
            if c:
                status='ok'
    elapsed=clock()-t
    summary=dict(mode=mode,n=q['n'],status=status,joined=int(joined),why=why,ms=1000*elapsed,
                 reused_cm=reused if joined else 0.,attempt_ms=attempted*1000,precision_ms=precise*1000)
    if c is not None:
        summary.update(metrics=c['metrics'],walk=c['walk'],corridor=c['corridor'])
    if extra:
        summary.update(extra=extra,recovery_ms=recovery*1000,rescued_index=c['index'] if c else None)
    return summary


def main(a):
    network=a.dest/'network.json'
    sample=read(a.dest/'static/sample.json')
    assert sample['network']==digest(network)
    assert sample['dll']==digest(a.lab)
    assert sample['mesh_revision']==REV
    assert sample['source_sha256']==sources()
    net=prepare(read(network))
    choices={name:trial for name in MODES}
    if set(a.modes)-set(MODES):
        from junction_fork import attach, lookup, LEVELS
        attach(net,a.dest)
        choices.update({name:lookup for name in LEVELS})
        choices['crossing']=crossing
        sample['offsets_sha256']=digest(a.dest/'offsets.json')
    dest=a.dest/a.label
    dest.mkdir(parents=True,exist_ok=False)
    sample.update(modes=a.modes,rounds=a.rounds,diverse=a.diverse,planner_dll=digest(a.bundle/'silver_navigation.dll'))
    write(dest/'sample.json',sample)
    actor=FixedWalker()
    pool=open_workers(actor,'Munin',4)
    assert pool
    try:
        scorer=MotionScorer(actor,pool=pool)
        with NativePlanner(a.bundle/'silver_navigation.dll',a.bundle/'map',revision=REV) as nav, \
                Surface(a.lab,a.bundle/'map',REV) as surf, (dest/'queries.jsonl').open('w',encoding='utf-8') as f:
            start=read(HERE.parent/'tests/cases.json')['warmup']
            warm=resolve(nav,start,evaluate=lambda x:scorer.evaluate(x)['results'],precision='required')
            assert warm['status']=='ok'
            print('warmed',flush=True)
            for cycle in range(a.rounds):
                wall=defaultdict(float)
                hits=defaultdict(int)
                checks=defaultdict(int)
                for q in sample['cases']:
                    k=(q['n']+cycle)%len(a.modes)
                    order=a.modes[k:]+a.modes[:k]
                    for name in (order if not cycle%2 else order[::-1]):
                        r=evaluate(nav,surf,net,scorer,q,name,choices[name],a.diverse)
                        wall[name]+=r['ms']
                        hits[name]+=r['joined']
                        checks[name]+=int(r['precision_ms']>0)
                        r['round']=cycle
                        if cycle:
                            r.pop('walk',None)
                            r.pop('corridor',None)
                        if r['status']!='ok':
                            print('no route',q['n'],name,r['status'],flush=True)
                        f.write(json.dumps(r,separators=(',',':'),allow_nan=False)+'\n')
                    f.flush()
                    if q['n']%24==0:
                        print(cycle,q['n'],[(n,round(wall[n]),hits[n],checks[n])for n in a.modes],flush=True)
        assert sources()==sample['source_sha256']
    finally:
        pool.shutdown(wait=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('bundle','lab','dest'):
        parser.add_argument(key,type=Path)
    parser.add_argument('--rounds',type=int,default=2)
    parser.add_argument('--modes',choices=(*MODES,'fixed','advance','flex','crossing'),nargs='+',default=list(MODES))
    parser.add_argument('--diverse',action='store_true')
    parser.add_argument('--label',default='policy')
    main(parser.parse_args())
