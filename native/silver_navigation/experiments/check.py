"""Independently replay each distinct selected path of the short street experiment."""
import sys
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import json
import hashlib
import math
import subprocess

HERE=Path(__file__).resolve().parent
TESTS=HERE.parent/'tests'
sys.path.insert(0,str(TESTS))
from cadence import Monitor
from baseline import write
from plans.silver_city.src.services.navigation_time import MotionScorer, _path
from plans.silver_city.src.services.fixed_walker import FixedWalker


def simulate(walk):
    scorer=MotionScorer(FixedWalker())
    obs=Monitor(scorer.env)
    scorer.env=obs
    out=scorer._roll(_path(walk),walk['pose'],None,rolling=True)
    previous=walk['points'][0]
    frames=[list(previous)+[0.]]
    n=0
    for x,y,dt in obs.frames:
        if math.dist(previous[:2],(x,y))>.05:
            assert out['trace'][n:n+2]==[round(x,3),round(y,3)]
            previous=(x,y,out['trace'][n+2])
            n+=3
        frames.append([round(x,3),round(y,3),previous[2],dt])
    assert n==len(out['trace'])
    return out,frames


def key(walk):
    return hashlib.sha256(json.dumps(walk,sort_keys=True).encode()).hexdigest()


def main(folder, previous, batch_sweep=False):
    info=json.loads((folder/'sample.json').read_bytes())
    all_rows=[json.loads(l)for l in (folder/'queries.jsonl').read_bytes().splitlines()]
    first=[r for r in all_rows if r['round']==0]
    # In the end-to-end trial P4 can explicitly return no verified route.
    # Keep those records in the denominator but never fabricate a walk.
    missing=[r for r in first if not r.get('walk') and r.get('status','ok')!='ok']
    if missing:
        print('unavailable',[(r['mode'],r['n'],r['status']) for r in missing],flush=True)
        write(folder/'unavailable.json',missing)
    examples=[r for r in first if r.get('walk') or r.get('status','ok')=='ok']
    jobs={}
    for row in examples:
        if not row.get('walk'):
            raise ValueError(f'No path on {row["n"]} in {row["mode"]}')
        row['key']=key(row['walk'])
        jobs[row['key']]=row['walk']
    print(len(examples),'routes',len(jobs),'distinct selected paths',flush=True)
    answers={}
    if previous:
        # For a same-session density sensitivity test only. Equality includes
        # every XYZ knot, floor row, initial pose, tolerance and rolling flag.
        prior=json.loads((previous/'replay.json').read_bytes())
        if prior['mesh_revision']!=info['mesh_revision']:
            raise ValueError('Wrong reference map')
        frames=json.loads((previous/'replay.frames.json').read_bytes())
        for r,f in zip(prior['rows'],frames,strict=True):
            assert r['suite']==f['suite'] and r['n']==f['n']
            k=key(r['walk'])
            if k in jobs and jobs[k]==r['walk']:
                answers[k]=(r['result'],f['frames'])
    todo=[k for k in jobs if k not in answers]
    print('additional simulations',len(todo),flush=True)
    if todo:
        with ProcessPoolExecutor(max_workers=min(4,len(todo))) as pool:
            answers.update(zip(todo,pool.map(simulate,[jobs[k] for k in todo])))
    rows=[];ticks=[]
    for r in examples:
        s,c=answers[r['key']]
        q=dict(n=r['n'],suite=r['mode'])
        rows.append(dict(**q,walk=r['walk'],corridor=r['corridor'],result=s))
        ticks.append(dict(**q,frames=c))
    write(folder/'replay.json',dict(mesh_revision=info['mesh_revision'],rows=rows))
    write(folder/'replay.frames.json',ticks)
    subprocess.run(['node',TESTS/'road-audit.mjs',folder/'replay.frames.json'],check=True)
    if not batch_sweep:
        subprocess.run(['node','--max-old-space-size=5500',TESTS/'audit.mjs',folder/'replay.json'],check=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--same-session',type=Path)
    parser.add_argument('--batch-sweep',action='store_true',help='Run tests/audit.mjs separately on the output(s)')
    args=parser.parse_args()
    main(args.folder,args.same_session,args.batch_sweep)
