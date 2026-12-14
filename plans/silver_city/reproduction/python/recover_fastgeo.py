import collections
import csv
import csv
import functools
import json
import math
import mmap
import os
import re
import struct
from pathlib import Path

from export_collision import np, ROOT, OUT, zen, tags, resolve_object, import_names, substruct, field, matrix, body_shapes, enum, instance_matrices, chaos_triangle_mesh


RECOVERED = OUT / 'fastgeo-main'
INSTANCE_MARKER = struct.pack('<f', .1)
QUERY_PROFILES = {'QueryAndPhysics', 'QueryOnly', 'QueryAndProbe'}
SKIP_PROFILE = re.compile(r'no.?collision|overlap|trigger', re.I)


def build_mesh_context(data, names, objects, i, asset):
    if not 0 <= i < len(objects):
        return None
    item = objects[i]
    payload = data[item['offset']:item['offset']+item['size']]
    try:
        props, _ = tags.from_object(payload, names)
    except (ValueError, struct.error):
        return None
    if 'ExtendedBounds' not in props:
        return None
    values = substruct(props['ExtendedBounds'], names)
    bounds = (*field(values, 'Origin', names, (0,0,0)), *field(values, 'BoxExtent', names, (0,0,0)), field(values, 'SphereRadius', names, 0))
    if not all(math.isfinite(x) for x in bounds) or bounds[-1] <= 0:
        return None
    return asset, item['name'], i, bounds


def load_geometry(data, names, objects, index):
    output = []
    for child in objects:
        if child['outer'] != index or not child['name'].startswith('BodySetup'):
            continue
        payload = data[child['offset']:child['offset']+child['size']]
        props, end = tags.from_object(payload, names)
        trace = enum(props.get('CollisionTraceFlag'), names)
        if trace and trace.endswith('CTF_UseComplexAsSimple'):
            geometry = chaos_triangle_mesh(payload[end:], names)
            if geometry is not None:
                output.append(('ChaosTriangleMesh', *geometry))
        else:
            output.extend((kind, vertices, faces) for kind, (vertices, faces) in body_shapes(props, names))
    return output


def native_component(tail, start, bounds):
    if start < 12 or start + 272 > len(tail):
        return None
    transform = struct.unpack_from('<10d', tail, start)
    if not all(math.isfinite(x) for x in transform) or abs(sum(x*x for x in transform[:4]) - 1) > 1e-5:
        return None
    if not all(0.00001 <= abs(scale) <= 200 for scale in transform[7:]):
        return None
    if max(abs(x) for x in transform[4:7]) > 2e6:
        return None
    world = matrix((transform[:4], transform[4:7], transform[7:]))
    expected_center = world[:3, :3] @ bounds[:3] + world[:3, 3]
    stored_center = struct.unpack_from('<3d', tail, start + 216)
    if not np.allclose(expected_center, stored_center, atol=.8, rtol=0):
        return None
    return world


def component_profile(tail, names, start, limit, collision_name):
    begin = tail.find(collision_name, start + 272, min(start + 540, limit))
    if begin < 0:
        return None
    try:
        fields, end = tags.tagged(tail[:limit], names, begin)
        enabled = enum(fields.get('CollisionEnabled'), names)
        profile = field(fields, 'CollisionProfileName', names)
    except (ValueError, struct.error):
        return None
    if not enabled or enabled.rsplit('::', 1)[-1] not in QUERY_PROFILES or (profile and SKIP_PROFILE.search(profile)):
        return None
    return profile, end


def batched_instances(tail, start, limit):
    offsets = []
    for match in re.finditer(re.escape(INSTANCE_MARKER), tail[start:min(limit, start+1024)]):
        offset = start + match.start()
        if offset + 20 > limit:
            continue
        width, quantity = struct.unpack_from('<II', tail, offset + 12)
        if width == 128 and 1 <= quantity < 800_000 and offset + 20 + width*quantity <= limit:
            offsets.append((offset, offset + 20 + width*quantity))
    if len(offsets) != 1:
        return []
    lookup, last = offsets[0]
    return instance_matrices(tail[lookup:last])


def raw_geom(geometry, world):
    determinant = np.linalg.det(world[:3, :3])
    if abs(determinant) < 1e-8:
        return
    for kind, vertices, faces in geometry:
        points = vertices @ world[:3, :3].T + world[:3, 3]
        points = points[:, [0, 2, 1]] * (0.01, 0.01, -0.01)
        if not np.isfinite(points).all() or np.abs(points).max() > 10_000:
            continue
        if determinant < 0:
            faces = faces[:, [0,2,1]]
        yield kind, points.astype('<f4'), faces.astype('<u4')


def main():
    RECOVERED.mkdir(parents=True, exist_ok=True)
    index_path = Path(os.environ['GRAYBOX_WORK']) / 'fastgeo-export-index.json'
    index = json.loads(index_path.read_text(encoding='utf-8'))['SPFastGeoContainer']
    with (ROOT / 'asset-index.csv').open(encoding='utf-8-sig', newline='') as stream:
        assets = [row['asset'] for row in csv.DictReader(stream) if row['state'] == 'verified'
                  and row['asset'].lower().endswith('.uasset')]
    packages = {('/game/' + asset.removeprefix('SilverPalace/Content/').removesuffix('.uasset')).casefold(): asset for asset in assets}
    counts = collections.Counter()
    missing_packages = collections.Counter()
    missing_collision = collections.Counter()

    @functools.lru_cache(maxsize=4000)
    def external(package, public):
        asset = packages.get(package)
        if asset is None:
            missing_packages[package] += 1
            return None
        with open(zen.win_path(ROOT / asset), 'rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            names, objects = zen.load_exports(data)
            i = next((i for i, obj in enumerate(objects) if obj['public'] == public), -1)
            context = build_mesh_context(data, names, objects, i, asset)
            if context is None:
                return None
            return context, load_geometry(data, names, objects, i)

    total_vertices = total_faces = total_components = total_placements = 0
    all_bounds = np.array([[np.inf]*3,[-np.inf]*3]); sources = []; source_ids = {}; parts = []; profiles = []
    raw = RECOVERED / 'positions.f32'; tris = RECOVERED / 'indices.u32'
    with raw.open('wb') as v_out, tris.open('wb') as f_out:
        for k, (length, asset, name, offset) in enumerate(index, start=1):
            if length <= 17:
                counts['empty_containers'] += 1
                continue
            with open(zen.win_path(ROOT / asset), 'rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as archive:
                names, objects = zen.load_exports(archive)
                package = tags.fname(archive, 8, names).casefold()
                payload = archive[offset:offset+length]
                props, end = tags.from_object(payload, names)
                if 'Assets' not in props or 'CollisionEnabled' not in names:
                    counts['no_geometry_references_or_collision'] += 1
                    continue
                collision = struct.pack('<II', names.index('CollisionEnabled'), 0)
                tail = payload[end:]
                imports = import_names(archive)
                located = {}
                for (key,) in struct.iter_unpack('<i', props['Assets'].data[4:]):
                    ref = resolve_object(key, archive, imports, package, objects)
                    if ref is None:
                        continue
                    pkg, public, idx = ref
                    try:
                        ext = external(pkg, public) if idx is None else None
                        outcome = ext[0] if ext else build_mesh_context(archive, names, objects, idx, asset) if idx is not None else None
                        if outcome is None:
                            continue
                    except (OSError, ValueError, struct.error):
                        counts['invalid_geometry_reference'] += 1
                        continue
                    target, obj_name, obj_number, bounds = outcome
                    search = struct.pack('<7d', *bounds)
                    found = tail.find(search)
                    while found >= 0:
                        start = found - 160
                        world = native_component(tail, start, bounds)
                        if world is not None:
                            entry = located.get(start)
                            if entry is None:
                                located[start] = (outcome, world, ext)
                            elif entry and entry[0][:3] != outcome[:3]:
                                located[start] = False
                                counts['ambiguous_mesh_bounds'] += 1
                        found = tail.find(search, found + 56)
                starts = sorted(located)
                for start, limit in zip(starts, starts[1:] + [len(tail)]):
                    if not located[start]:
                        continue
                    outcome, world, ext = located[start]
                    floor = component_profile(tail, names, start, limit, collision)
                    if floor is None:
                        counts['no_valid_query_profile'] += 1
                        continue
                    profile, prop_end = floor
                    target, obj_name, obj_number, bounds = outcome
                    try:
                        geometry = ext[1] if ext else load_geometry(archive, names, objects, obj_number)
                    except (ValueError, struct.error, OverflowError):
                        counts['unsupported_body'] += 1
                        continue
                    if not geometry:
                        counts['no_valid_triangle_or_convex_payload'] += 1
                        missing_collision[target + ':' + obj_name] += 1
                        continue
                    total_components += 1
                    instanced = batched_instances(tail, prop_end, limit)
                    if instanced:
                        worlds = [world @ np.asarray(instance) for instance in instanced]
                        counts['instanced_fastgeo_components'] += 1
                    else:
                        worlds = [world]
                    for num, pose in enumerate(worlds):
                        profiles.append(profile)
                        for kind, points, faces in raw_geom(geometry, pose):
                            v_out.write(points.tobytes())
                            f_out.write((faces + total_vertices).astype('<u4').tobytes())
                            all_bounds[0] = np.minimum(all_bounds[0], points.min(axis=0))
                            all_bounds[1] = np.maximum(all_bounds[1], points.max(axis=0))
                            total_vertices += len(points)
                            total_faces += len(faces)
                            for path in (asset, target):
                                if path not in source_ids:
                                    source_ids[path] = len(sources)
                                    sources.append(path)
                            parts.append([total_faces, total_placements, source_ids[asset], source_ids[target], obj_name, num, 'SPFastGeoContainer', kind]);
                            counts[kind] += 1
                        total_placements += 1
                if not located:
                    counts['no_unique_mesh_transform_match'] += 1
            if k % 1000 == 0:
                print('Containers checked:', k, 'placed collision triangles:', total_faces, flush=True)
    assert v_out.closed and f_out.closed
    assert len(parts) and total_faces and all_bounds.shape == (2,3)
    report = dict(bounds=all_bounds.tolist(), vertices=total_vertices, triangles=total_faces, placementCount=total_placements,
                  decodedComponents=total_components, scannedContainers=len(index), counts=counts, parts=parts, sources=sources, profiles=profiles,
                  method='exact mesh extended bounds and checked world transform; query-enabled primitives or cooked Chaos triangles')
    (RECOVERED / 'model.json').write_text(json.dumps(report, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    (RECOVERED / 'unresolved-shapes.json').write_text(json.dumps({'external_packages': missing_packages, 'collision_payloads': missing_collision}, indent=2), encoding='utf-8')
    print({key: val for key, val in report.items() if key not in {'parts','sources','profiles'}},flush=True)


if __name__ == '__main__':
    main()
