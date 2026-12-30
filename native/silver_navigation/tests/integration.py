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

    def test_static_route(self):
        for case in CASES['field']:
            with self.subTest(station=case['n']):
                primary = self.nav.plan(**case['args'])['candidates'][0]
                route = resolve(self.nav, case['args'])
                self.assertEqual(route['status'], 'ok')
                self.assertEqual(route['stats']['candidates'], 1)
                self.assertEqual(route['selected']['walk'], primary['walk'])
                self.assertEqual(route['estimated_seconds'], primary['metrics']['estimate_s'])
                self.assertEqual(route['cost_model'], 'native_estimate')
                self.assertNotIn('verify_motion', route['selected']['metrics'])
                segment, = route['segments']
                self.assertEqual(segment['corridor'], primary['corridor'])
                self.assertEqual(segment['heights_cm'], primary['walk']['heights'])
                self.assertEqual(segment['corners_cm'], primary['walk']['points'])

    def test_static_short_walk_and_disconnected(self):
        point = CASES['field'][0]['args']['feet_cm']
        out = resolve(self.nav, dict(feet_cm=point, goal_cm=point))
        self.assertEqual(out['status'], 'ok')
        self.assertAlmostEqual(out['segments'][0]['length_cm'], 0)
        out = resolve(self.nav, EXAMPLES['island'])
        self.assertEqual(out['status'], 'coverage_unknown')
        self.assertEqual(out['reason'], 'disconnected_ground_components')
        self.assertNotIn('segments', out)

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

    def test_route_uses_one_native_query(self):
        from unittest.mock import patch
        with patch.object(self.nav, 'plan', wraps=self.nav.plan) as plan, \
                patch.object(self.nav, 'validate', side_effect=AssertionError('unexpected trace replay')):
            route = resolve(self.nav, CASES['field'][5]['args'])
            self.assertEqual(route['status'], 'ok')
            self.assertEqual(route['selected']['index'], 0)
            plan.assert_called_once_with(**CASES['field'][5]['args'], limit=1)

    def test_baked_corridor_continuity(self):
        if not (args.bundle/'street-sides.csv').is_file():
            self.skipTest('no continuous street survey')
        import csv
        from collections import defaultdict
        sys.path.insert(0, str(HERE.parent/'tools'))
        from street_data import StreetData

        graph = StreetData(args.bundle)
        summary = json.loads((args.bundle/'street-summary.json').read_bytes())
        narrow = 'parallel_arcs' in summary
        arcs = {}
        arrivals = defaultdict(list)
        neighbours = defaultdict(set)
        for i, e in enumerate(graph.edges):
            if e['kind'] >= 3:  # Exclude intentional crosswalks and off-street connectors.
                continue
            a, b = int(e['start']), int(e['end'])
            self.assertNotIn((a, b), arcs)
            self.assertGreaterEqual(e['radius'], 450.)
            self.assertGreaterEqual(e['room'], 25. if narrow else 56.699)
            if narrow:
                # A short crossing may be part of a continuous sidewalk.
                # A run parallel to traffic is never a valid way to bridge it.
                self.assertEqual(e['along'], 0., i)
                if e['kind'] == 0:
                    self.assertLessEqual(e['lane'], 760., i)
            arcs[a, b] = i
            neighbours[a].add(b)
            first = graph.line(i)[:2, :2]
            arrivals[a].append((float(e['entry']), math.dist(*first)))
        self.assertTrue(arcs)
        for (a, b), i in arcs.items():
            # Check the XY geometry as well as the two directed proofs.
            self.assertIn((b, a), arcs)
            if a < b:
                self.assertTrue((graph.line(i)[:, :2] == graph.line(arcs[b, a])[::-1, :2]).all())
        for node, directions in arrivals.items():
            # These are chord bearings, not the analytic endpoint derivatives.
            # Test the actual turn over the distance between chord midpoints.
            # Opposite travel directions share the same tangent axis.
            for i, (a, da) in enumerate(directions):
                for b, db in directions[:i]:
                    turn = abs(math.remainder(a-b, math.pi))
                    self.assertLessEqual(turn, (da+db)/2/450. + 1e-6, node)
        survey = defaultdict(list)
        with (args.bundle/'street-sides.csv').open(encoding='ascii') as rows:
            for row in csv.DictReader(rows):
                survey[int(row['strip']), int(row['side'])].append(int(row['node']))
        self.assertEqual(set(survey), {(i, side) for i in range(len(graph.meta['strips'])) for side in (0, 1)})
        for key, nodes in survey.items():
            self.assertGreaterEqual(len(nodes), 2, key)
            for a, b in zip(nodes, nodes[1:]):
                self.assertIn((a, b), arcs, key)
                self.assertEqual(graph.edges[arcs[a, b]]['kind'], 0)
        todo = [next(iter(neighbours))]
        seen = set(todo)
        for a in todo:
            for b in neighbours[a] - seen:
                seen.add(b)
                todo.append(b)
        self.assertEqual(seen, set(neighbours), 'Street network needs a crossing or local bypass to connect')
        self.assertEqual(summary['breaks'], 0)
        if narrow:
            self.assertEqual(summary['parallel_arcs'], 0)
            self.assertEqual(summary['narrow_arcs'], sum(graph.edges[i]['room'] < 56.7 for i in arcs.values()))
            # The elevated pavement beside road 325 has no need to enter
            # the traffic band in either direction. Follow the actual sides
            # so this check is independent of the baked node numbering.
            for (strip, side), nodes in survey.items():
                if graph.meta['strips'][strip]['road'] == '325':
                    for a, b in zip(nodes, nodes[1:]):
                        for i in (arcs[a,b], arcs[b,a]):
                            self.assertEqual(graph.edges[i]['lane'], 0., (strip, side, i))

    def test_local_sidewalks_and_four_way_links(self):
        """Inspect baked curves, not alternate paths through the rest of town."""
        if not (args.bundle/'street-sides.csv').is_file():
            self.skipTest('no street survey')
        from junction_links import inspect_movements, recrossed_forks, row_data
        graph, sides, hubs = row_data(args.bundle)
        self.assertEqual(list(recrossed_forks(graph)), [])
        rows = inspect_movements(graph, sides, hubs)
        four = [r for r in rows if r['mouths'] == 4]
        self.assertEqual(len(four), 21 * 8)
        self.assertEqual(len([r for r in rows if r['kind'] == 'perimeter']), 263)
        self.assertEqual([r for r in rows if not r.get('reverse')], [])
        for row in rows:
            self.assertGreaterEqual(row['margin_cm'], 25., row)
            self.assertGreaterEqual(row['radius_cm'], 450., row)
        # V9 regression sites use traffic junction labels, never generated edge IDs.
        for name, count in [('#250', 2), ('#1001003008', 3), ('#116', 4)]:
            outer = [r for r in rows if r['name'] == name and r['kind'] == 'perimeter']
            self.assertEqual(len(outer), count, name)
            self.assertTrue(all(r['lane_cm'] == 0 for r in outer), outer)
        straight = [r for r in four if r['name'] == '#116' and r['kind'] == 'straight']
        self.assertEqual(len(straight), 4)

    def test_narrow_turn_static_route(self):
        survey = args.bundle/'street-sides.csv'
        if not survey.is_file() or 'parallel_arcs' not in json.loads((args.bundle/'street-summary.json').read_bytes()):
            self.skipTest('no narrow street survey')
        import csv
        sys.path.insert(0, str(HERE.parent/'tools'))
        from street_data import StreetData
        data = StreetData(args.bundle)
        with survey.open(encoding='ascii') as stream:
            rows = list(csv.DictReader(stream))

        def side(road):
            return [int(row['node']) for row in rows if row['side'] == '1' and
                    data.meta['strips'][int(row['strip'])]['road'] == road]

        # V9, outside of the raised 325/321 junction. Keep the endpoint
        # request independent of the changing graph indices.
        start, goal = side('325')[-3], side('321')[3]
        request = dict(feet_cm=data.nodes[start]['p'].tolist(), goal_cm=data.nodes[goal]['p'].tolist(),
                       gait='Sprint', velocity_xy_cm_s=(150., -683.))
        result = resolve(self.nav, request)
        self.assertTrue(result['street']['hit'])
        self.assertEqual(result['status'], 'ok')
        best = result['selected']['metrics']
        self.assertGreaterEqual(best['margin_cm'], 25.)
        self.assertLess(best['margin_cm'], 56.7)
        self.assertEqual(best['lane_cm'], 0.)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dll',type=Path)
    parser.add_argument('bundle',type=Path)
    args = parser.parse_args()
    unittest.main(argv=sys.argv[:1],verbosity=2)
