"""Offline V9 invariants. Includes maps with coincident XY and separate Z."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import json
import math
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bindings import NativePlanner, library
from routing import resolve

EXAMPLES = json.loads((HERE/'examples.json').read_bytes())
CASES = json.loads((HERE/'cases.json').read_bytes())


class Ground(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nav = NativePlanner(args.dll, args.bundle, revision=CASES['revision'])

    @classmethod
    def tearDownClass(cls):
        cls.nav.close()

    def test_manifest(self):
        lib = library(args.dll)
        msg = ct.create_string_buffer(512)
        ctx = lib.sc_open(str(args.bundle.resolve()).encode(), b'0'*64, msg, len(msg))
        self.assertFalse(ctx)
        self.assertIn(b'revision', msg.value)

    def test_vertical_layers(self):
        data = EXAMPLES['levels']
        start, end = [self.nav.locate(data[k]) for k in ('feet_cm','goal_cm')]
        self.assertEqual(start['status'], 'ok')
        self.assertEqual(end['status'], 'ok')
        self.assertNotEqual(start['surface'], end['surface'])
        self.assertNotEqual(self.nav.locate(start['feet_cm'], end['surface'])['status'],'ok')
        self.assertNotEqual(self.nav.portal(start['surface'],end['surface'])['status'],'ok')
        r = self.nav.plan(**data, limit=1)
        self.assertEqual(r['status'],'ok')
        line = r['candidates'][0]
        self.assertGreater(line['metrics']['length_cm'],abs(start['feet_cm'][2]-end['feet_cm'][2]))
        self.assertEqual(line['corridor'][0],start['surface'])
        self.assertEqual(line['corridor'][-1],end['surface'])

    def test_unconnected(self):
        plan = self.nav.plan(**EXAMPLES['island'])
        self.assertEqual(plan['status'],'coverage_unknown')
        self.assertEqual(plan['reason'],'disconnected_ground_components')
        self.assertFalse(plan['candidates'])
        self.assertEqual(plan['stats']['expansions'],0)

    def test_bad_input(self):
        feet = CASES['field'][0]['args']['feet_cm']
        with self.assertRaises(ValueError):
            self.nav.plan((0.,math.nan,0.),feet)
        self.assertNotEqual(self.nav.plan(feet,(0.,0.,-100000.))['status'],'ok')
        with self.assertRaises(ValueError):
            self.nav.plan(feet,feet,capabilities=['hook'])
        self.assertEqual(self.nav.plan(feet,feet,workers=5)['status'],'invalid_request')
        self.assertEqual(self.nav.plan(feet,feet)['status'],'ok')

    def test_corridor_and_revision(self):
        route = self.nav.plan(**CASES['field'][1]['args'])
        candidate = route['candidates'][0]
        line, corridor = candidate['walk'], candidate['corridor']
        self.assertEqual(len(line['points']),len(line['heights'])+1)
        for a,b in zip(corridor,corridor[1:]):
            gate = self.nav.portal(a,b)
            self.assertEqual(gate['status'],'ok')
            self.assertGreater(math.dist(*gate['endpoints_cm']),0)
        self.assertEqual(self.nav.validate(candidate,line['points'][-1])['status'],'invalid_trace')
        bad = list(line['points'][0])
        bad[2] += 90.
        self.assertEqual(self.nav.validate(candidate,bad)['status'],'invalid_trace')
        self.nav.plan(**CASES['field'][0]['args'])
        self.assertEqual(self.nav.validate(candidate,line['points'][0])['status'],'discard_stale')

    def test_explicit_verification(self):
        out = resolve(self.nav,CASES['field'][0]['args'],precision='required')
        self.assertEqual(out['status'],'verification_required')
        out = resolve(self.nav,CASES['field'][0]['args'],precision='required',
                      evaluate=lambda batch:[dict(status='miss') for _ in batch])
        self.assertEqual(out['reason'],'no_feasible_prediction')
        self.assertNotIn('selected',out)

    def test_threads_and_height(self):
        def run(data):
            out = self.nav.plan(**data['args'],workers=4,limit=2)
            self.assertEqual(out['status'],'ok')
            for route in out['candidates']:
                w = route['walk']
                for p,q,heights in zip(w['points'],w['points'][1:],w['heights']):
                    self.assertAlmostEqual(p[2],heights[0],places=4)
                    self.assertAlmostEqual(q[2],heights[-1],places=4)
                    self.assertTrue(all(abs(a-b)<=45.01 for a,b in zip(heights,heights[1:])))
            return out['candidates']
        with ThreadPoolExecutor(max_workers=2) as pool:
            concurrent = list(pool.map(run,CASES['field']))
        for data, routes in zip(CASES['field'],concurrent):
            serial = self.nav.plan(**data['args'],workers=1,limit=2)['candidates']
            for c in serial+routes:
                c.pop('revision')
            self.assertEqual(len(serial),len(routes))
            self.assertTrue(serial==routes, 'parallel geometry changed at '+str(data['n']))

    def test_long_range(self):
        for name in ('street','long'):
            out = self.nav.plan(**EXAMPLES[name],limit=1)
            self.assertEqual(out['status'],'ok')
            if name == 'long':
                self.assertTrue(out['street']['hit'] or out['stats']['shortcuts']>0)
                self.assertGreater(out['candidates'][0]['metrics']['length_cm'],100000)
            print(name, out['stats']['total_ms'], 'ms', len(out['candidates'][0]['corridor']), 'faces')

    def test_street_selection(self):
        if not (args.bundle/'streets.bin').exists():
            self.skipTest('base-only bundle')
        self.assertEqual(self.nav.street_info['mode'],1)
        self.assertGreater(self.nav.street_info['edges'],0)
        request=next(x['args'] for x in CASES['field'] if self.nav.plan(**x['args'])['street']['hit'])
        first=self.nav.plan(**request)
        self.assertGreater(len(first['street']['edge_ids']),0)
        for candidate in first['candidates']:
            proof=self.nav._street_report(candidate['index'])
            self.assertTrue(proof['hit'])
            self.assertTrue(all(e<proof['edges'] for e in proof['edge_ids']))
            self.assertLessEqual(proof['retained_cm'],proof['span_cm'])
            self.assertEqual(candidate['walk']['points'][0],self.nav.locate(request['feet_cm'])['feet_cm'])
            self.assertEqual(candidate['walk']['points'][-1],self.nav.locate(request['goal_cm'])['feet_cm'])
            self.assertTrue(all(self.nav.portal(i,j)['status']=='ok' for i,j in
                                zip(candidate['corridor'],candidate['corridor'][1:])))
        with self.nav.plain_search():
            ordinary=self.nav.plan(**request)
            self.assertEqual(ordinary['street']['mode'],0)
            self.assertFalse(ordinary['street']['edge_ids'])
        self.assertEqual(self.nav.plan(**request)['street']['edge_ids'],first['street']['edge_ids'])

    def test_failed_street_prediction_restores_mode(self):
        if not self.nav.street_info['loaded']:
            self.skipTest('base-only bundle')
        request=next(x['args'] for x in CASES['field'] if self.nav.plan(**x['args'])['street']['hit'])
        result=resolve(self.nav,request,precision='required',
                       evaluate=lambda walks:[dict(status='miss')for w in walks])
        self.assertEqual(result['status'],'coverage_unknown')
        self.assertEqual(result['fallback'],'street_motion_rejected')
        self.assertFalse(result['street']['hit'])
        self.assertEqual(self.nav._street_report()['mode'],1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dll',type=Path)
    parser.add_argument('bundle',type=Path)
    args = parser.parse_args()
    unittest.main(argv=sys.argv[:1],verbosity=2)
