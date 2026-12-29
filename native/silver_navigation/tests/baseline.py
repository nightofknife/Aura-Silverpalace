"""P0. Time the installed Python + Node planner using historical PC queries only."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter as clock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.navigation_planner import FastestPlanner
from plans.silver_city.src.services.fixed_walker import FixedWalker
from plans.silver_city.src.services.navigation_time import MotionScorer


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    pc = ROOT / 'plans/silver_city'
    scripts = pc / 'map-viewer/scripts'
    services = pc / 'src/services'
    files = list(scripts.glob('navigation-*.mjs')) + [scripts / 'portal-graph.mjs', HERE / 'cases.json']
    for pattern in ('navigation*.py', 'route*.py', 'fixed_walker.py', 'pc_gaits.py', 'local_*.py', 'ground_path.py'):
        files.extend(services.glob(pattern))
    files.extend((pc / 'pc_motion').glob('*.py'))
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(files)}


class Profile(MotionScorer):
    def evaluate(self, walks, *, check=None):
        t = clock()
        r = super().evaluate(walks, check=check)
        self.elapsed += clock()-t
        self.pairs.extend(zip(walks, r['results']))
        return r


def run(out, suites):
    data = json.loads((HERE / 'cases.json').read_bytes())
    history = dict(source_sha256=sources(), suite=suites, workers=4, rows=[])
    t = clock()
    with FastestPlanner(actor=FixedWalker(), rollout_workers=4) as nav:
        history.update(load_s=clock()-t, mesh=nav.info, mesh_revision=nav.info['mesh_revision'], actor=nav.actor.name)
        assert nav.info['mesh_revision'] == data['revision'] and nav._pool is not None
        assert nav.info['road_network']['available'] and nav.info['terrain']['available']
        score = Profile(nav.actor, character=nav.character, pool=nav._pool)
        nav._scorer = score
        print('load', round(history['load_s'], 3), flush=True)
        for suite in ['warmup'] + suites:
            for c in ([dict(n=0, args=data['warmup'])] if suite == 'warmup' else data[suite]):
                score.pairs, score.elapsed = [], 0.
                t = clock()
                plan = nav.plan(**c['args'])
                wall = clock() - t
                row = dict(suite=suite, n=c['n'], wall_s=wall, simulation_s=score.elapsed, status=plan['status'],
                           reason=plan.get('reason'), profile=plan.get('motion'))
                if row['status'] == 'ok':
                    seg, = plan['segments']
                    assert seg['kind'] == 'walk'
                    w, r = next((w, r) for w, r in score.pairs
                                if w['points'] == seg['corners_cm'] and r['status'] == 'reached')
                    row.update(walk=w, result=r, selected=seg['motion'], corridor=seg['corridor'])
                print(suite, row['n'], row['status'], 'ms', round(wall*1000), 'trials', len(score.pairs),
                      'selected', (row.get('selected') or {}).get('seconds'), flush=True)
                history['rows'].append(row)
                write(out, history)
    assert sources() == history['source_sha256'], 'planner changed during capture'
    history['complete'] = True
    write(out, history)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    p.add_argument('--suites', choices=('field','holdout'), nargs='+', default=['field'])
    a = p.parse_args()
    run(a.out, a.suites)
