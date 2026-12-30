"""Package a native street bundle into one offline inspection page. No simulation."""
from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import json
from pathlib import Path
import struct
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[2] / 'plans/silver_city/data'
sys.path.insert(0, str(HERE.parent / 'tools'))
from street_data import StreetData


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_text('utf-8-sig'))


def reachable(seeds, offsets, targets):
    """Ground-only reachability. Do not infer connectivity from overlapping XY."""
    targets = memoryview(targets.copy())
    offsets = memoryview(offsets)
    seen = bytearray(len(offsets)-1)
    todo = list(set(seeds))
    for f in todo:
        seen[f] = 1
    for f in todo:
        for dest in targets[offsets[f]:offsets[f+1]]:
            if not seen[dest]:
                seen[dest] = 1
                todo.append(dest)
    return np.frombuffer(seen, dtype=np.uint8)


def ground(world, streets, meta):
    """Read the same compact Detour V1 layout validated by src/world.cpp.

    XY and vertex height are for inspection only, rounded to centimetres.
    A face is marked connected only if it can reach the backbone and return.
    """
    require(world[:8] == b'SCNAVV01' and world[8:40].hex() == meta['revision'], 'V9 ground mismatch')
    nf, ne, nl, _, _, size, _ = struct.unpack_from('<7I', world, 72)
    faces = np.frombuffer(world, '<u4', 3*nf, 128).reshape(nf, 3)
    arcs = np.frombuffer(world, '<u4', 2*ne, 128+faces.nbytes).reshape(ne, 2)
    offset = 128+faces.nbytes+arcs.nbytes+4*(nf % 2)
    lane = np.frombuffer(world, '<f8', 6*nl, offset).reshape(-1, 6)
    lanes = np.column_stack((lane[:, :3], lane[:, :3]+lane[:, 3:]))
    require(nf == meta['polys'] and ne == meta['groundArcs'] and arcs[:, 0].max() < nf, 'World table dimensions')
    starts = np.append(faces[:, 2], np.uint32(ne))
    dest = arcs[:, 0]
    seeds = streets.nodes['face'][:meta['streets']].tolist()
    towards = reachable(seeds, starts, dest)
    back = np.cumsum(np.bincount(dest, minlength=nf), dtype='<u4')
    sources = np.repeat(np.arange(nf, dtype='<u4'), np.diff(starts))
    reverse = reachable(seeds, np.insert(back, 0, 0), sources[np.argsort(dest)])
    both = towards & reverse
    ids = np.argsort(faces[:, 0])
    refs = faces[ids, 0]
    require(np.all(refs[1:] > refs[:-1]), 'Duplicate faces')
    raw = memoryview(world)[-size:]
    require(sha(raw) == meta['detour_sha256'], 'Detour checksum')
    magic, version, nt = struct.unpack_from('<3I', raw)
    require(magic == 0x4D534554 and version == 1 and 0 < nt < 65537, 'Detour layout')
    buf = bytearray(struct.pack('<II', nt, nf))
    at = 40
    seen = 0
    bounds = [np.full(3, 2**30), np.full(3, -2**30)]
    for _ in range(nt):
        ref, length = struct.unpack_from('<II', raw, at)
        at += 8
        key, fmt, _, _, _, _, count, nv = struct.unpack_from('<8I', raw, at)
        require(key == 0x444E4156 and fmt == 7 and 0 < nv < 65536 and 0 < count <= 65536
                and length >= 100 + 12*nv + 32*count, 'Detour tile layout')
        p = np.frombuffer(raw, '<f4', 3*nv, at+100).reshape(nv, 3)
        xyz = np.rint(p[:, (0, 2, 1)] * [100, -100, 100]).astype('<i4')
        low, high = xyz.min(axis=0), xyz.max(axis=0)
        require(np.all(high-low < 65536), 'Tile span')
        bounds = [np.minimum(bounds[0], low), np.maximum(bounds[1], high)]
        record = np.frombuffer(raw, np.uint8, 32*count, at+100+12*nv).reshape(count, 32)
        n = record[:, 30]
        require(np.all((n >= 3) & (n <= 6)) and np.all(record[:, 31] < 64), 'Non-ground polygon')
        poly = record[:, 4:16].copy().view('<u2')
        poly[np.arange(6)[None, :] >= n[:, None]] = 65535
        require(np.all((poly < nv) | (poly == 65535)), 'Bad vertex')
        first = int(np.searchsorted(refs, ref))
        require(np.array_equal(refs[first:first+count], ref+np.arange(count)), 'Surface reference mismatch')
        connected = both[ids[first:first+count]]
        buf += struct.pack('<3I3i', ref, nv, count, *low)
        buf += (xyz-low).astype('<u2').tobytes()
        buf += poly.tobytes()
        buf += np.packbits(connected, bitorder='little').tobytes()
        if len(buf) % 2:
            buf += b'\0'
        seen += count
        at += length
    require(seen == nf and at == len(raw), 'Incomplete ground')
    meta.update(tiles=nt, connected=int(both.sum()), extent=[p.tolist() for p in bounds], lanes=nl)
    return buf, np.rint(lanes).astype('<i4').tobytes()


def network(g, meta):
    """Preserve directed IDs, turns, every bend and ordered road-side memberships."""
    e = g.edges
    require(len(e) == meta['arcs'] and len(g.nodes) == meta['nodes'], 'Street graph totals')
    require(np.bincount(e['kind'], minlength=6).tolist() == meta['arc_counts'], 'Street types')
    require(np.all(e['start'] < len(g.nodes)) and np.all(e['end'] < len(g.nodes))
            and np.all(e['first'].astype(np.int64)+e['count'] <= len(g.knots)), 'Broken edge references')
    sides = {}
    with (g.directory/'street-sides.csv').open(encoding='ascii') as f:
        for row in csv.DictReader(f):
            sides.setdefault((int(row['strip']), int(row['side'])), []).append(int(row['node']))
    # Several roads have two independent strips with the same road number.
    # Keep them separate: concatenation would invent an unbaked connection.
    strips = g.meta['strips']
    require(len(sides) == 2*len(strips), 'Incomplete street survey')
    meta.update(sides=[[str(strips[k]['road']), i, nodes, k] for (k, i), nodes in sides.items()],
                hubs=g.meta['junctions'])
    fields = ['start', 'end', 'first', 'count', 'kind', 'hub']
    rows = np.column_stack([e[k] for k in fields]).astype('<u4')
    stats = np.column_stack([e[k] for k in ('length', 'room', 'radius', 'lane')]).astype('<f4')
    return b''.join((np.rint(g.nodes['p']).astype('<i4').tobytes(), rows.tobytes(),
                     stats.tobytes(), np.rint(g.knots).astype('<i4').tobytes()))


def comparison(reference, graph, meta, focus):
    """Include the actual prior turn curves for selected junctions only."""
    require(len(set(focus)) == len(focus) and all(0 <= h < len(meta['hubs']) for h in focus),
            'Invalid junction selection')
    old = None
    if reference:
        before = read(reference/'bundle.json')['files']
        require(bool(focus), 'Supply --focus when comparing maps')
        for name in ('streets.json', 'streets.bin'):
            with (reference/'map'/name).open('rb') as f:
                require(hashlib.file_digest(f, 'sha256').hexdigest() == before['map/'+name]['sha256'],
                        'Invalid reference streets')
        old = StreetData(reference/'map')
        require(old.meta['revision'] == meta['revision'] and old.meta['junctions'] == meta['hubs']
                and old.meta['source_sha256'] == graph.meta['source_sha256'],
                'Reference must use the same ground, traffic data and junction order')
        meta['previous_sha'] = before['map/streets.bin']['sha256']
    result = []
    for h in focus:
        lines = []
        if old:
            e = old.edges
            for i in np.flatnonzero((e['hub'] == h) & (e['kind'] < 3) & (e['start'] < e['end'])):
                lines.append(np.rint(old.line(i)[:, :2]).astype(int).tolist())
        result.append(dict(hub=h, prior=lines))
    return result


def assets(bundle, building, atlas, *, focus=(), reference=None, edition='R3'):
    directory = bundle/'map'
    files = read(bundle/'bundle.json')['files']
    for f in ('map/world.bin', 'map/graph.bin', 'map/streets.bin', 'map/inputs.json', 'map/streets.json',
              'map/street-summary.json', 'map/street-sides.csv', 'map/street-junctions.csv'):
        with (bundle/f).open('rb') as source:
            require(hashlib.file_digest(source, 'sha256').hexdigest() == files[f]['sha256'], 'Wrong file '+f)
    summary = read(directory/'street-summary.json')
    inputs = read(directory/'inputs.json')
    graph = StreetData(directory)
    with (directory/'street-junctions.csv').open(encoding='ascii') as f:
        junctions = [[int(r['index']), *[float(r[a]) for a in ('x', 'y', 'z')]] for r in csv.DictReader(f)]
    require(inputs['revision'] == summary['revision'] == graph.meta['revision'], 'Mixed map revisions')
    require(inputs['road_sha256'] == graph.meta['source_sha256'], 'Mixed lane data')
    meta = dict(summary, build=graph.meta['source_build'], polys=inputs['polys'], groundArcs=inputs['arcs'],
                detour_sha256=inputs['detour_sha256'], street_sha=files['map/streets.bin']['sha256'],
                junctions=junctions, zones={}, pins=[], buildings=None)
    if atlas and atlas.is_file():
        labels = read(atlas)
        meta['zones'] = labels['zoneXY']
        meta['pins'] = [[str(p['id']), p['zone'], p['district'], *p['xyz_cm']] for p in labels['points']
                        if p['source'] == '传送点' and p['world_id'] == 100]
    picture = b''
    if building:
        overlay = read(building.with_suffix('.json'))
        picture = building.read_bytes()
        require(overlay['revision'] == summary['revision'] and overlay['sha256'] == sha(picture),
                'Building reference mismatch')
        meta['buildings'] = overlay
    mesh, lanes = ground((directory/'world.bin').read_bytes(), graph, meta)
    streets = network(graph, meta)
    meta['edition'] = edition
    meta['review'] = comparison(reference, graph, meta, focus)
    print('faces', meta['polys'], 'linked both ways', meta['connected'], 'edges', meta['arcs'],
          'road sides', len(meta['sides']), 'pins', len(meta['pins']), flush=True)
    return dict(meta=meta, ground=gzip.compress(mesh, compresslevel=5, mtime=0),
                roads=gzip.compress(streets+lanes, compresslevel=5, mtime=0), relief=picture)


def attach_blocks(payload, path):
    """Only attach trial geometry proven against this exact static graph."""
    trial, meta = read(path), payload['meta']
    require(trial['street_sha'] == meta['street_sha'] and trial['revision'] == meta['revision'],
            'Trial built against a different street bundle')
    require(len(trial['sites'])==3 and len(trial['levels'])==3, 'Incomplete density study')
    for site in trial['sites']:
        require(len(site['levels'])==4 and len(site['gaps'])==4, 'Missing coverage measurement')
        for rec in site['paths']:
            require(1<=rec['level']<=3 and len(rec['turns'])==(4 if rec['through'] else 2),
                    'Missing turn or density')
            for part in [rec['stem'],*rec['turns']]:
                require(len(part['faces'])==2 and all(part.pop('faces')), 'Missing proof')
                part['line'] = np.round(part['line'],1).tolist()
    meta['blocks'] = trial
    meta['block_sha'] = sha(path.read_bytes())


def attach_city(payload, path):
    """Embed only a matched, audited full-city layer. Leave evidence on disk."""
    layer = read(path)
    meta = payload['meta']
    require(layer['schema']=='silver-secondary/1' and layer['revision']==meta['revision']
            and layer['street_sha']==meta['street_sha'], 'Mismatched city layer')
    links = read(path.with_name('connections.json'))
    require(all(links[k]==layer[k] for k in ('schema','revision','street_sha','totals')),
            'Mismatched contact index')
    proof = {s['id']:s for s in links['regions']}
    require(len(proof)==len(layer['sites']), 'Missing street contacts')
    for s in layer['sites']:
        require(s['grade'] in (2,3) and s['curves']*2==proof[s['id']]['checked']
                and s['cells']==proof[s['id']]['cells'], 'Wrong verification report')
        for r in s['paths']:
            require(r['level']<=s['grade'] and len(r['turns'])==(4 if r['through'] else 2),
                    'Missing connection')
            for p in [r['stem'],*r['turns']]:
                require(len(p['faces'])==2 and all(p.pop('faces')), 'Missing proof')
                pts = np.rint(p['line']).astype(np.int32)
                p['line'] = np.concatenate((pts[:1],np.diff(pts,axis=0))).reshape(-1).tolist()
                for key in ('length','clearance','radius'):
                    p[key]=round(p[key],2)
    meta['city']=sha(path.read_bytes())
    payload['city']=gzip.compress(json.dumps(layer,separators=(',',':')).encode(),compresslevel=5,mtime=0)


def build(output, payload):
    """Embed local assets. No server, network, dependency installer or credentials."""
    template = (HERE/'index.html').read_text('utf-8')
    def code(name, extra):
        script = (HERE/name).read_text('utf-8')
        if 'blocks' in payload['meta']:
            script += '\n' + (HERE/extra).read_text('utf-8')
        if 'city' in payload:
            if name.endswith('.css'):
                script+='\n'+(HERE/'blocks.css').read_text('utf-8')
            script+='\n'+(HERE/extra.replace('blocks.', 'city.')).read_text('utf-8')
        return script
    for name, value in [('css', code('style.css','blocks.css')),
                        ('app', code('app.js','blocks.js')),
                        ('meta', json.dumps(payload['meta'], ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')),
                        *((k, base64.b64encode(payload.get(k,b'')).decode('ascii')) for k in ('roads', 'ground', 'relief','city'))]:
        token = '@@'+name+'@@'
        require(template.count(token) == 1, 'Bad template token '+token)
        template = template.replace(token, value)
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_text(template, 'utf-8')
    print('Wrote', output, output.stat().st_size, 'bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--buildings', type=Path)
    parser.add_argument('--focus', type=int, nargs='+', default=[], help='Junction indices for quick inspection')
    parser.add_argument('--reference', type=Path, help='Older bundle to overlay at the selected junctions')
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--blocks', type=Path, help='Audited pilot block networks and coverage')
    group.add_argument('--city', type=Path, help='Audited citywide secondary layer')
    parser.add_argument('--edition', default='R3', help='Display label for this street bake')
    parser.add_argument('--atlas', type=Path, default=DATA/'collection-atlas/coordinates.json')
    args = parser.parse_args()
    payload = assets(args.bundle, args.buildings, args.atlas, focus=args.focus,
                     reference=args.reference, edition=args.edition)
    if args.blocks:
        attach_blocks(payload, args.blocks)
    if args.city:
        attach_city(payload, args.city)
    build(args.output, payload)
