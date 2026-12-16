import collections
import hashlib
import json
import os
import sqlite3
import zlib
from array import array
from functools import lru_cache
from pathlib import Path


import numpy as np

import destructible_collision
from export_movement import OUT


STAGE = Path(os.environ['GRAYBOX_RECAST_STAGE']).resolve()
SOLIDS = {'ConvexElems', 'BoxElems', 'SphylElems', 'SphereElems'}


def blocking_faces(points, triangles):
    """Rasterize the entire volume without treating its upper cap as ground."""
    a, b, c = points[triangles].transpose(1, 0, 2)
    upward = np.cross(b - a, c - a)[:, 1] > 0
    result = triangles.copy()
    result[upward] = result[upward][:, [0, 2, 1]]
    return result


def trunk_shape(profile, name, primitive):
    # The round end of a trunk collision capsule is not a floor. Leave
    # flowerbed rims and modeled surfaces available for separate review.
    return (primitive in ('SphylElems', 'SphereElems')
            and (profile == 'LevelTree' or '_foliage_tree_' in name.casefold()))


def source_geometry():
    destructibles = destructible_collision.load_layer()
    conn = sqlite3.connect(OUT / 'collision-and-walk.sqlite3')

    @lru_cache(maxsize=5000)
    def geometry(shape_id):
        points, triangles = conn.execute('SELECT vertices_xyz_f64_zlib, faces_u32_zlib FROM shape WHERE id=?', (shape_id,)).fetchone()
        return np.frombuffer(zlib.decompress(points), dtype='<f8').reshape(-1, 3), np.frombuffer(zlib.decompress(triangles), dtype='<u4').reshape(-1, 3)

    data = conn.execute('''
        SELECT p.id, p.world_transform_3x4_json, s.id, s.source_type, s.collision_setting, s.primitive, p.profile, p.mesh_asset
        FROM placement p JOIN placement_shape j ON j.placement_id=p.id JOIN shape s ON s.id=j.shape_id
        WHERE p.asset LIKE '%/Maps/WP/SP_OW_Main/%'
        ORDER BY p.id
    ''')
    n_vertices = 0
    n_faces = 0
    ordinary_walls = []
    count = collections.Counter()
    mins = np.array([np.inf, np.inf, np.inf]); maxs = -mins
    solid_ranges = array('I')
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE/'positions.f32').open('wb') as xyz, (STAGE/'triangle-indices.u32').open('wb') as idx:
        for p, tr, ident, kind, setting, primitive, profile, name in data:
            if profile == 'BlockVehicle':
                count['skipped_vehicle_shapes'] += 1
                continue
            if kind != 'NavCollision' and primitive != 'ChaosTriangleMesh' and setting and setting.endswith('CTF_UseComplexAsSimple'):
                count['skipped_simple_for_complex_only'] += 1
                continue
            m = np.array(json.loads(tr))
            points, triangles = geometry(ident)
            points = points @ m[:,:3].T + m[:,3]
            world = points[:, [0, 2, 1]] * np.array([0.01, 0.01, -0.01])
            if not np.isfinite(world).all() or np.abs(world).max() > 10_000:
                count['outside_sanity_limit'] += 1
                continue
            if np.linalg.det(m[:, :3]) < 0:
                triangles = triangles[:, [0, 2, 1]]
            if profile == 'AirWall':
                triangles = blocking_faces(world, triangles)
                ordinary_walls.append(dict(first_triangle=n_faces, end_triangle=n_faces + len(triangles),
                                           placement=p, bounds_m=[world.min(axis=0).tolist(), world.max(axis=0).tolist()]))
            elif trunk_shape(profile, name, primitive):
                triangles = blocking_faces(world, triangles)
                count['trunk_shapes_without_floor'] += 1
            if primitive in SOLIDS:
                solid_ranges.extend((n_faces, n_faces + len(triangles)))
            mins = np.minimum(mins, world.min(axis=0))
            maxs = np.maximum(maxs, world.max(axis=0))
            xyz.write(world.astype('<f4').tobytes())
            idx.write((triangles+n_vertices).astype('<u4').tobytes())
            n_faces += len(triangles)
            n_vertices += len(world)
            count[kind] += 1
        # Keep a contiguous range before FastGeo so the vault scanner can
        # distinguish each spawned prop from an unnamed ordinary body.
        if destructibles:
            for points, triangles in destructible_collision.shapes(destructibles, n_faces):
                world = points[:, [0, 2, 1]] * np.array([0.01, 0.01, -0.01])
                triangles = blocking_faces(world, triangles)
                solid_ranges.extend((n_faces, n_faces + len(triangles)))
                mins = np.minimum(mins, world.min(axis=0))
                maxs = np.maximum(maxs, world.max(axis=0))
                xyz.write(world.astype('<f4').tobytes())
                idx.write((triangles + n_vertices).astype('<u4').tobytes())
                n_faces += len(triangles)
                n_vertices += len(world)
                count['destructible_shapes'] += 1
        supplement_root = OUT / 'fastgeo-main'
        supplement = supplement_root / 'model.json'
        recovered = json.loads(supplement.read_text(encoding='utf-8')) if supplement.is_file() else None
        review_path = OUT / 'generated-slab-review.json'
        review = json.loads(review_path.read_text(encoding='utf-8')) if review_path.is_file() else None
        if recovered:
            if not review and {'AirWall', 'BlockVehicle'}.intersection(recovered['profiles']):
                raise ValueError('Classify FastGeo air walls and vehicle blockers before baking')
            added_indices = np.memmap(supplement_root/'indices.u32', dtype='<u4', mode='r', shape=(recovered['triangles'],3))
            added_points = np.memmap(supplement_root/'positions.f32', dtype='<f4', mode='r', shape=(recovered['vertices'],3))
            trunks = []
            first = 0
            for row in recovered['parts']:
                if trunk_shape(recovered['profiles'][row[1]], row[4], row[-1]):
                    trunks.append((first, row[0]))
                first = row[0]
            if trunks:
                added_indices = np.array(added_indices)
                for start, end in trunks:
                    added_indices[start:end] = blocking_faces(added_points, added_indices[start:end])
                count['trunk_shapes_without_floor'] += len(trunks)
            if review:
                assert review['source_triangle_count'] == recovered['triangles']
                keep = np.ones(len(added_indices), dtype=bool)
                air_walls = []
                for row in review['parts']:
                    start, end = row['first_triangle'], row['end_triangle']
                    if row.get('category') == 'air_wall':
                        air_walls.append((start, end))
                    else:
                        keep[start:end] = False
                if air_walls:
                    if not added_indices.flags.writeable:
                        added_indices = np.array(added_indices)
                    for start, end in air_walls:
                        added_indices[start:end] = blocking_faces(added_points, added_indices[start:end])
                added_indices = added_indices[keep]
                include = np.zeros(len(added_points),dtype=bool)
                include[added_indices] = True
                remap = np.cumsum(include,dtype=np.uint32)-1
                added_points = added_points[include]
                added_indices = remap[added_indices]
            # Keep the exact per-primitive boundaries after removing review
            # ranges. Never fill across different convex parts of one mesh.
            previous = 0
            cursor = n_faces
            for row in recovered['parts']:
                end = row[0]
                if not review or keep[previous]:
                    if row[-1] in SOLIDS:
                        solid_ranges.extend((cursor, cursor + end - previous))
                    cursor += end - previous
                previous = end
            if cursor != n_faces + len(added_indices):
                raise ValueError('Collision review split a primitive')
            assert added_indices.max() < len(added_points)
            added_points.astype('<f4',copy=False).tofile(xyz)
            (added_indices + n_vertices).astype('<u4').tofile(idx)
            n_vertices += len(added_points)
            n_faces += len(added_indices)
            mins = np.minimum(mins, added_points.min(axis=0))
            maxs = np.maximum(maxs, added_points.max(axis=0))
            count['recovered_fastgeo_placements'] = recovered['placementCount']
    conn.close()
    walls = json.dumps(ordinary_walls, separators=(',', ':'), allow_nan=False).encode('utf-8')
    (STAGE / 'ordinary-air-walls.json').write_bytes(walls)
    solids = np.asarray(solid_ranges, dtype='<u4').tobytes()
    (STAGE / 'solid-ranges.u32').write_bytes(solids)
    report = dict(vertices=n_vertices, triangles=n_faces, bounds=[mins.tolist(),maxs.tolist()], shape_counts=dict(count),
                  convex_parts=len(solid_ranges) // 2, solid_ranges_hash=hashlib.sha256(solids).hexdigest(),
                  ordinary_air_walls=len({row['placement'] for row in ordinary_walls}),
                  ordinary_air_wall_hash=hashlib.sha256(walls).hexdigest())
    if destructibles:
        model, _ = destructibles
        data = json.dumps(model, separators=(',', ':'), allow_nan=False).encode('utf-8')
        (OUT / 'destructible-obstacles.json').write_bytes(data)
        report['destructibles'] = dict(model['summary'], sha256=hashlib.sha256(data).hexdigest())
    if recovered:
        report['fastgeo'] = {key: recovered[key] for key in ('triangles','placementCount','decodedComponents','scannedContainers')}
        if review:
            slabs = [row for row in review['parts'] if row.get('category', 'slab') == 'slab']
            report['fastgeo'].update(review_revision=review['revision'], excluded_slabs=len(slabs),
                                    excluded_slab_triangles=sum(row['end_triangle']-row['first_triangle'] for row in slabs))
            if review.get('layers'):
                report['fastgeo'].update(reviewed_collision_volumes={key: value['count'] for key, value in review['layers'].items()},
                                        excluded_vehicle_triangles=review['excluded_triangles']-report['fastgeo']['excluded_slab_triangles'],
                                        air_wall_triangles=sum(end-start for start, end in air_walls))
    (STAGE/'geometry-info.json').write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
    print(report)


if __name__ == '__main__':
    source_geometry()
