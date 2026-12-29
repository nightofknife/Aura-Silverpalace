"""Controlled, offline comparison of shared forks and pairwise turn curves.

Only the three approach roads per site are specified. Entrance locations are
selected from the static mesh. No trial endpoint or simulator output is used
when choosing the curves or the order in which to add them.
"""
import argparse
from collections import defaultdict
from itertools import combinations, product
import json
import math
from pathlib import Path
import sys
from time import perf_counter as clock

import numpy as np
from junction_surface import Surface, HERE
from bindings import NativePlanner
sys.path.insert(0,str(HERE.parent/'tests'))
from baseline import write, sources, digest

ROOT=HERE.parents[2]
DATA=ROOT/'plans/silver_city/data/traffic/sp_ow_main.npz'
REV=json.loads((HERE.parent/'tests/cases.json').read_bytes())['revision']
# Centroid estimates (metres) and adjacent lane identifiers. The pilot uses
# three wide intersections and a narrower one with different approach angles.
SITES=[
    ('206',(1364.,363.,321.12),('203','202','195')),
    ('204',(1292.,359.,321.12),('200','203','237')),
    ('201',(1175.,349.,321.61),('199','200','197')),
    ('west',(1234.,587.,324.18),('236','251','239')),
]
MODES=('direct','one','hub','three','six','all')
read=lambda p:json.loads(p.read_bytes())


def lanes():
    data=np.load(DATA,allow_pickle=False)
    manifest=json.loads(data['manifest'].tobytes())
    assert manifest['map_id']=='SP_OW_Main'
    origins=data['origins']
    steps=data['steps']
    lines={}
    offset=0
    for i,(name,record) in enumerate(manifest['lines'].items()):
        n=record[1]
        line=steps[:,offset:offset+n].T
        lines[name]=np.concatenate([origins[i:i+1],origins[i]+np.cumsum(line,axis=0)])*.1
        offset+=n
    assert offset==steps.shape[1]
    return lines


def unit(x):
    y=np.array([x[0],x[1],0.])
    return y/max(1.e-8,np.linalg.norm(y))


def yaw(d):
    return math.degrees(math.atan2(d[1],d[0]))


def stations(line):
    return np.r_[0,np.cumsum(np.linalg.norm(np.diff(line[:,:2],axis=0),axis=1))]


def at(line,s):
    v=stations(line)
    return np.stack([np.interp(s,v,c) for c in line.T],axis=-1)


def linear(a,b):
    return np.linspace(a,b,1+max(1,math.ceil(math.dist(a[:2],b[:2])/43.)))


def quintic(a,b,u,v,d1,d2):
    """C2 match to straight approaches, with separately adjustable handles."""
    nodes=np.array([a,a+u*d1,a+u*(2*d1),b-v*(2*d2),b-v*d2,b])
    n=max(8,math.ceil(stations(nodes)[-1]/40.))
    t=np.linspace(0,1,n+1)[:,None]
    basis=np.hstack([math.comb(5,i)*(1-t)**(5-i)*t**i for i in range(6)])
    return basis@nodes


def corner(line,mid,radius):
    """Give the common route a bounded fillet. The experiment never requires
    the actor to stop, change target or rotate in place at the hub."""
    s=stations(line)
    k=s[mid]
    span=min(radius,.86*k,.86*(s[-1]-k))
    if span<20.:
        return line
    p,q=k-span,k+span
    a,b=at(line,[p,q])
    u=unit(a-at(line,p-70))
    v=unit(at(line,q+70)-b)
    patch=quintic(a,b,u,v,.38*span,.38*span)
    return np.vstack((line[s<p-1.],patch,line[s>q+1.]))


def shape_tips(line,u,v,radius):
    s=stations(line)
    size=min(radius,s[-1]*.43)
    if size<50:
        return line
    p,q=size,s[-1]-size
    a,b=at(line,[p,q])
    mid=line[(s>p+1.)&(s<q-1.)]
    start=quintic(line[0],a,u,unit(at(line,p+60)-a),size*.21,size*.21)
    end=quintic(b,line[-1],unit(b-at(line,q-60)),v,size*.21,size*.21)
    return np.vstack((start,mid,end))


def survey(surf,points):
    """Bounded level selection during the bake. No vertical jump in a proof."""
    p=np.ascontiguousarray(points,dtype=np.float64)
    m=surf.survey(p)
    for shift in (72,-72,144,-144,216,-216):
        mask=m[:,0]<0
        if not mask.any():
            break
        m[mask]=surf.survey(p[mask]+[0,0,shift])
    return m


def approach(lines,link,centre):
    def outbound(s):
        line=lines[s]
        return line if math.dist(line[0],centre)<math.dist(line[-1],centre) else line[::-1]
    pair=[outbound(link+':'+n)for n in ('0','1')]
    def axis(t):
        return np.mean([at(r,t) for r in pair],axis=0)
    u=unit(axis(1250)-axis(0))
    normal=np.array([-u[1],u[0],0.])
    width=abs((pair[1][0]-pair[0][0])@normal)*.5
    d=(axis(0)-centre)@u
    return axis(0),u,normal,width,d,axis(1250)


def anchors(surf,lines,road,centre,sign,extent=1170.,avoid=()):
    root,u,normal,width,d,nextpoint=approach(lines,road,centre)
    # Both optimistic and conservative sidewalks fall outside the outer lane.
    candidates=[]
    for distance in np.arange(1850,2680,80):
        for extra in np.arange(320,910,45):
            gate=root+(distance-d)*(nextpoint-root)/1250.+normal*sign*(width+extra)
            candidates.append((gate,distance,extra))
    scan=survey(surf,[q[0]for q in candidates])
    ranked=[]
    for (g,dist,offset),m in zip(candidates,scan):
        if m[0]<0 or m[3] or m[1]<87.:
            continue
        g[2]=m[0]
        if any(math.dist(g[:2],v[:2])<160 for v in avoid):
            continue
        rank=abs(dist-2200.)*.62+abs(offset-525.)*.8 -min(300,m[1]) +m[2]*180.
        ranked.append((rank,g))
    ranked.sort(key=lambda v:v[0])
    best=None
    # Support the same feeder on all variants, allowing the sidewalk to curve.
    ends=[g+u*extent+normal*k for _,g in ranked[:54] for k in (0,135,-135,300,-300,480,-480)]
    if not ends:
        raise ValueError(f'no sidewalk {road} {sign}')
    for i,(end,m) in enumerate(zip(ends,survey(surf,ends))):
        if m[0]<0 or m[3] or m[1]<85.:
            continue
        end[2]=m[0]
        rank,g=ranked[i//7]
        price=rank+abs((end-g)@normal)*.42-min(200.,m[1])*.45
        if best and price>best[0]+130.:
            continue
        approach_line=linear(end,g)
        r=surf.curve(approach_line,yaw(g-end),False)
        if not r or r['metrics']['lane_cm']>0 or r['metrics']['margin_cm']<54.:
            continue
        price-=min(225.,r['metrics']['margin_cm'])*.48
        if best is None or price<best[0]:
            best=(price,g,end)
    if not best:
        if extent>750.:
            return anchors(surf,lines,road,centre,sign,extent-210.,avoid)
        raise ValueError(f'no feeder {road} {sign}')
    tangent=(best[2]-best[1])/math.dist(best[1][:2],best[2][:2])
    return dict(road=road,side=sign,gate=best[1].tolist(),outward=tangent.tolist(),
                rank=best[0],support=best[2].tolist())


def hub_position(surf,centre,gates):
    rows=[centre+[i,j,0]for i in range(-640,641,80)for j in range(-640,641,80)]
    best=None
    for x,r in zip(rows,survey(surf,rows)):
        if r[0]<0 or r[1]<130.:
            continue
        x[2]=r[0]
        price=sum(math.dist(x,g['gate'])for g in gates)/6+math.dist(centre,x)*.40+240*r[2]-min(335.,r[1])*.8
        if best is None or price<best[0]:
            best=price,x
    if not best:
        raise ValueError('no shared junction')
    return best[1]


def candidates(nav,a,b,u,v):
    yield linear(a,b)
    d=math.dist(a[:2],b[:2])
    for x,y in ((.11,.11),(.20,.20),(.27,.27),(.32,.32),(.14,.27),(.27,.14)):
        yield quintic(a,b,u,v,d*x,d*y)
    # A long bend may be constrained by planters near one of the curbs.
    # Keep endpoint derivatives unchanged while testing a lateral offset.
    n=unit(b-a)
    side=np.array([-n[1],n[0],0.])
    central=quintic(a,b,u,v,d*.23,d*.23)
    t=np.linspace(0,1,len(central))[:,None]
    for offset in (-180.,180.,-360.,360.,-570.,570.):
        yield central+side*offset*(4*t*(1.-t))**3
    r=nav.plan(a,b,camera_yaw=yaw(u),gait='Walk',workers=4,limit=3)
    for c in r['candidates']:
        p=np.array(c['walk']['points'])
        yield p
        for radius in (490,980):
            yield shape_tips(p,u,v,radius)


def rank_curve(surf,line,arm_in,arm_out):
    # Score with short tangent extensions identical across variants. These
    # extensions are inside the surveyed support, not the later test origins.
    a=linear(line[0]-arm_in*500,line[0])[:-1]
    b=linear(line[-1],line[-1]+arm_out*500)[1:]
    points=np.vstack([a,line,b])
    rows=[]
    for path,bearing in ((points,arm_in),(points[::-1],-arm_out)):
        r=surf.curve(path,yaw(bearing),False)
        if not r or r['metrics']['margin_cm']<38.:
            return None
        rows.append(r)
    return max(r['score']+.08*max(0.,r['metrics']['peak_turn_deg']-12) for r in rows)


def leg(surf,nav,arm,hub):
    a=np.array(arm['gate'])
    u=-np.array(arm['outward'])
    best=None
    for line in candidates(nav,a,hub,u,unit(hub-a)):
        q=np.vstack([linear(a-u*500,a)[:-1],line])
        r=surf.curve(q,yaw(u),False)
        if not r or r['metrics']['margin_cm']<38:
            continue
        if best is None or r['score']<best[0]:
            best=r['score'],line
    return best[1] if best else None


def bake_site(surf,nav,lines,site):
    name,position,arms=site
    start=clock()
    centre=np.array(position)*100
    gates=[anchors(surf,lines,r,centre,sign)for r in arms for sign in (-1,1)]
    hub=hub_position(surf,centre,gates)
    legs=[]
    for index,g in enumerate(gates):
        tried=[]
        branch=leg(surf,nav,g,hub)
        while branch is None and len(tried)<6:
            tried.append(g['gate'])
            try:
                g=anchors(surf,lines,g['road'],centre,g['side'],avoid=tried)
            except ValueError:
                break
            branch=leg(surf,nav,g,hub)
        if branch is None:
            # Keep a missing shared edge explicit. Independent movements
            # remain eligible, otherwise fall back to ordinary P4 search.
            g=gates[index]
        g['rejected_anchors']=len(tried)
        gates[index]=g
        legs.append(branch)
    basic=clock()-start
    routes=[]
    for i,j in combinations(range(6),2):
        if i//2==j//2:
            continue
        a,b=gates[i],gates[j]
        u,v=-np.array(a['outward']),np.array(b['outward'])
        shared=[]
        choices=[]
        if legs[i] is not None and legs[j] is not None:
            common=np.vstack([legs[i],legs[j][-2::-1]])
            mid=len(legs[i])-1
            for radius in (350.,210.,100.,0.,700.,1100.,1700.,2400.):
                curve=corner(common,mid,radius)
                cost=rank_curve(surf,curve,u,v)
                if cost is not None:
                    (shared if radius<=350 else choices).append(
                        (cost,curve,'common' if radius<=350 else 'early'))
        base=min(shared,key=lambda r:r[0],default=(None,np.empty((0,3)),'missing'))
        if shared:
            choices.insert(0,base)
        for line in candidates(nav,np.array(a['gate']),np.array(b['gate']),u,v):
            cost=rank_curve(surf,line,u,v)
            if cost is not None:
                choices.append((cost,line,'independent'))
        best=min(choices,key=lambda r:r[0],default=base)
        benefit=base[0]-best[0] if shared else (1000. if choices else 0.)
        routes.append(dict(i=i,j=j,shared=base[1].tolist(),yellow=best[1].tolist(),
                           kind=best[2],benefit=benefit,base=base[0],score=best[0]))
    # Balanced density. One, two or four choices per pair of approach roads.
    # Prioritize the improvement in the static cost. No test traffic is known.
    buckets=defaultdict(list)
    for row in routes:
        buckets[row['i']//2,row['j']//2].append(row)
    for group in buckets.values():
        for rank,row in enumerate(sorted(group,key=lambda r:-r['benefit']),1):
            row['rank']=rank
    preferred=[min((i,i+1),key=lambda k:gates[k]['rank']) for i in (0,2,4)]
    return dict(name=name,arms=arms,centre=centre.tolist(),hub=hub.tolist(),gates=gates,
                legs=[v.tolist() if v is not None else [] for v in legs],routes=routes,preferred=preferred,
                basic_s=basic,all_s=clock()-start)


def bake(args):
    meta=dict(revision=REV,source_sha256=sources(),traffic=digest(DATA),sites=[])
    args.dest.mkdir(parents=True,exist_ok=True)
    with Surface(args.lab,args.bundle/'map',REV) as s,NativePlanner(
            args.bundle/'silver_navigation.dll',args.bundle/'map',revision=REV) as nav:
        data=lanes()
        for site in SITES:
            print('baking',site[0],flush=True)
            row=bake_site(s,nav,data,site)
            meta['sites'].append(row)
            write(args.dest/'network.json',meta)
            print('seconds',round(row['all_s'],2),'preferred',row['preferred'],
                  'pair shapes',sum(r['benefit']>0 for r in row['routes']),flush=True)


def arguments():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('bundle',type=Path)
    p.add_argument('lab',type=Path)
    p.add_argument('dest',type=Path)
    return p.parse_args()


if __name__=='__main__':
    bake(arguments())
