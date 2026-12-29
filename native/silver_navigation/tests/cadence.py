"""Recover the full clock of immutable selected routes, including stop frames.

The normal trace omits displacement <= 0.05 cm. Capture states from an isolated
simulation environment and check exact reproduction of every saved prediction.
No patches to the route, movement policy or production environment.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
from baseline import write
from plans.silver_city.src.services.navigation_time import MotionScorer, _path
from plans.silver_city.src.services.fixed_walker import FixedWalker


class Monitor:
    def __init__(self, delegate):
        self.env = delegate
        self.frames = []

    def reset(self, **kwargs):
        self.frames.clear()
        return self.env.reset(**kwargs)

    def drive(self, *args, **kwargs):
        state = self.env.drive(*args, **kwargs)
        self.frames.append((state.x, state.y, kwargs['dt']))
        return state


def evaluate(row):
    scorer = MotionScorer(FixedWalker())
    observer = Monitor(scorer.env)
    scorer.env = observer
    walk = row['walk']
    out = scorer._roll(_path(walk), walk['pose'], None, rolling=True)
    if row['result'] != out:
        raise ValueError(f'Prediction changed at {row["suite"]}/{row["n"]}')
    trace = out['trace']
    prev = walk['points'][0]
    n = 0
    frames = [list(prev) + [0.]]
    z = prev[2]
    for x,y,dt in observer.frames:
        if math.hypot(prev[0]-x,prev[1]-y) > .05:
            if trace[n:n+2] != [round(x,3),round(y,3)]:
                raise ValueError('Trace lost synchronization')
            z = trace[n+2]
            prev = (x,y,z)
            n += 3
        frames.append([round(x,3),round(y,3),z,dt])
    assert n == len(trace)
    assert abs(sum(f[3] for f in frames)-out['seconds']) < .0001
    return dict(suite=row['suite'],n=row['n'],frames=frames)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths',nargs='+',type=Path)
    options = parser.parse_args()
    with ProcessPoolExecutor(max_workers=4) as pool:
        for path in options.paths:
            rows = [r for r in json.loads(path.read_bytes())['rows'] if r['suite'] != 'warmup']
            results = list(pool.map(evaluate, rows))
            write(path.with_suffix('.frames.json'),results)
            print(path.name, len(results),'checked',sum(len(t['frames'])-1 for t in results), 'ticks',flush=True)
