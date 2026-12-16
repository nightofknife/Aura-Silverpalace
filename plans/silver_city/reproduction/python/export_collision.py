import collections
import csv
import functools
import itertools
import json
import math
import mmap
import os
import sqlite3
import struct
import zlib
from pathlib import Path, PurePosixPath


import numpy as np
from scipy.spatial import ConvexHull, QhullError

import read_tagged_properties as tags
import scan_navigation_objects as zen
from export_movement import IDENTITY, OUT, field, substruct, transform
from mesh_mounts import asset_package


ROOT = zen.ROOT
QUERY_MODES = {'QueryAndPhysics', 'QueryOnly', 'QueryAndProbe'}
NULL = (1 << 64) - 1
DB_PATH = OUT / 'collision-and-walk.sqlite3'
STAGE_DB = OUT / 'collision-and-walk.build.sqlite3'
TABLES = '''
CREATE TABLE shape (id INTEGER PRIMARY KEY, asset TEXT, object_name TEXT, export_index INTEGER,
    source_type TEXT, collision_setting TEXT, primitive TEXT, vertex_count INTEGER,
    face_count INTEGER, vertices_xyz_f64_zlib BLOB, faces_u32_zlib BLOB);
CREATE TABLE cooked_collision (id INTEGER PRIMARY KEY, asset TEXT, export_index INTEGER,
    object_name TEXT, source_type TEXT, source_offset INTEGER, source_bytes INTEGER, native_zlib BLOB);
CREATE TABLE placement (id INTEGER PRIMARY KEY, asset TEXT, component TEXT, instance_index INTEGER,
    mesh_asset TEXT, profile TEXT, world_transform_3x4_json TEXT);
CREATE TABLE placement_shape (placement_id INTEGER, shape_id INTEGER, role TEXT,
    PRIMARY KEY (placement_id, shape_id));
CREATE TABLE walk_surface (id INTEGER PRIMARY KEY, placement_id INTEGER, shape_id INTEGER,
    face_count INTEGER, surface_kind TEXT, triangles_xyz_f32_zlib BLOB);
CREATE VIRTUAL TABLE walk_bounds USING rtree(id, min_x, max_x, min_y, max_y, min_z, max_z);
CREATE TABLE world_partition (asset TEXT PRIMARY KEY, grid TEXT, min_x REAL, max_x REAL,
    min_y REAL, max_y REAL, min_z REAL, max_z REAL);
CREATE TABLE source_asset (asset TEXT PRIMARY KEY, archive TEXT, chunk TEXT, bytes INTEGER);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
'''


def encode(array, dtype):
    return zlib.compress(np.asarray(array, dtype=dtype).tobytes(), 3)


def matrix(tr):
    (x, y, z, w), translation, scale = tr
    value = np.eye(4)
    value[:3, :3] = np.array([
        [1 - 2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
        [2*(x*y+w*z), 1 - 2*(x*x+z*z), 2*(y*z-w*x)],
        [2*(x*z-w*y), 2*(y*z+w*x), 1 - 2*(x*x+y*y)]]) * np.asarray(scale)
    value[:3, 3] = translation
    return value


def unreal_rotator(angles):
    pitch, yaw, roll = (math.radians(d) * 0.5 for d in angles)
    sp, sy, sr = math.sin(pitch), math.sin(yaw), math.sin(roll)
    cp, cy, cr = math.cos(pitch), math.cos(yaw), math.cos(roll)
    return (cr*sp*sy - sr*cp*cy, -cr*sp*cy - sr*cp*sy, cr*cp*sy - sr*sp*cy, cr*cp*cy + sr*sp*sy)


def orient_convex(points, faces):
    tri = points[faces]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    reverse = np.einsum('ij,ij->i', normal, tri.mean(axis=1) - points.mean(axis=0)) < 0
    faces[reverse] = faces[reverse][:, [0, 2, 1]]
    return faces


def hull(points, faces=None):
    if len(points) < 4:
        return None
    try:
        triangles = ConvexHull(points).simplices if faces is None else faces
        return points, orient_convex(points, np.asarray(triangles, dtype=np.int64).copy())
    except QhullError:
        return None


def read_item_array(prop, byte_width, integer=False):
    size, = struct.unpack_from('<I', prop.data)
    item_size = byte_width if integer else byte_width * 3
    if len(prop.data) != 4 + size * item_size:
        raise ValueError(f'wrong bulk array size for {prop.name}')
    dtype = '<u4' if integer else '<f8' if byte_width == 8 else '<f4'
    return np.frombuffer(prop.data, dtype=dtype, offset=4).reshape(-1, 1 if integer else 3)


def body_shapes(props, names):
    if 'AggGeom' not in props:
        return
    aggregate = substruct(props['AggGeom'], names)
    for kind in ('ConvexElems', 'BoxElems', 'SphereElems', 'SphylElems'):
        if kind not in aggregate:
            continue
        for elem in tags.struct_array(aggregate[kind], names):
            enabled = enum(elem.get('CollisionEnabled'), names)
            if enabled and enabled.rsplit('::', 1)[-1] not in QUERY_MODES:
                continue
            if kind == 'ConvexElems':
                if 'VertexData' not in elem:
                    continue
                n, = struct.unpack_from('<I', elem['VertexData'].data)
                width = 8 if len(elem['VertexData'].data) == 4 + 24*n else 4
                points = read_item_array(elem['VertexData'], width)
                if not np.isfinite(points).all():
                    continue
                placement = matrix(transform(elem.get('Transform'), names))
                points = points @ placement[:3, :3].T + placement[:3, 3]
                indices = read_item_array(elem['IndexData'], 4, True).ravel() if 'IndexData' in elem else []
                faces = indices.reshape(-1, 3) if len(indices) and len(indices)%3 == 0 and indices.max() < len(points) else None
            elif kind == 'BoxElems':
                size = [field(elem, d, names, 0.0) for d in ('X', 'Y', 'Z')]
                if min(size) <= 0:
                    continue
                points = np.array(list(itertools.product((-0.5, 0.5), repeat=3))) * size
                placement = matrix((unreal_rotator(field(elem, 'Rotation', names, (0,0,0))),
                                    field(elem, 'Center', names, (0,0,0)), (1,1,1)))
                points = points @ placement[:3, :3].T + placement[:3, 3]
                faces = None
            else:
                radius = field(elem, 'Radius', names, 0.0)
                half = field(elem, 'Length', names, 0.0) / 2 if kind == 'SphylElems' else 0
                if radius <= 0:
                    continue
                candidates = []
                for sign in (-1, 1):
                    for elevation in (0, math.pi / 4, math.pi / 2):
                        for i in range(12):
                            a = i * math.tau / 12
                            candidates.append((radius * math.cos(elevation) * math.cos(a),
                                               radius * math.cos(elevation) * math.sin(a),
                                               sign * (half + radius * math.sin(elevation))))
                points = np.unique(np.round(candidates, 8), axis=0)
                placement = matrix((unreal_rotator(field(elem, 'Rotation', names, (0,0,0))),
                                    field(elem, 'Center', names, (0,0,0)), (1,1,1)))
                points = points @ placement[:3, :3].T + placement[:3, 3]
                faces = None
            result = hull(points, faces)
            if result is not None and len(result[1]):
                yield kind, result


def enum(prop, names):
    return tags.fname(prop.data, 0, names) if prop and len(prop.data) == 8 else None


def pawn_exclusion(body, names, profile, *, require_enabled=False):
    """Return the reason to omit a shape from character collision, if explicit.

    Map components may inherit their body settings. FastGeo records contain a
    complete tagged body. A query by itself can report overlaps and ignores.
    """
    enabled = enum(body.get('CollisionEnabled'), names)
    if (require_enabled and not enabled) or (enabled and enabled.rsplit('::', 1)[-1] not in QUERY_MODES):
        return 'no_query'
    if profile and any(x in profile.casefold() for x in ('nocollision', 'overlap', 'trigger')):
        return 'nonblocking_profile'
    if 'CollisionResponses' in body:
        responses = substruct(body['CollisionResponses'], names)
        if 'ResponseArray' in responses:
            for row in tags.struct_array(responses['ResponseArray'], names):
                if field(row, 'Channel', names) != 'Pawn':
                    continue
                response = enum(row.get('Response'), names)
                if response and response.rsplit('::', 1)[-1] in ('ECR_Ignore', 'ECR_Overlap'):
                    return 'pawn_nonblocking'
    return None


def chaos_triangle_mesh(tail, names):
    if len(tail) < 110 or tail[:4] != bytes(4) or struct.unpack_from('<III', tail, 20) != (1, 1, 1):
        return None
    if 'Chaos' not in tags.fname(tail, 32, names):
        return None
    data = memoryview(tail)[44:]
    if data[:20] != struct.pack('<5I', 4, 0, 1, 1, 0) or data[20:34] != b'\x0b\x00\x00\x00\x00\x00\x00\x00\x00\x0b\x01\x00\x00\x00':
        return None
    count, = struct.unpack_from('<I', data, 34)
    offset = 38 + 12*count
    if not 3 <= count <= 4_000_000 or offset + 32 > len(data):
        return None
    width, face_count = struct.unpack_from('<II', data, offset)
    if width not in (0, 1) or not 1 <= face_count <= 8_000_000:
        return None
    limit = offset + 8 + (12 if width else 6)*face_count
    if limit + 24 > len(data):
        return None
    vertices = np.frombuffer(data, dtype='<f4', count=count*3, offset=38).reshape(-1, 3)
    faces = np.frombuffer(data, dtype='<u4' if width else '<u2', count=face_count*3, offset=offset+8).reshape(-1, 3)
    if not np.isfinite(vertices).all() or np.abs(vertices).max() > 1e8 or faces.max() >= count:
        return None
    bounds = np.array(struct.unpack_from('<6f', data, limit)).reshape(2, 3)
    if not np.allclose(bounds, (vertices.min(axis=0), vertices.max(axis=0)), atol=.02, rtol=0):
        return None
    return vertices.copy(), faces.copy()


def nav_collision(tail, names):
    if len(tail) < 60 or struct.unpack_from('<3I', tail) != (0, 0xa237f237, 4):
        return None
    cooked, nformat = struct.unpack_from('<II', tail, 28)
    if (cooked, nformat) != (1, 1) or tags.fname(tail, 36, names) != 'NavCollision_Chaos' or tail[48] != 1:
        return None
    count, = struct.unpack_from('<I', tail, 49)
    pos = 53 + 24*count
    if not 3 <= count < 1_000_000 or pos + 4 > len(tail):
        return None
    count_indices, = struct.unpack_from('<I', tail, pos)
    if not count_indices or count_indices % 3 or pos + 4 + 4*count_indices > len(tail):
        return None
    points = np.frombuffer(tail, dtype='<f8', count=count*3, offset=53).reshape(-1, 3)
    faces = np.frombuffer(tail, dtype='<u4', count=count_indices, offset=pos+4).reshape(-1, 3)
    if not np.isfinite(points).all() or np.abs(points).max() > 1e8 or faces.max() >= count:
        return None
    return points, faces[:, [0, 2, 1]].copy()


def instance_matrices(tail):
    for pos in range(12, min(96, len(tail) - 7), 4):
        width, count = struct.unpack_from('<II', tail, pos)
        if width not in (128, 64) or not 1 <= count <= 50_000 or pos + 8 + width*count > len(tail):
            continue
        array = np.frombuffer(tail, dtype='<f8' if width == 128 else '<f4', count=16*count, offset=pos+8).reshape(-1, 4, 4)
        if (np.isfinite(array).all() and np.abs(array).max() <= 1e9
                and np.allclose(array[:, :, 3], np.array([0, 0, 0, 1]), atol=1e-5, rtol=0)):
            return np.transpose(array, (0, 2, 1)).tolist()
    return []


def import_names(archive):
    header, = struct.unpack_from('<I', archive, 4)
    imports, = struct.unpack_from('<I', archive, 48)
    if header - imports < 16:
        return []
    names, end = zen.name_batch(archive, imports, header)
    if end + 4 * len(names) != header:
        raise ValueError('inconsistent imported package name numbers')
    return [name if not index else f'{name}_{index - 1}' for name, index in zip(names, struct.unpack_from(f'<{len(names)}I', archive, end))]


def resolve_object(index, archive, imports, package, objects):
    if index > 0 and index <= len(objects):
        return package, objects[index - 1]['public'], index - 1
    if index >= 0:
        return None
    hash_start, start, end = struct.unpack_from('<III', archive, 24)
    pos = start + 8 * (-index-1)
    if pos + 8 > end:
        return None
    ref, = struct.unpack_from('<Q', archive, pos)
    if ref >> 62 != 2:
        return None
    package_index = (ref & ((1<<62)-1)) >> 32
    hash_position = hash_start + (ref & 0xffffffff) * 8
    if package_index >= len(imports) or hash_position + 8 > start:
        return None
    value, = struct.unpack_from('<Q', archive, hash_position)
    return imports[package_index].casefold(), value, None


def scan(db):
    script = zen.script_classes()
    templates = {}
    assets = collections.defaultdict(list)
    placements = []
    errors = collections.Counter()
    counts = collections.Counter()
    manifest = ROOT / 'asset-index.csv'
    mesh_index = Path(os.environ['GRAYBOX_WORK']) / 'regular-mesh-packages.json'
    referenced_meshes = set(json.loads(mesh_index.read_text(encoding='utf-8'))) if mesh_index.exists() else set()
    with manifest.open(encoding='utf-8-sig', newline='') as stream:
        rows = [row for row in csv.DictReader(stream) if row.get('state', 'verified') == 'verified'
                and (row.get('role', 'map') in ('map', 'static_mesh') or asset_package(row['asset']) in referenced_meshes)]
    for row in rows:
        path = PurePosixPath(row['asset'])
        if path.suffix not in ('.umap', '.uasset'):
            continue
        try:
            with open(zen.win_path(ROOT / path), 'rb') as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as archive:
                names, objects = zen.load_exports(archive)
                package = tags.fname(archive, 8, names).casefold()
                imports = import_names(archive)
                db.execute('INSERT OR REPLACE INTO source_asset VALUES (?,?,?,?)', (row['asset'], row['archive'], row.get('chunk', ''), int(row['bytes'])))
                local_meshes = {}
                referenced = []
                parents = {}
                cells = {}
                cell_packages = []
                for i, item in enumerate(objects):
                    if not item['size']:
                        continue
                    kind = zen.class_path(item['class_index'], objects, script).rsplit('.', 1)[-1]
                    collision = kind in ('BodySetup', 'SkeletalBodySetup', 'NavCollision')
                    component = path.suffix == '.umap' and kind.endswith('Component')
                    map_cell = path.name == 'SP_OW_Main.umap' and kind in ('WorldPartitionRuntimeCellDataSpatialHash', 'WorldPartitionLevelStreamingDynamic', 'WorldPartitionRuntimeLevelStreamingCell')
                    if kind not in ('StaticMesh',) and not collision and not component and not map_cell:
                        continue
                    offset = item['offset']; payload = archive[offset:offset+item['size']]
                    try:
                        props, prop_end = tags.from_object(payload, names)
                        tail = payload[prop_end:]
                        if kind == 'StaticMesh':
                            local_meshes[i] = field(props, 'bIsHLOD', names, False)
                            continue
                        if collision:
                            counts[kind] += 1
                            setting = enum(props.get('CollisionTraceFlag'), names)
                            if kind == 'NavCollision':
                                native = nav_collision(tail, names)
                                shape_data = [('navigation_triangles', native)] if native is not None else []
                            elif setting and setting.endswith('CTF_UseComplexAsSimple'):
                                native = chaos_triangle_mesh(tail, names)
                                shape_data = [('ChaosTriangleMesh', native)] if native is not None else []
                            else:
                                shape_data = list(body_shapes(props, names))
                            if len(tail) > 36:
                                db.execute('INSERT INTO cooked_collision VALUES (NULL,?,?,?,?,?,?,?)',
                                           (row['asset'], i, item['name'],kind,offset+prop_end,len(tail),zlib.compress(tail,3)))
                            for primitive, (pts, faces) in shape_data:
                                shape_id = db.execute('INSERT INTO shape VALUES (NULL,?,?,?,?,?,?,?,?,?,?)',
                                                      (row['asset'], item['name'], i, kind, setting, primitive, len(pts), len(faces), encode(pts,'<f8'), encode(faces,'<u4'))).lastrowid
                                assets[package, item['outer']].append((shape_id, kind, setting, primitive))
                            continue
                        if map_cell:
                            if kind == 'WorldPartitionRuntimeCellDataSpatialHash' and 'ContentBounds' in props:
                                bound = props['ContentBounds'].data
                                if len(bound) == 49 and bound[-1] == 1:
                                    cells[i] = (field(props,'GridName',names), struct.unpack_from('<6d',bound))
                            elif kind == 'WorldPartitionRuntimeLevelStreamingCell':
                                cells[i] = field(props,'RuntimeCellData',names,0)-1
                            elif kind == 'WorldPartitionLevelStreamingDynamic':
                                game_path = field(props,'PackageNameToLoad',names)
                                if game_path:
                                    cell_packages.append((game_path, field(props,'StreamingCell',names,0)-1))
                            continue
                        parent = field(props, 'AttachParent', names, 0)
                        tr = (unreal_rotator(field(props,'RelativeRotation',names,(0,0,0))),
                              field(props,'RelativeLocation',names,IDENTITY[1]), field(props,'RelativeScale3D',names,IDENTITY[2]))
                        parents[i] = (tr, parent, any(field(props, key, names, False) for key in ('bAbsoluteLocation','bAbsoluteRotation','bAbsoluteScale')))
                        if 'StaticMesh' in props:
                            mesh = field(props, 'StaticMesh', names, 0)
                            ref = resolve_object(mesh, archive, imports, package, objects) if mesh else None
                            instance_data = instance_matrices(tail) if 'InstancedStaticMeshComponent' in kind else None
                            if ref is None or instance_data == []:
                                counts['unresolved_mesh_or_instance_data'] += 1
                                continue
                            body = substruct(props['BodyInstance'], names) if 'BodyInstance' in props else {}
                            profile = field(body, 'CollisionProfileName', names)
                            excluded = pawn_exclusion(body, names, profile)
                            if excluded:
                                counts['excluded_nonblocking_profiles'] += 1
                                counts['excluded_' + excluded] += 1
                                continue
                            if instance_data is not None:
                                counts['instanced_components'] += 1
                                counts['instance_transforms'] += len(instance_data)
                            referenced.append((i, item['name'], ref, profile, instance_data))
                    except (ValueError, struct.error, OverflowError, IndexError) as error:
                        errors[kind, str(error)] += 1
                for i, hlod in local_meshes.items():
                    templates[package, objects[i]['public'], i] = (package, i, hlod, row['asset'])
                    if objects[i]['public']:
                        templates[package, objects[i]['public'], None] = (package, i, hlod, row['asset'])

                @functools.lru_cache(None)
                def world(index, depth=0):
                    if depth > 24 or index not in parents:
                        return None
                    tr, up, absolute = parents[index]
                    local = matrix(tr)
                    if not up:
                        return local
                    inherited = world(up-1, depth+1) if up > 0 and not absolute else None
                    return inherited @ local if inherited is not None else None

                for index, name, ref, profile, instance_data in referenced:
                    world_matrix = world(index)
                    if world_matrix is None or not np.isfinite(world_matrix).all():
                        counts['unresolved_attachment_transform'] += 1
                        continue
                    placements.append((row['asset'], name, ref, profile, world_matrix, instance_data))
                for game_path, index in cell_packages:
                    meta = cells.get(cells.get(index, -1)) if isinstance(cells.get(index), int) else None
                    if meta:
                        grid, (x0,y0,z0,x1,y1,z1) = meta
                        db.execute('INSERT OR REPLACE INTO world_partition VALUES (?,?,?,?,?,?,?,?)', (game_path,grid,x0,x1,y0,y1,z0,z1))
        except (OSError, ValueError, struct.error, UnicodeError) as error:
            errors['package', str(error)] += 1
    return templates, assets, placements, counts, errors


def build_surfaces(db, templates, assets, placements, counts):
    @functools.lru_cache(maxsize=4096)
    def shape(ident):
        pts, faces = db.execute('SELECT vertices_xyz_f64_zlib, faces_u32_zlib FROM shape WHERE id = ?', (ident,)).fetchone()
        return np.frombuffer(zlib.decompress(pts), dtype='<f8').reshape(-1,3), np.frombuffer(zlib.decompress(faces), dtype='<u4').reshape(-1,3)

    for asset, component, ref, profile, local, instances in placements:
        if ref not in templates:
            counts['mesh_asset_not_present'] += 1
            continue
        package, mesh, hlod, mesh_asset = templates[ref]
        if hlod:
            counts['hlod_components_excluded'] += 1
            continue
        shapes = assets.get((package, mesh), [])
        if not shapes:
            counts['mesh_has_no_decoded_triangles'] += 1
            continue
        has_nav = any(t == 'NavCollision' for _, t, _, _ in shapes)
        for j, instance in enumerate(instances if instances is not None else (None,)):
            world = local @ np.asarray(instance) if instance is not None else local
            determinant = np.linalg.det(world[:3,:3])
            if abs(determinant) < 1e-8:
                continue
            ident = db.execute('INSERT INTO placement VALUES (NULL,?,?,?,?,?,?)',
                               (asset, component, j, mesh_asset, profile, json.dumps(world[:3].tolist(), separators=(',',':')))).lastrowid
            for ident_shape, typ, setting, primitive in shapes:
                db.execute('INSERT INTO placement_shape VALUES (?,?,?)', (ident,ident_shape,'navigation_geometry' if typ == 'NavCollision' else 'physics_geometry'))
                if typ != 'NavCollision' and (has_nav or primitive in ('SphereElems','SphylElems')):
                    continue
                points, indices = shape(ident_shape)
                pts = points @ world[:3, :3].T + world[:3,3]
                faces = pts[indices]
                normal = np.cross(faces[:,1]-faces[:,0], faces[:,2]-faces[:,0])
                length = np.linalg.norm(normal,axis=1)
                up = normal[:,2] if determinant > 0 else -normal[:,2]
                wanted = (length > 20) & (up >= length * math.cos(math.radians(45)))
                selected = faces[wanted]
                if not len(selected):
                    continue
                coords = selected.reshape(-1,3)
                x0,y0,z0 = coords.min(axis=0)
                x1,y1,z1 = coords.max(axis=0)
                wid = db.execute('INSERT INTO walk_surface VALUES (NULL,?,?,?,?,?)',
                                 (ident,ident_shape,len(selected),'upward_faces_without_agent_clearance',encode(selected,'<f4'))).lastrowid
                db.execute('INSERT INTO walk_bounds VALUES (?,?,?,?,?,?,?)',(wid,x0,x1,y0,y1,z0,z1))
                counts['walk_candidate_triangles'] += len(selected)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    STAGE_DB.unlink(missing_ok=True)
    db = sqlite3.connect(STAGE_DB)
    db.executescript(TABLES)
    templates, assets, placements, stats, errors = scan(db)
    print('Collision scan:', dict(stats), 'component records', len(placements), 'parse issues', sum(errors.values()), flush=True)
    build_surfaces(db,templates,assets,placements,stats)
    for entry in ('shape', 'cooked_collision', 'placement', 'placement_shape','walk_surface','world_partition'):
        stats[entry] = db.execute(f'SELECT count(*) FROM {entry}').fetchone()[0]
    db.execute('CREATE INDEX placement_source ON placement(asset)')
    db.execute('CREATE INDEX placement_shapes ON placement_shape(shape_id)')
    metadata = {'coordinate_system': 'Unreal XYZ, centimetres, Z up',
                'triangle_order': 'orient normal upward with cross product, world-space in walk_surface',
                'candidate_rules': 'upward faces with slope at most 45 degrees; no capsule clearance test, no full navigation mesh or connectivity',
                'coverage': 'exported map and OpenWorld mesh packages; unresolved components and serialized complex geometry remain',
                'counts': dict(stats), 'parse_errors': [{'class': cls, 'error': err, 'count': n} for (cls,err),n in errors.items()]}
    db.executemany('INSERT INTO metadata VALUES (?,?)', ((key,json.dumps(value)) for key,value in metadata.items()))
    db.commit()
    assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
    db.close()
    STAGE_DB.replace(DB_PATH)
    (OUT / 'collision-coverage.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
    print('Exported:',dict(stats),flush=True)


if __name__ == '__main__':
    main()
