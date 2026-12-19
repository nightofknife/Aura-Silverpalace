"""Continue training from a joint checkpoint. Use paired campaigns, never live inputs."""
import argparse
import json
from pathlib import Path
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.train_red_vine_joint import simulate, joint
from plans.silver_city.src.services.red_vine.env import Observation
from plans.silver_city.src.services.red_vine.score import Card, Joker

# Inputs for the second role's refresh, price sensitivity, drinks, seals and
# the inventory features involved in the failed run. No level or seed lookup.
MARKET_KEYS = [32, 33, 34, 37, 132, 152, 239, 261, 228, 252, 180, 183]
INITIAL = np.array([.55,.9,.15,.1,.08,.06]+[0.]*len(MARKET_KEYS))
SIGMA = np.array([.45,.65,.2,.2,.1,.08, .45,.4,.6,.4,.4,.35,.45,.45,.45,.35,.35,.3])
LOW = np.array([0.,0.,0.,0.,-.2,-.15]+[-1.5]*len(MARKET_KEYS))
HIGH = np.array([2.,2.,.7,.7,.24,.24]+[1.5]*len(MARKET_KEYS))


def observations():
    path = ROOT/'tests/fixtures/red_vine_20114.json'
    for row in json.loads(path.read_text(encoding='utf8')):
        row.update(hand=tuple(Card(**c) for c in row['hand']),
                   jokers=tuple(Joker(**j) for j in row['jokers']),
                   levels={int(k):v for k,v in row['levels'].items()},
                   deck_counts=tuple(map(tuple,row['deck_counts'])),played=())
        yield Observation(**row)


def role_direction(params, role):
    h = params['w0'][-6:].astype(float) + params['b0']
    z = np.maximum(h,0) @ params['w1'] + params['b1']
    jac = ((z>0)*params['w2'].ravel()) @ params['w1'].T * (h>0)
    return np.linalg.lstsq(jac,np.eye(6)[role-1],rcond=None)[0]


def candidate(path, params, direction, vector):
    w = params['w0'].copy()
    w[np.array(MARKET_KEYS)+53] += np.outer(vector[6:],direction)
    np.savez(path, **{**params,'w0':w,'residual':vector[:6].astype(np.float32),
                      'version':joint.V2_VERSION})


def jobs_for(levels, repeats, seed):
    return np.array([(level,seed+i) for i,level in enumerate(levels*repeats)],np.int32)


def fitness(jobs, workers, path):
    stats, points = simulate(jobs,workers,path)
    return [int(stats[:,1].sum()),float(np.log1p(points[:,0]).mean())]


def select_market_scale(base, selected, out, workers):
    """Keep the new hand weights fixed and fit the size of the shop update."""
    jobs = jobs_for([201,201,202,203],2500,37000000)
    with np.load(base, allow_pickle=False) as data:
        previous = data['w0']
    with np.load(selected,allow_pickle=False) as data:
        params = dict(data)
    rows = []
    for ratio in (0.,.25,.5,.75,1.):
        w = previous + (params['w0'] - previous)*ratio if ratio != 1. else params['w0']
        path = out/f'mix-{int(100*ratio)}.npz'
        np.savez_compressed(path,**{**params,'w0':w})
        stats, scores = simulate(jobs,workers,path)
        rows.append(dict(ratio=ratio,wins=int(stats[:,1].sum()),
                         role_wins=[int(stats[jobs[:,0]==k,1].sum()) for k in (201,202,203)],
                         mean=float(scores[:,0].mean()),median=float(np.median(scores[:,0]))))
    (out/'mix.json').write_text(json.dumps(rows,indent=2),encoding='utf8')
    ratio = max(rows,key=lambda r:(r['wins'],r['median']))['ratio']
    return out/f'mix-{int(100*ratio)}.npz'


def train(base, out, workers, generations):
    out.mkdir(exist_ok=True,parents=True)
    with np.load(base,allow_pickle=False) as f:
        params = dict(f)
    direction = role_direction(params,2)
    first = next(observations())
    rng = np.random.default_rng(3274)
    mean, sigma = INITIAL.copy(), SIGMA.copy()
    base_model = joint.JointPolicy(base)
    if base_model.version == joint.V2_VERSION:
        mean[:6] = base_model.residual
    training = sorted(joint.ROOMS)+[201]*14+[202,203]*5
    pool = []
    history = []
    incumbent = mean.copy()
    for epoch in range(generations):
        jobs = jobs_for(training,32,31000000+epoch*10000)
        ranked = []
        for i in range(100):
            vector = incumbent if i==0 else np.clip(rng.normal(mean,sigma), LOW,HIGH)
            path = out/'sample.npz'
            candidate(path,params,direction,vector)
            # Use the real loss as a regression example. Require the larger
            # opening score and permanent chip gain before general evaluation.
            move = joint.JointPolicy(path).hands(first)[0][0]
            if move.points < 8496 or move.growth[0] < 15:
                continue
            ranked.append((fitness(jobs,workers,path),vector))
            if len(ranked)==10:
                break
        if len(ranked)<3:
            raise RuntimeError("Too few candidates match the observed opening")
        ranked.sort(key=lambda pair:pair[0],reverse=True)
        elite = np.array([v for _,v in ranked[:3]])
        mean = .25*mean + .75*elite.mean(axis=0)
        sigma = np.maximum(.15*SIGMA,.4*sigma + .6*elite.std(axis=0))
        incumbent = ranked[0][1]
        checkpoint = out/f'epoch{epoch}.npz'
        candidate(checkpoint,params,direction,incumbent)
        pool.append(checkpoint)
        history.append(dict(epoch=epoch,metrics=ranked[0][0],weights=incumbent.tolist()))
        print(epoch,ranked[0][0],flush=True)
    # Compare every checkpoint on the same held-out full games. Include
    # extra games on the target role, without reusing any training seeds.
    validation = jobs_for(sorted(joint.ROOMS)+[201]*5+[202,203]*2,400,32000000)
    results = {path.name:fitness(validation,workers,path) for path in [base]+pool}
    best = max(pool,key=lambda p:results[p.name])
    (out/'selection.json').write_text(json.dumps(dict(history=history,validation=results,
        selected=best.name),indent=2),encoding='utf8')
    with np.load(best,allow_pickle=False) as data:
        np.savez_compressed(out/'selected.npz', **dict(data))
    print(results, best.name,flush=True)
    model = select_market_scale(base,out/'selected.npz',out,workers)
    print("Candidate for independent evaluation:", model,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=12)
    parser.add_argument('--generations',type=int,default=5)
    args=parser.parse_args()
    if not 1<=args.generations<=50:
        parser.error('Expected 1 to 50 generations')
    train(args.base,args.out,args.workers,args.generations)
