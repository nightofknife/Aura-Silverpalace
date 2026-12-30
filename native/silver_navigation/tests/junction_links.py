"""Check actual published turns, including branches that share a prefix.

This audit uses existing street-side and tangent data only. It neither invokes
a route planner nor assumes that global connectivity proves local continuity.
"""
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
import math
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from street_data import StreetData


def row_data(directory):
    data = StreetData(directory)
    with (directory/'street-sides.csv').open(encoding='ascii') as f:
        sides = defaultdict(list)
        for row in csv.DictReader(f):
            sides[int(row['strip']), int(row['side'])].append(int(row['node']))
    with (directory/'street-junctions.csv').open(encoding='ascii') as f:
        hubs = list(csv.DictReader(f))
    return data, sides, hubs


def passages(graph):
    """Join only forward continuations at shared forks, never two outgoing arms."""
    edges, nodes = graph.edges, graph.nodes
    turns = np.flatnonzero((edges['kind'] == 1) | (edges['kind'] == 2))
    paths = defaultdict(dict)
    for i in turns:
        edge = edges[i]
        u, v, hub = map(int, (edge['start'], edge['end'], edge['hub']))
        if nodes[u]['socket'] == 1:
            continue
        if nodes[v]['socket'] != 1:
            paths[hub][u, v] = (int(i),)
            continue
        for j in range(graph.offsets[v], graph.offsets[v+1]):
            other = edges[j]
            if other['hub'] != hub or other['kind'] not in (1, 2):
                continue
            angle = math.remainder(float(other['entry']) - float(edge['exit']), 2*math.pi)
            if abs(angle) <= math.radians(15):
                paths[hub][u, int(other['end'])] = (int(i), int(j))
    return paths


def approaches(g, sides, h):
    # Determine physical entry order from the surveyed walkways, independently
    # of the lane splines the baker used. Two parallel strips may have a shared
    # mouth. Use the two outside walks of that mouth.
    arms = []
    for k, strip in enumerate(g.meta['strips']):
        if h not in strip['ends']:
            continue
        end = strip['ends'].index(h)
        right, left = (sides[k, i][::1 - 2 * end] for i in (end, 1 - end))

        def direction(row):
            a = g.nodes['p'][row[0], :2]
            b = g.nodes['p'][row[1], :2]
            return (b-a) / np.linalg.norm(b-a)

        d = direction(right) + direction(left)
        arms.append((math.atan2(d[1], d[0]), right, left, strip['road']))
    return sorted(arms)


def points_inward(graph, side, node, edge):
    """A movement must actually depart toward the junction, not reverse back up the street."""
    i = side.index(node)
    points = graph.nodes['p']
    delta = (points[side[min(i+1, len(side)-1)]] - points[side[max(i-1, 0)]])[:2]
    angle = float(graph.edges[edge]['entry'])
    return np.dot(delta, (math.cos(angle), math.sin(angle))) < 0.


def coverage(directory):
    return inspect_movements(*row_data(directory))


def inspect_movements(g, sides, hubs):
    links = passages(g)
    report = []
    for h, row in enumerate(hubs):
        n = int(row['mouths'])
        if n < 2:
            continue
        arms = approaches(g, sides, h)
        while len(arms) > n:
            _, i = min((abs(math.remainder(q[0]-arms[k-1][0], 2*math.pi)), k) for k, q in enumerate(arms))
            a = arms.pop(i)
            b = arms.pop(i-1)
            mid = b[0]+.5*math.remainder(a[0]-b[0],2*math.pi)
            unit = np.array([-math.sin(mid), math.cos(mid)])

            def position(path):
                return np.dot(unit, g.nodes['p'][path[0], :2])

            road = a[3] if a[3] == b[3] else a[3]+'/'+b[3]
            arms.append((math.remainder(mid,2*math.pi), min(a[1],b[1],key=position),
                         max(a[2],b[2],key=position), road))
            arms.sort()
        def check(i, j, origin, dest, kind):
            start, end = arms[i][origin], arms[j][dest]
            choices = [(path, links[h][b,a]) for (a,b),path in links[h].items()
                       if a in start[:4] and b in end[:4] and (b,a) in links[h]
                       and points_inward(g, start, a, path[0]) and points_inward(g, end, b, links[h][b,a][0])]
            suffix = {1: '-R', 2: '-L'}
            result = dict(hub=h, name=g.meta['junctions'][h], mouths=n, kind=kind,
                          origin=arms[i][3]+suffix[origin], destination=arms[j][3]+suffix[dest])
            if choices:
                path, back = min(choices, key=lambda p:sum(g.edges[t]['lane'] for t in p[0]))
                arcs = g.edges[list(path+back)]
                fwd, rev = g.edges[list(path)], g.edges[list(back)]
                result.update(edges=list(path), reverse=list(back),
                              lane_cm=max(float(e['lane'].sum()) for e in (fwd,rev)),
                              length_cm=float(fwd['length'].sum()),
                              margin_cm=float(arcs['room'].min()), radius_cm=float(arcs['radius'].min()))
            report.append(result)

        for i in range(n):
            check(i,(i+1)%n,2,1,'perimeter')
        if n == 4:
            for i in range(2):
                check(i,i+2,1,2,'straight')
                check(i,i+2,2,1,'straight')
    return report


def recrossed_forks(graph):
    """A shared branch may not close a small loop after its published split."""
    def cross(dx, dy):
        return dx[..., 0]*dy[..., 1] - dx[..., 1]*dy[..., 0]

    edges = graph.edges
    for node in np.flatnonzero(graph.nodes['socket'] == 1):
        ends = [j for j in range(graph.offsets[node], graph.offsets[node+1])
                if int(edges[j]['kind']) in (1, 2)]
        for i, first in enumerate(ends):
            for second in ends[i+1:]:
                if abs(math.remainder(float(edges[first]['entry']-edges[second]['entry']), 2*math.pi)) > .3:
                    continue
                a, b = graph.line(first), graph.line(second)
                x, y = a[:-1, None], b[None, :-1]
                u, v = np.diff(a, axis=0)[:, None], np.diff(b, axis=0)[None, :]
                area = cross(u, v)
                den = np.where(np.abs(area)>1.e-7, area, np.nan)
                s, t = cross(y-x, v)/den, cross(y-x, u)/den
                mask = (s >= 0) & (s <= 1) & (t >= 0) & (t <= 1)
                p, q = (x+s[..., None]*u)[mask], (y+t[..., None]*v)[mask]
                if np.any((np.linalg.norm((p-a[0])[:, :2],axis=1)>1.) & (abs(p[:, 2]-q[:, 2])<45)):
                    yield int(edges[first]['hub']), int(node), first, second


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('map', type=Path)
    parser.add_argument('--output', type=Path, help='Save the movement list including edge IDs')
    args = parser.parse_args()
    graph, sides, hubs = row_data(args.map)
    rows = inspect_movements(graph, sides, hubs)
    missing = [r for r in rows if 'edges' not in r]
    recrossed = list(recrossed_forks(graph))
    for name, group in [('all', rows), ('four-way', [r for r in rows if r['mouths'] == 4])]:
        print(name, sum('edges' in r for r in group), '/', len(group))
    print('missing', [(r['hub'], r['origin'], r['destination']) for r in missing])
    print('recrossed forks', recrossed)
    if args.output:
        data = dict(revision=graph.meta['revision'], links=rows, recrossed_forks=recrossed)
        args.output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    if missing or recrossed:
        raise SystemExit(1)
