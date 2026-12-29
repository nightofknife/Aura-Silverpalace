"""Reproducible matched timing. One fresh process per run, no game or network."""
import argparse
import json
from pathlib import Path
import os
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('release', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--rounds', type=int, default=3)
    a = p.parse_args()
    release, output = a.release.resolve(), a.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    if not 1 <= a.rounds <= 12:
        raise ValueError('rounds out of bounds')
    env = {**os.environ, 'OPENBLAS_NUM_THREADS':'1', 'OMP_NUM_THREADS':'1', 'MKL_NUM_THREADS':'1',
           'PYTHONDONTWRITEBYTECODE':'1', 'PYTHONUTF8':'1'}
    py = [sys.executable, '-B','-u']
    native = [*py, HERE/'replay.py', release/'silver_navigation.dll', release/'map']
    baseline = [*py, HERE/'baseline.py']
    jobs = []
    def call(tag, cmd):
        print(tag, flush=True)
        with (output / (tag+'.log')).open('w', encoding='utf8') as target:
            subprocess.run(cmd, cwd=ROOT, env=env, check=True, stdout=target, stderr=subprocess.STDOUT)
        jobs.append(tag)
        print((output / (tag+'.log')).read_text(encoding='utf8').splitlines()[-1], flush=True)
        (output/'order.json').write_text(json.dumps(jobs, indent=2), encoding='utf8')

    control = output / 'current1.json'
    for i in range(1,a.rounds+1):
        opts = ['--suites','field','holdout'] if i==1 else ['--suites','field']
        pairs = [('current', [*baseline,output/f'current{i}.json',*opts]),
                 ('native', [*native,control,output/f'native{i}.json',*opts,
                             '--jitter' if i==1 else '--timing-only'])]
        for tag,cmd in (pairs if i%2 else reversed(pairs)):
            call(tag+str(i), cmd)
    call('required', [*native,control,output/'required.json','--precision','required'])
    call('audit', ['node','--max-old-space-size=5500',HERE/'audit.mjs',control,output/'native1.json',
                   output/'native1.native.jitter.json', output/'native1.current.jitter.json',output/'required.json'])
    call('cadence', [*py,HERE/'cadence.py',control,output/'native1.json',output/'required.json'])
    call('roads', ['node',HERE/'road-audit.mjs',output/'current1.frames.json',
                   output/'native1.frames.json',output/'required.frames.json'])
    for name in ('current1','native1','native1.native.jitter','native1.current.jitter','required'):
        rows=json.loads((output/f'{name}.audit.json').read_bytes())
        failures=[r for r in rows if r['suite']!='warmup' and not r['ok']]
        if failures:
            raise ValueError(f'{name}: independent verification failed {failures[:2]}')
    print('All selected paths independently verified',flush=True)


if __name__=='__main__':
    main()
