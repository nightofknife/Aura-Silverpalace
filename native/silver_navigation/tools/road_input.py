"""Convert the local PC motor-lane archive to undirected road sections.

Preserve every source lane and its end relationships. A shared road number is
not sufficient to pair two splines. Unequal, branching or vertically separated
lanes keep their own strips. Pedestrian edges are authorized later by V9 alone.
"""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

ARCHIVE = Path(__file__).resolve().parents[3]/'plans/silver_city/data/traffic/sp_ow_main.npz'


def load(archive):
    with np.load(archive,allow_pickle=False) as f:
        manifest=json.loads(f['manifest'].tobytes())
        origins,steps=f['origins'],f['steps']
    assert manifest['map_id']=='SP_OW_Main' and manifest['schema']==1
    assert len(manifest['lines'])==len(origins) and steps.shape[0]==3
    begin=0
    lines={}
    for i,(tag,spec) in enumerate(manifest['lines'].items()):
        end=begin+spec[1]
        if not tag.startswith('tram:'):
            xyz=np.concatenate((origins[i:i+1],origins[i]+np.cumsum(steps[:,begin:end].T,axis=0)))*.1
            lines[tag]=xyz
        begin=end
    assert begin==steps.shape[1]
    return manifest,lines


def resample(xyz,n):
    s=np.r_[0,np.cumsum(np.linalg.norm(np.diff(xyz[:,:2],axis=0),axis=1))]
    return np.stack([np.interp(np.linspace(0,s[-1],n),s,c)for c in xyz.T],axis=1)


def split(manifest,lines):
    specs=manifest['lines']
    roads=defaultdict(list)
    junctions=defaultdict(list)
    incoming=defaultdict(list)
    group=lambda tag:tag.split(':',1)[0]
    for tag in sorted(lines):
        (roads if specs[tag][4] is None else junctions)[group(tag)].append(tag)
        for following in specs[tag][2]:
            assert following in lines
            incoming[following].append(tag)
    # Disjoint sets of street ends. A direct road-to-road change (including
    # a change of identifier at a straight seam) is a separate small junction.
    parent={}
    def find(x):
        v=parent.setdefault(x,x)
        if v!=x:
            parent[x]=find(v)
        return parent[x]
    def union(x,y):
        x,y=find(x),find(y)
        if x!=y:
            parent[max(x,y)]=min(x,y)

    def end_links(tag,exit_side):
        return specs[tag][2] if exit_side else incoming[tag]
    for tags in roads.values():
        for tag in tags:
            for end in (0,1):
                t=f'{tag}/{end}'
                find(t)
                for other in end_links(tag,end):
                    if group(other) in junctions:
                        union(t,'#'+group(other))
                    else:
                        union(t,f'{other}/{1-end}')
    parts=[]
    separate=[]
    for key,tags in sorted(roads.items()):
        match=len(tags)==2
        if match:
            a,b=tags
            x,y=resample(lines[a],51),resample(lines[b][::-1],51)
            delta=x-y
            # Detect unmatched turn lanes and misaligned split locations.
            match=(np.linalg.norm(delta[:,:2],axis=1).max()<=2600 and abs(delta[:,2]).max()<=150)
            for end in (0,1):
                near=[find(f'{a}/{end}'),find(f'{b}/{1-end}')]
                if all(v.startswith('#') for v in near) and near[0]!=near[1]:
                    match=False
            if match:
                union(a+'/0',b+'/1')
                union(a+'/1',b+'/0')
            else:
                separate.append(key)
        for corridor in ([tags] if match else [[s] for s in tags]):
            n=1+int(np.ceil(max(specs[x][0] for x in corridor)/150))
            a=resample(lines[corridor[0]],n)
            if len(corridor)==2:
                b=resample(lines[corridor[1]][::-1],n)
                center=(a+b)*.5
                tangent=np.gradient(center[:,:2],axis=0)
                tangent/=np.maximum(1.,np.linalg.norm(tangent,axis=1)[:,None])
                delta=a[:,:2]-b[:,:2]
                width=np.abs(delta[:,0]*tangent[:,1]-delta[:,1]*tangent[:,0])*.5
            else:
                center=a
                width=np.zeros(n)
            parts.append(dict(road=key,lanes=corridor,points=np.column_stack((center,width))))
    roots=sorted(set(map(find,parent)))
    assert set('#'+v for v in junctions)<=set(roots)
    for row in parts:
        tag=row['lanes'][0]
        row['ends']=[roots.index(find(f'{tag}/{j}'))for j in (0,1)]
        row['length_cm']=float(np.linalg.norm(np.diff(row['points'][:,:2],axis=0),axis=1).sum())
    for v in junctions:
        assert any(roots.index('#'+v) in r['ends']for r in parts)
    assert sorted(k for p in parts for k in p['lanes'])==sorted(k for g in roads.values()for k in g)
    return roots,parts,dict(road_ids=len(roads),junction_ids=len(junctions),
                            motor_lanes=len(lines),turn_splines=sum(map(len,junctions.values())),
                            unmatched_pairs=separate,rail_splines=len(specs)-len(lines),
                            road_lanes=sum(map(len,roads.values())))


def export(folder,archive=ARCHIVE):
    meta=json.loads((folder/'inputs.json').read_bytes())
    raw=hashlib.sha256(archive.read_bytes()).hexdigest()
    if raw!=meta['road_sha256']:
        raise ValueError('The street archive differs from the one used for this mesh')
    manifest,lines=load(archive)
    roots,parts,info=split(manifest,lines)
    ends=Counter(h for r in parts for h in r['ends'])
    info.update(segments=len(parts),nodes=len(roots),degrees=dict(Counter(ends.values())),
                revision=meta['revision'],source_sha256=raw,source_build=manifest['input_mesh_set'],
                centre_length_m=sum(v['length_cm']for v in parts)/100)
    print(json.dumps(info),flush=True)
    save=folder/'streets.txt'
    with save.open('w',encoding='ascii',newline='\n') as f:
        print('SCSTREET1',meta['revision'],len(roots),len(parts),file=f)
        for k,r in enumerate(roots):
            print(k,int(r.startswith('#')),file=f)
        for k,r in enumerate(parts):
            print(k,*r['ends'],len(r['points']),file=f)
            np.savetxt(f,r['points'],fmt='%.5f')
    info['junctions']=roots
    info['strips']=[{k:v for k,v in part.items()if k!='points'} for part in parts]
    (folder/'streets.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8')
    return info


if __name__=='__main__':
    export(Path(sys.argv[1]))
