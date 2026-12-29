"""Vary where an intersection starts to fan out. Build from supports alone.

Each stored turn consists of one line and two along-approach offsets. The
runtime still receives arbitrary XYZ start and end points. The route selector
never reads speed or clearance measured by a later simulation.
"""
from pathlib import Path
from time import perf_counter as clock
import argparse
import math
import numpy as np
from junction import NativePlanner, Surface, REV, candidates, yaw, linear, read, write, survey, digest
from junction_policy import reject
from junction_trial import join, match

# The first level reranks the existing fixed entrance geometry. The second
# also permits branching 4 metres earlier on both approaches. Finally allow
# only one arrival/departure to move. These options are measured separately.
LEVELS=('fixed','advance','flex')
PAIRS=((0,0),(400,400),(400,0),(0,400))


def move_gate(g,offset):
    a=np.array(g['gate'])+offset*np.array(g['outward'])
    return dict(g,gate=a.tolist())


def preselect(surf,a,b,line):
    u,v=np.array(a['outward']),np.array(b['outward'])
    p,q=np.asarray(a['support']),np.asarray(b['support'])
    curve=np.vstack([linear(p,line[0])[:-1],line,linear(line[-1],q)[1:]])
    support=dict(start=p,end=q)
    price=0.
    for pts,d in ((curve,-u),(curve[::-1],v)):
        r=surf.curve(pts,yaw(d),False)
        if not r or reject(r['metrics'],support):
            return None
        m=r['metrics']
        cost=r['score']+max(0.,1.-m['min_radius_cm']/402.)*1.25
        price=max(price,cost)
    return price


def bake(args):
    path=args.dest/'network.json'
    net=read(path)
    assert net['revision']==REV
    result=dict(mesh_revision=REV,network_sha256=digest(path),sites=[])
    with Surface(args.lab,args.bundle/'map',REV) as s, NativePlanner(
            args.bundle/'silver_navigation.dll',args.bundle/'map',revision=REV) as nav:
        for site in net['sites']:
            store=dict(name=site['name'],routes=[])
            for pair in site['routes']:
                i,j=pair['i'],pair['j']
                a,b=site['gates'][i],site['gates'][j]
                u,v=-np.array(a['outward']),np.array(b['outward'])
                variants=[]
                for da,db in PAIRS:
                    start=clock()
                    ga,gb=move_gate(a,da),move_gate(b,db)
                    ends=np.array([ga['gate'],gb['gate']])
                    field=survey(s,ends)
                    winner=None
                    if min(field[:,1])>=55 and not any(field[:,3]):
                        ends[:,2]=field[:,0]
                        extra=[np.asarray(pair['yellow'])] if not da+db and pair['yellow'] else []
                        for line in [*extra,*candidates(nav,*ends,u,v)]:
                            price=preselect(s,a,b,line)
                            if price is None:
                                continue
                            if not winner or price<winner['price']:
                                winner=dict(price=price,path=line.tolist())
                    variants.append(dict(da=da,db=db,bake_ms=(clock()-start)*1000,best=winner))
                store['routes'].append(dict(i=i,j=j,options=variants))
            result['sites'].append(store)
            print(site['name'],[sum(any(v['best'] for v in r['options'][:n])
                  for r in store['routes'])for n in (1,2,4)],flush=True)
            write(args.dest/'offsets.json',result)


def attach(net,path):
    extra=read(path/'offsets.json')
    assert extra['network_sha256']==digest(path/'network.json')
    assert extra['mesh_revision']==REV
    for site,data in zip(net['sites'],extra['sites'],strict=True):
        assert site['name']==data['name']
        for row in data['routes']:
            t=site['lookup'][row['i'],row['j']]
            for level,n in zip(LEVELS,(1,2,4)):
                valid=[o for o in row['options'][:n] if o['best']]
                best=min(valid,key=lambda o:o['best']['price']) if valid else None
                if best:
                    t[level]=np.asarray(best['best']['path'])
                else:
                    t[level]=None


def lookup(surf,net,q,mode):
    a,b=np.asarray(q['start']),np.asarray(q['end'])
    site=min(net['sites'],key=lambda r:math.dist(r['centre'],(a+b)/2))
    i,j=match(site,a),match(site,b)
    if i is None or j is None or i//2==j//2:
        return None,'unmatched',0.
    line=site['lookup'][min(i,j),max(i,j)][mode]
    if line is None:
        return None,'no_edge',0.
    if i>j:
        line=line[::-1]
    aa=dict(site['gates'][i],gate=line[0])
    bb=dict(site['gates'][j],gate=line[-1])
    if min(math.dist(a[:2],line[0,:2]),math.dist(b[:2],line[-1,:2]))<180.:
        return None,'too_close',0.
    full=np.vstack([join(a,aa)[:-1],line,join(b,bb)[-2::-1]])
    route=surf.curve(full,q['yaw'])
    if not route:
        return None,'profile',0.
    reason=reject(route['metrics'],q)
    if reason:
        return None,reason,0.
    return route,'shifted',np.linalg.norm(np.diff(line[:,:2],axis=0),axis=1).sum()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for part in ('bundle','lab','dest'):
        p.add_argument(part,type=Path)
    bake(p.parse_args())
