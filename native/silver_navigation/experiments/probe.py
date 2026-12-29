"""Independent coverage diagnostics for unresolved/low-margin samples.

This does not change the route selection or benchmark outcomes. Reverse plans
only propose geometry. All directed edges and all motion are checked again
in the original direction before any conclusion is drawn.
"""
from concurrent.futures import ProcessPoolExecutor
import argparse
from pathlib import Path
import subprocess
import numpy as np

from junction import REV, NativePlanner, Surface, read, write, HERE, at, stations, yaw
from junction_trial import request
from plans.silver_city.src.services.navigation_time import MotionScorer, _path
from plans.silver_city.src.services.fixed_walker import FixedWalker


def traces(q):
    actor=MotionScorer(FixedWalker())
    path=_path(q['walk'])
    out=[]
    for angle,intervals in ((0,(.05,)),(-4,(.04,.06,.045,.055)),(4,(.06,.04,.055,.045))):
        pose=list(q['walk']['pose'])
        pose[0]+=angle
        r=actor._roll(path,pose,None,rolling=True,intervals=intervals)
        out.append(dict(q,variant=angle,intervals=intervals,result=r))
    return out


def pool(surf,nav,suite,n,opts):
    main=nav.plan(**opts,limit=48)
    p=opts['feet_cm'];g=opts['goal_cm']
    reverse=nav.plan(g,p,gait='Walk',camera_yaw=yaw(np.asarray(p)-g),limit=48,workers=4)
    rows=[];seen=[]
    first=main['candidates'][0]
    for direction,plan in (('forward',main),('reverse',reverse)):
        count=0
        for row in plan['candidates']:
            line=np.array(row['walk']['points'])
            if direction=='reverse':
                line=line[::-1]
            # Reject minor resampling variations in this diagnostic.
            reference=at(line,np.linspace(0,stations(line)[-1],61))
            if any(np.linalg.norm(prev-reference,axis=1).max()<90. for prev in seen):
                continue
            checked=surf.curve(line,opts['camera_yaw'])
            if not checked:
                continue
            seen.append(reference)
            checked['walk']['pose']=first['walk']['pose']
            rows.append(dict(suite=suite,n=n,index=len(rows),direction=direction,
                             original_rank=row['index'],**checked))
            count+=1
            if count==5:
                break
    return rows


def main(a):
    # Pick the first unsuccessful request and the least forgiving arrival
    # from the previous frozen stress suite. No station coordinates here.
    j=a.dest
    no=read(j/'policy/unavailable.json')
    samples=read(j/'policy/sample.json')['cases']
    old=read(j.parent/'walk-check/native1.native.jitter.audit.json')
    k=min(old,key=lambda x:x['clearance_cm'])['n']
    cases=read(HERE.parent/'tests/cases.json')['field']
    opts=[('stop',k,next(x['args']for x in cases if x['n']==k))]
    for i in sorted(set(item['n']for item in no)):
        opts.append(('junction',i,request(next(x for x in samples if x['n']==i))))
    with Surface(a.lab,a.bundle/'map',REV) as s,NativePlanner(
            a.bundle/'silver_navigation.dll',a.bundle/'map',revision=REV) as nav:
        input_rows=[row for suite,i,q in opts for row in pool(s,nav,suite,i,q)]
    print('distinct proposals',[(r['suite'],r['direction'],r['original_rank']) for r in input_rows],flush=True)
    with ProcessPoolExecutor(max_workers=4) as workers:
        data=[row for bundle in workers.map(traces,input_rows) for row in bundle]
    write(j/'probe.json',dict(mesh_revision=REV,rows=data))
    subprocess.run(['node','--max-old-space-size=5500',HERE.parent/'tests/audit.mjs',j/'probe.json'],check=True)
    checks=read(j/'probe.audit.json')
    output=[]
    for core in input_rows:
        block=[i for i,r in enumerate(checks)if r['suite']==core['suite'] and r['index']==core['index']]
        assert len(block)==3
        stats=dict(suite=core['suite'],n=core['n'],index=core['index'],direction=core['direction'],
                   original_rank=core['original_rank'],elapsed_s=[data[i]['result'].get('seconds')for i in block],
                   valid=[checks[i]['ok']for i in block],margin_cm=[checks[i]['clearance_cm']for i in block],
                   endpoint_xy_cm=[checks[i]['xy']for i in block],length_m=core['metrics']['length_cm']/100,
                   lane_m=core['metrics']['lane_cm']/100)
        print(stats['suite'],stats['index'],stats['valid'],[round(v,1)for v in stats['margin_cm']],flush=True)
        output.append(stats)
    write(j/'probe-summary.json',output)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('bundle','lab','dest'):
        p.add_argument(key,type=Path)
    main(p.parse_args())
