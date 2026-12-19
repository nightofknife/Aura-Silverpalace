"""Distill ranking gradients into a shared trunk, then select by full-game returns."""
import argparse
import ctypes as ct
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine import joint
from plans.silver_city.src.services.red_vine.market import Market
from plans.silver_city.src.services.red_vine.policy import Policy
from tools.red_vine_native.runtime import SIZE, STATS, play_net, runtime


def distill(seed=317):
    """Fit one sparse embedding using local derivatives of the shared ReLU net.

    Within each activation region the logit difference to PASS is linear.
    Select role embeddings with clearance on both ReLU layers, then solve
    simultaneously for all 2,048 feature directions across all six roles.
    Only the resulting joint input matrix is used during inference.
    """
    (w, b), (u, c), (v, d) = Policy().layers
    targets = Market().weights.astype(float)
    rng = np.random.default_rng(seed)
    anchors = rng.uniform(-8, 8, (8192, 64))
    h = anchors + b
    z = np.maximum(h, 0) @ u + c
    jac = ((z > 0) * v.ravel()) @ u.T * (h > 0)
    clearance = np.minimum(np.abs(h).min(1), np.abs(z).min(1))
    pool = np.argsort(clearance)[-256:]
    groups = rng.choice(pool, (512, 6))
    quality = np.linalg.svd(jac[groups], compute_uv=False)[:, -1]
    indices = groups[quality.argmax()]
    projection = np.linalg.lstsq(jac[indices], targets, rcond=None)[0].T
    assert np.allclose(jac[indices] @ projection.T, targets, atol=1e-5)
    # Scale the context away from ReLU boundaries without changing the slope.
    contexts = h[indices] * 16 - b
    matrix = np.vstack((w, projection, contexts)).astype(np.float32)
    return dict(version="joint-value-1", w0=matrix, b0=b, w1=u, b1=c, w2=v, b2=d)


def simulate(jobs, workers, path=None, reorder=True):
    jobs = np.ascontiguousarray(jobs, dtype=np.int32)
    if (jobs.ndim != 2 or jobs.shape[1]!=2 or not len(jobs) or not 1 <= workers <= 64
            or not set(jobs[:,0]).issubset(joint.ROOMS)):
        raise ValueError("Invalid campaign jobs")
    stats = np.zeros((len(jobs), STATS), np.int32)
    scores = np.zeros((len(jobs), 3), np.float64)
    model = joint.JointPolicy(path) if path else None
    if model is not None and model.packed is not None:
        from tools.red_vine_native.arena import run
        return run(model.packed,jobs,workers,gain=model.gain,reorder=reorder,search=model.search)[:2]
    net = model.net if model else play_net()
    teacher = None if path else Market().weights
    for role in sorted(set(jobs[:,0]//100)) if teacher is not None else [None]:
        idx = np.flatnonzero(jobs[:,0]//100 == role) if role else np.arange(len(jobs))
        batch = np.ascontiguousarray(jobs[idx])
        actor = None if role is None else np.pad(teacher[role-1], (0,SIZE-joint.ACTOR))
        out, points = stats[idx], scores[idx]
        error = ct.create_string_buffer(512)
        if runtime().campaign_scores_v1(net.ctypes.data, net.size, actor.ctypes.data if role else None,
                batch.ctypes.data, len(idx), workers, int(reorder), out.ctypes.data,
                points.ctypes.data, error):
            raise RuntimeError(error.value.decode(errors='replace'))
        stats[idx], scores[idx] = out, points
    return stats, scores


def evaluate(path, jobs, workers, reorder=True):
    stats, scores = simulate(jobs, workers, path, reorder)
    won = stats[:,1].astype(bool)
    return dict(wins=int(won.sum()), games=len(jobs), mean_score=float(scores[:,0].mean()),
                median_score=float(np.median(scores[:,0])),
                mean_log_score=float(np.log1p(scores[:,0]).mean()),
                mean_best_hand=float(scores[:,1].mean()), swaps=int(stats[:,10].sum()),
                levels={str(level):int(won[jobs[:,0]==level].sum()) for level in sorted(set(jobs[:,0]))},
                failures=[[int(l),int(s),int(r)] for (l,s),r in zip(jobs[~won],stats[~won,12])])


def refine(initial, out, workers, seed, generations):
    """Antithetic policy search. Optimize the shared trunk on full campaigns.

    Extra samples for difficult rooms, always on new seeds per generation.
    Every proposed network faces exactly the same deals as its parent.
    """
    rng=np.random.default_rng(seed)
    levels=list(sorted(joint.ROOMS))+[202,203,203,403,503,603]*3
    steps=36*len(levels)
    if seed+steps*generations>=2**31:
        raise ValueError("Seeds overflow")
    parent=initial
    for generation in range(generations):
        jobs=np.array([(levels[i%len(levels)], seed+generation*steps+i)
                       for i in range(steps)],np.int32)
        population=[parent]
        with np.load(parent,allow_pickle=False) as model:
            params=dict(model)
        for k in range(4):
            # The same hidden weights affect all phases, including SWAP/USE.
            scale=(.002,.005,.012,.025)[k]
            noise={name:rng.standard_normal(params[name].shape).astype(np.float32)*scale
                   for name in ('w1','w2','b1')}
            for sign in (-1,1):
                candidate=out/f'g{generation}-p{len(population)}.npz'
                np.savez(candidate,**{name:(w+sign*noise[name] if name in noise else w)
                                      for name,w in params.items()})
                population.append(candidate)
        def fitness(candidate):
            stats,points=simulate(jobs,workers,candidate)
            return int(stats[:,1].sum()),float(np.log1p(points[:,0]).mean())
        metrics=list(map(fitness,population))
        best=max(range(len(metrics)),key=metrics.__getitem__)
        parent=population[best]
        print("generation",generation,metrics[0],metrics[best],parent.name,flush=True)
    return parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--runs', type=int, default=100)
    parser.add_argument('--seed', type=int, default=21000000)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--evaluate', type=Path)
    parser.add_argument('--generations', type=int, default=0)
    parser.add_argument('--no-reorder', action='store_true')
    args=parser.parse_args()
    levels=sorted(joint.ROOMS)
    if args.generations < 0 or (args.generations and (args.no_reorder or args.evaluate)):
        parser.error("Refinement requires training with reordering enabled")
    if not 1<=args.runs or not 0<=args.seed<2**31-args.runs*len(levels):
        parser.error("Invalid seeds")
    args.out.mkdir(exist_ok=True, parents=True)
    jobs=np.array([(level,args.seed+k*len(levels)+i) for k in range(args.runs)
                   for i,level in enumerate(levels)], np.int32)
    paths={'baseline':None}
    if args.evaluate:
        paths['joint']=args.evaluate
    else:
        params=distill()
        for margin in (.0003,.003,.015,.06,.15,.35,.75):
            path=args.out/f'margin-{margin}.npz'
            np.savez_compressed(path, **params, margin=np.array([margin,.2],np.float32))
            paths[str(margin)]=path
    reports={}
    for name,path in paths.items():
        row=evaluate(path,jobs,args.workers,not args.no_reorder)
        print(name,{k:v for k,v in row.items() if k not in ('levels','failures')},flush=True)
        reports[name]=row
        (args.out/'report.json').write_text(json.dumps(dict(seed=args.seed,runs=args.runs,
            reorder=not args.no_reorder,results=reports),indent=2),encoding='utf8')
    if not args.evaluate:
        best=max(list(paths)[1:],key=lambda k:(reports[k]['wins'],reports[k]['mean_score']))
        chosen=paths[best]
        if args.generations:
            candidate=refine(chosen,args.out,args.workers,args.seed+len(jobs),args.generations)
            validation=jobs.copy()
            validation[:,1]+=len(jobs)+args.generations*36*(len(levels)+18)
            rows=[evaluate(f,validation,args.workers) for f in (chosen,candidate)]
            (args.out/'selection.json').write_text(json.dumps(rows,indent=2),encoding='utf8')
            if (rows[1]['wins'],rows[1]['mean_log_score'])>(rows[0]['wins'],rows[0]['mean_log_score']):
                chosen=candidate
        (args.out/joint.MODEL.name).write_bytes(chosen.read_bytes())
        print("Selected",chosen,flush=True)


if __name__=='__main__':
    main()
