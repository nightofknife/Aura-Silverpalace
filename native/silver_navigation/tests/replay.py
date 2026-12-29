"""Time only committed planning work. Afterwards score the selected paths
independently with the frozen production simulator, without loading the game."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter as clock

from baseline import HERE, sources, write, digest
sys.path.insert(0, str(HERE.parent))
from bindings import NativePlanner
from routing import resolve
from plans.silver_city.src.services.navigation_time import MotionScorer, _path
from plans.silver_city.src.services.route_rollouts import open_workers
from plans.silver_city.src.services.fixed_walker import FixedWalker


def fingerprint(c):
    return hashlib.sha256(json.dumps(c['walk'], sort_keys=True).encode()).hexdigest()


def run(args):
    cases = json.loads((HERE / 'cases.json').read_bytes())
    base = json.loads(args.baseline.read_bytes())
    if not base.get('complete') or sources() != base['source_sha256']:
        raise RuntimeError('Production source or case set changed since recording')
    record = dict(source_sha256=sources(), dll_sha256=digest(args.dll), mesh_revision=cases['revision'],
                  policy=args.precision, workers=4, rows=[])
    actor = FixedWalker()
    pool = open_workers(actor, 'Munin', 4)
    if pool is None:
        raise RuntimeError('Benchmark requires the same four offline workers as the control group')
    try:
        score = MotionScorer(actor, pool=pool)
        evaluate = lambda walks: score.evaluate(walks)['results']
        t = clock()
        with NativePlanner(args.dll, args.bundle, revision=cases['revision'],street_policy=args.streets) as nav:
            record['load_s'] = clock()-t
            record['street_info']=nav.street_info
            record['streets']=args.streets
            if nav.street_info['loaded']:
                record['streets_sha256']=digest(args.bundle/'streets.bin')
            # An identical unrelated walk preloads the offline prediction pool.
            warm = resolve(nav, cases['warmup'], evaluate=evaluate, precision='required')
            record['warmup'] = dict(status=warm['status'], elapsed=warm['wall_s'])
            print('load', round(record['load_s'], 3), 'warmup', warm['status'], flush=True)
            for suite in args.suites:
                for c in cases[suite]:
                    if args.only and c['n'] not in args.only:
                        continue
                    out = resolve(nav, c['args'], evaluate=evaluate, precision=args.precision)
                    row = dict(suite=suite, n=c['n'], status=out['status'], reason=out.get('reason'),
                               stats=out['stats'], core_s=out['core_s'], wall_s=out['wall_s'],
                               precision_s=out['precision_s'], profile=out['profile'],
                               attempts=out.get('attempts', 0),street=out.get('street',{}),
                               fallback=out.get('fallback'),recovery=out.get('recovery'))
                    if out['status'] == 'ok':
                        candidate = out['selected']
                        row.update(**candidate, checked=out['checked'], identity=fingerprint(candidate),
                                   result=out['result'])
                    record['rows'].append(row)
                    print(suite, c['n'], row['status'], 'core/total ms', round(1000*row['core_s']),
                          round(1000*row['wall_s']), 'verified candidates', row['attempts'],
                          'pick', row.get('index'), flush=True)
                write(args.out, record)
            # Re-evaluate winners with a separate cache. Never replace the
            # winner based on these offline acceptance measurements.
            if not args.timing_only:
                valid = [r for r in record['rows'] if r['status']=='ok']
                oracle = MotionScorer(actor, pool=pool)
                for start in range(0, len(valid), 4):
                    batch = valid[start:start+4]
                    replies = oracle.evaluate([r['walk'] for r in batch])['results']
                    for row, result in zip(batch, replies):
                        if row['checked'] and row['result'] != result:
                            raise RuntimeError('Selected prediction did not reproduce')
                        row['result'] = result
                        print('oracle', row['suite'], row['n'], result['status'], result.get('seconds'), flush=True)
                write(args.out, record)
            if args.jitter:
                replay_jitter(args, base, record, score)
    finally:
        pool.shutdown(wait=True)
    assert sources() == record['source_sha256']
    record['complete'] = True
    write(args.out, record)


def replay_jitter(args, baseline, native, score):
    scenarios = [(-4, (.04,.06,.045,.055)), (4, (.06,.04,.055,.045))]
    for kind, data in [('current',baseline),('native',native)]:
        out = dict(mesh_revision=native['mesh_revision'], rows=[])
        for row in data['rows']:
            if row['suite'] != 'field' or not row.get('walk'):
                continue
            item = row['walk']
            for yaw, intervals in scenarios:
                pose = list(item['pose'])
                pose[0] += yaw
                r = score._roll(_path(item), pose, None, rolling=True, intervals=intervals)
                out['rows'].append(dict(n=row['n'], suite='field', variant=yaw, intervals=intervals,
                                        corridor=row['corridor'], walk=item, result=r))
                print('jitter', kind, row['n'], yaw, r['status'], r.get('seconds'), flush=True)
        write(args.out.with_suffix('.'+kind+'.jitter.json'),out)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dll', type=Path)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--suites', choices=('field', 'holdout'), nargs='+', default=['field'])
    parser.add_argument('--precision', choices=('auto', 'required'), default='auto')
    parser.add_argument('--streets',choices=('auto','off','early','cross'),default='auto')
    parser.add_argument('--only', nargs='+', type=int)
    parser.add_argument('--timing-only', action='store_true')
    parser.add_argument('--jitter', action='store_true')
    run(parser.parse_args())
