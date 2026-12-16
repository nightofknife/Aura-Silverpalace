import array
import bisect
import hashlib
import json
import math
import os
import sqlite3
import sys
import zlib
from functools import lru_cache
from pathlib import Path


DATABASE, OUTPUT = map(Path, sys.argv[1:])


def flatten_transform(coords, matrix):
    x, y, z = coords
    world = [a*x + b*y + c*z + d for a, b, c, d in matrix]
    return world[0] / 100, world[2] / 100, -world[1] / 100


def array_from_blob(code, content):
    result = array.array(code)
    result.frombytes(zlib.decompress(content))
    if sys.byteorder != 'little':
        result.byteswap()
    return result


def determinant(matrix):
    (a, b, c, _), (d, e, f, _), (g, h, i, _) = matrix
    return a * (e*i - f*h) + b * (f*g - d*i) + c * (d*h - e*g)


def write_little_endian(values, output):
    if sys.byteorder != 'little':
        values.byteswap()
    with output.open('wb') as stream:
        values.tofile(stream)


def append_destructibles(points, faces, parts, placements, sources, source_ids):
    root = DATABASE.parent
    build = json.loads((root / 'walk-main-build.json').read_text(encoding='utf-8'))
    expected = build['geometry'].get('destructibles')
    if not expected:
        return None
    stage = Path(os.environ.get('GRAYBOX_RECAST_STAGE', root / '.work/recast'))
    if json.loads((stage / 'geometry-info.json').read_text(encoding='utf-8')) != build['geometry']:
        raise ValueError('Destructible display stage does not match walk mesh')
    data = (root / 'destructible-obstacles.json').read_bytes()
    if hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError('Destructible source mismatch')
    model = json.loads(data)
    rows = [r for r in model['instances'] if 'first_triangle' in r]
    if len(rows) != expected['included'] or not rows:
        raise ValueError('Empty or incomplete destructible geometry')
    files = {Path(path).stem: path for path in model['sha256']}

    def source(name):
        path = files[name]
        if path not in source_ids:
            source_ids[path] = len(sources)
            sources.append(path)
        return source_ids[path]

    def read_slice(name, code, start, count):
        result = array.array(code)
        with (stage / name).open('rb') as stream:
            stream.seek(start * 3 * result.itemsize)
            result.fromfile(stream, count * 3)
        if sys.byteorder != 'little':
            result.byteswap()
        return result

    # Display real mesh geometry. The low-object raster reserve only exists
    # in the in-memory bake, and is deliberately absent in this source.
    first = rows[0]['first_triangle']
    count = rows[-1]['end_triangle'] - first
    ids = read_slice('triangle-indices.u32', 'I', first, count)
    low, high = min(ids), max(ids)
    offset = len(points) // 3 - low
    base = len(faces) // 3 - first
    points.extend(read_slice('positions.f32', 'f', low, high - low + 1))
    faces.extend(index + offset for index in ids)
    scene = source('c_doinstancesheetname')
    for row in rows:
        template = model['templates'][str(row['template'])]
        if row['id'] in placements or row['first_triangle'] != first:
            raise ValueError('Overlapping destructible geometry')
        first = row['end_triangle']
        placements.add(row['id'])
        parts.append([base + first, row['id'], scene, source(template['mesh']), template['mesh'],
                      row['id'], 'Destructible / BodySetup', ', '.join(template['primitives'])])
    return dict(placementCount=len(rows), triangles=count, state=expected['state'], sha256=expected['sha256'])


def main():
    db = sqlite3.connect(DATABASE.as_uri() + '?mode=ro', uri=True)
    with db:
        rows = db.execute('''
            SELECT p.id, p.world_transform_3x4_json, p.asset, p.component,
                   p.mesh_asset, p.instance_index, s.id, s.source_type, s.primitive,
                   s.collision_setting
            FROM placement p
            JOIN placement_shape j ON j.placement_id = p.id
            JOIN shape s ON s.id = j.shape_id
            WHERE p.asset LIKE '%/Maps/WP/SP_OW_Main/%'
            ORDER BY p.id, s.id
        ''')

        @lru_cache(maxsize=4096)
        def shape(ident):
            vertices, faces = db.execute('SELECT vertices_xyz_f64_zlib, faces_u32_zlib FROM shape WHERE id = ?', (ident,)).fetchone()
            return array_from_blob('d', vertices), array_from_blob('I', faces)

        points, faces = array.array('f'), array.array('I')
        parts, sources, source_ids = [], [], {}
        placements = set()
        skipped = 0
        bounds = [[math.inf] * 3, [-math.inf] * 3]
        for placement, transform, map_asset, name, mesh, instance, ident, kind, primitive, setting in rows:
            if kind != 'NavCollision' and primitive != 'ChaosTriangleMesh' and setting and setting.endswith('CTF_UseComplexAsSimple'):
                skipped += 1
                continue
            vertices, triangles = shape(ident)
            matrix = json.loads(transform)
            generated = [flatten_transform(vertex, matrix) for vertex in zip(*[iter(vertices)] * 3)]
            if not all(math.isfinite(value) and abs(value) <= 10_000 for vertex in generated for value in vertex):
                skipped += 1
                continue
            start = len(points) // 3
            for vertex in generated:
                points.extend(vertex)
                for axis, value in enumerate(vertex):
                    bounds[0][axis] = min(value, bounds[0][axis])
                    bounds[1][axis] = max(value, bounds[1][axis])
            end_face = (len(faces) + len(triangles)) // 3
            if determinant(matrix) < 0:
                for a, b, c in zip(*[iter(triangles)] * 3):
                    faces.extend((start + a, start + c, start + b))
            else:
                faces.extend(start + vertex for vertex in triangles)
            for source in (map_asset, mesh):
                if source not in source_ids:
                    source_ids[source] = len(sources)
                    sources.append(source)
            parts.append([end_face, placement, source_ids[map_asset], source_ids[mesh], name, instance, kind, primitive])
            placements.add(placement)
    preview_root = DATABASE.parent / 'fastgeo-preview'
    review_file = DATABASE.parent / 'generated-slab-review.json'
    review = json.loads(review_file.read_text(encoding='utf-8')) if review_file.is_file() else None
    exact_collision = bool(review and review.get('layers'))
    source_root = preview_root if not exact_collision and (preview_root / 'model.json').is_file() else DATABASE.parent / 'fastgeo-main'
    fastgeo_file = source_root / 'model.json'
    provenance = None
    if fastgeo_file.is_file():
        fastgeo = json.loads(fastgeo_file.read_text(encoding='utf-8'))
        provenance = {'trianglesShown': fastgeo['triangles'], 'sourceTriangles': fastgeo.get('originalTriangles', fastgeo['triangles']),
                      'placementCount': fastgeo['placementCount'], 'visualSimplification': fastgeo.get('visualSimplification', False),
                      'reviewRevision': fastgeo.get('reviewRevision')}
        excluded = set()
        if exact_collision:
            if review['source_triangle_count'] != fastgeo['triangles']:
                raise ValueError('Collision review and original FastGeo geometry differ')
            excluded = {row['end_triangle'] for row in review['parts']}
            provenance['reviewRevision'] = review['revision']
        extra_points = array.array('f')
        extra_faces = array.array('I')
        with (source_root / 'positions.f32').open('rb') as stream:
            extra_points.fromfile(stream, fastgeo['vertices'] * 3)
        with (source_root / 'indices.u32').open('rb') as stream:
            extra_faces.fromfile(stream, fastgeo['triangles'] * 3)
        if sys.byteorder != 'little':
            extra_points.byteswap()
            extra_faces.byteswap()
        assert max(extra_faces) < fastgeo['vertices']
        base_vertex, base_face, base_placement = len(points) // 3, len(faces) // 3, max(placements, default=0) + 1
        points.extend(extra_points)
        fastgeo_placements = set()
        first = 0
        for edge, placement, level, mesh, name, instance, kind, primitive in fastgeo['parts']:
            start, first = first, edge
            if edge in excluded:
                continue
            faces.extend(base_vertex + index for index in extra_faces[start * 3:edge * 3])
            lookup = []
            for index in (level, mesh):
                path = fastgeo['sources'][index]
                if path not in source_ids:
                    source_ids[path] = len(sources)
                    sources.append(path)
                lookup.append(source_ids[path])
            placements.add(base_placement + placement)
            fastgeo_placements.add(placement)
            identity = [base_placement + placement, *lookup, name, instance, kind, primitive]
            if parts and parts[-1][1:] == identity:
                parts[-1][0] = len(faces) // 3
            else:
                parts.append([len(faces) // 3, *identity])
        provenance.update(trianglesShown=len(faces) // 3 - base_face, placementCount=len(fastgeo_placements))
        bounds = [[min(a, b) for a, b in zip(bounds[0], fastgeo['bounds'][0])],
                  [max(a, b) for a, b in zip(bounds[1], fastgeo['bounds'][1])]]
    destructibles = append_destructibles(points, faces, parts, placements, sources, source_ids)
    assert points and faces and parts[-1][0] * 3 == len(faces)
    assert all(a < b for a, b in zip([0] + [p[0] for p in parts[:-1]], [p[0] for p in parts]))
    assert max(faces) < len(points) // 3
    assert bisect.bisect_right([p[0] for p in parts], 0) == 0
    write_little_endian(points, OUTPUT / 'collision-vertices.bin')
    write_little_endian(faces, OUTPUT / 'collision-indices.bin')
    meta = {'bounds': bounds, 'triangles': len(faces) // 3, 'vertices': len(points) // 3,
            'placementCount': len(placements), 'skippedShapes': skipped, 'parts': parts, 'sources': sources, 'fastgeo': provenance}
    if destructibles:
        meta['destructibles'] = destructibles
    (OUTPUT / 'collision.json').write_text(json.dumps(meta, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    db.close()


if __name__ == '__main__':
    main()
