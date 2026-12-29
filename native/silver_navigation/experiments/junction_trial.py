"""Uncached requests against frozen junction geometry. No client access."""
from collections import defaultdict
import argparse
import json
import math
from pathlib import Path
import sys
from time import perf_counter as clock

import numpy as np
from junction import (REV, MODES, DATA, HERE, Surface, NativePlanner, read, write, digest, sources, unit,
                      yaw, quintic, survey)


def poses(surf,site):
    out=[]
    for i,g in enumerate(site['gates']):
        x,y=np.array(g['gate']),np.array(g['support'])
        u=np.array(g['outward'])
        n=np.array([-u[1],u[0],0.])
        # Frozen before running any planner variant. This deliberately moves
        # endpoints off the baked supports while keeping a long shared run-in.
        q=[x+(y-x)*(.78+.035*(i%5))+n*k for k in (48.,-48.,23.,-23.,0.)]
        for z,m in zip(q,survey(surf,q)):
            if m[0]<0 or m[1]<54. or m[3]:
                continue
            z[2]=m[0]
            if surf.curve(join(z,g),yaw(x-z),False):
                out.append(z.tolist())
                break
        else:
            raise ValueError(f'no safe trial origin {site["name"]}, {i}')
    return out


def join(origin,gate):
    root=np.asarray(gate['gate'])
    outward=np.asarray(gate['outward'])
    d=math.dist(origin[:2],root[:2])
    return quintic(np.asarray(origin),root,unit(root-origin),-outward,d*.2,d*.2)


def cases(surf,net):
    rows=[]
    for k,site in enumerate(net['sites']):
        points=poses(surf,site)
        for t in site['routes']:
            for i,j in ((t['i'],t['j']),(t['j'],t['i'])):
                a,b=points[i],points[j]
                angle=yaw(np.asarray(site['gates'][i]['gate'])-a)
                rows.append(dict(n=len(rows)+1,site=site['name'],i=i,j=j,start=a,end=b,yaw=angle,
                                 movement='through' if set((i//2,j//2))=={0,1} else 'turn'))
    return rows


def prepare(net):
    for site in net['sites']:
        site['lookup']={(z['i'],z['j']):z for z in site['routes']}
        for z in site['routes']:
            for field in ('yellow','shared'):
                z[field]=np.asarray(z[field])
    return net


def match(site,point):
    best=(math.inf,None)
    for i,g in enumerate(site['gates']):
        d=np.asarray(point)-g['gate']
        u=np.asarray(g['outward'])
        s=d[:2]@u[:2]
        if s<=250 or s>1800:
            continue
        error=np.linalg.norm(d-s*u)
        if error<best[0] and error<225.:
            best=(error,i)
    return best[1]


def trial(surf,net,q,mode):
    a,b=np.asarray(q['start']),np.asarray(q['end'])
    # The request contains no selected entrance or exit. Resolve from XYZ.
    site=min(net['sites'],key=lambda r:math.dist(r['centre'],(a+b)/2))
    i=match(site,a)
    j=match(site,b)
    if i is None or j is None or i//2==j//2:
        return None,'unmatched',0.
    if mode=='one' and (i not in site['preferred'] or j not in site['preferred']):
        return None,'other_side',0.
    link=site['lookup'][min(i,j),max(i,j)]
    rank={'one':0,'hub':0,'three':1,'six':2,'all':4}[mode]
    use=link['rank']<=rank and link['kind']!='common'
    path=link['yellow' if use else 'shared']
    if not len(path):
        return None,'no_edge',0.
    if i>j:
        path=path[::-1]
    points=np.vstack([join(a,site['gates'][i])[:-1],path,join(b,site['gates'][j])[-2::-1]])
    r=surf.curve(points,q['yaw'])
    if not r or r['metrics']['margin_cm']<38.:
        return None,'profile',0.
    return r,link['kind'] if use else 'common',np.linalg.norm(np.diff(path[:,:2],axis=0),axis=1).sum()


def request(q):
    return dict(feet_cm=q['start'],goal_cm=q['end'],camera_yaw=q['yaw'],camera_pitch=-11.,
                character_yaw=q['yaw'],gait='Walk',workers=4)


def raw(nav,surf,net,q,mode):
    t=clock()
    curve,kind,length=(None,'direct',0.) if mode=='direct' else trial(surf,net,q,mode)
    attempt=clock()-t
    joined=curve is not None
    if not joined:
        direct=nav.plan(**request(q),limit=1)
        if direct['status']!='ok':
            raise ValueError((q,direct['status'],direct['reason']))
        curve=direct['candidates'][0]
    elapsed=clock()-t
    return dict(mode=mode,n=q['n'],ms=elapsed*1000,attempt_ms=attempt*1000,joined=int(joined),
                reused_cm=length,why=kind,motion_review=curve['metrics']['verify_motion'],
                metrics=curve['metrics'],corridor=curve['corridor'],walk=curve['walk'])


def run(args):
    net=read(args.dest/'network.json')
    assert net['revision']==REV and net['traffic']==digest(DATA)
    assert len(net['sites'])==4
    dest=args.dest/'static'
    dest.mkdir(parents=True,exist_ok=True)
    with Surface(args.lab,args.bundle/'map',REV) as s,NativePlanner(
        args.bundle/'silver_navigation.dll',args.bundle/'map',revision=REV) as nav:
        items=cases(s,net)
        assert len(items)==96
        write(dest/'sample.json',dict(mesh_revision=REV,cases=items,source_sha256=sources(),
                                       network=digest(args.dest/'network.json'),dll=digest(args.lab)))
        prepare(net)
        with (dest/'queries.jsonl').open('w',encoding='utf-8') as f:
            for cycle in range(args.rounds):
                totals=defaultdict(float);hits=defaultdict(int); flag=defaultdict(int)
                for q in items:
                    shift=(q['n']+cycle)%len(MODES)
                    order=MODES[shift:]+MODES[:shift]
                    for mode in (order[::-1] if cycle%2 else order):
                        r=raw(nav,s,net,q,mode)
                        totals[mode]+=r['ms']
                        hits[mode]+=r['joined']
                        flag[mode]+=r['motion_review']
                        r['round']=cycle
                        if cycle:
                            for k in ('walk','corridor'):
                                del r[k]
                        f.write(json.dumps(r,separators=(',',':'),allow_nan=False)+'\n')
                    f.flush()
                print(cycle,[(k,round(totals[k]),hits[k],flag[k])for k in MODES],flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('bundle','lab','dest'):
        parser.add_argument(key,type=Path)
    parser.add_argument('--rounds',type=int,default=3)
    run(parser.parse_args())
