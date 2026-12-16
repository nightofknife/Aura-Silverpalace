import collections
import csv
import functools
import json
import math
import mmap
import os
import struct
from pathlib import Path

from export_collision import (
    OUT, ROOT, body_shapes, chaos_triangle_mesh, enum, field, import_names,
    np, resolve_object, substruct, tags, zen,
)
from fastgeo_components import read_components
from mesh_mounts import asset_package


RECOVERED = OUT / 'fastgeo-main'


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
    packages = {package: asset for asset in assets if (package := asset_package(asset))}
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
    outcomes = collections.Counter()
    profiles_seen = collections.defaultdict(collections.Counter)
    audit_file = RECOVERED / 'components.csv'
    with raw.open('wb') as v_out, tris.open('wb') as f_out, audit_file.open('w', encoding='utf-8', newline='') as stream:
        audit = csv.writer(stream)
        audit.writerow(('cell', 'component_offset', 'asset_index', 'profile', 'mesh', 'instances',
                        'is_batch', 'status', 'first_placement', 'placements'))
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
                tail = payload[end:]
                imports = import_names(archive)
                cell = Path(asset).stem
                refs = [resolve_object(key, archive, imports, package, objects)
                        for key, in struct.iter_unpack('<i', props['Assets'].data[4:])]

                @functools.lru_cache(None)
                def mesh(index):
                    pkg, public, idx = refs[index]
                    if idx is None:
                        return external(pkg, public)
                    context = build_mesh_context(archive, names, objects, idx, asset)
                    return (context, load_geometry(archive, names, objects, idx)) if context else None

                def record(status, obj_name, first):
                    placed = total_placements - first
                    outcomes[status] += 1
                    summary = profiles_seen[str(component.profile)]
                    summary[status] += component.quantity
                    summary['placements'] += placed
                    audit.writerow((cell, component.start, component.mesh_index, component.profile, obj_name,
                                    component.quantity, int(component.instances is not None), status,
                                    first if placed else '', placed))

                for component in read_components(tail, names, counts):
                    first = total_placements
                    profile = component.profile
                    index_id = component.mesh_index
                    if component.instances is not None:
                        counts['batch_records'] += 1
                        counts['instance_transforms'] += component.quantity
                    if not 0 <= index_id < len(refs) or refs[index_id] is None:
                        record('invalid_geometry_reference', '', first)
                        continue
                    pkg, _, idx = refs[index_id]
                    obj_name = objects[idx]['name'] if idx is not None else pkg.rsplit('/', 1)[-1]
                    # Preserve the existing vehicle-only review layer. It is
                    # explicitly subtracted before rasterizing the Pawn mesh.
                    if component.exclusion and not (profile == 'BlockVehicle' and component.exclusion == 'pawn_nonblocking'):
                        record(component.exclusion, obj_name, first)
                        continue
                    try:
                        decoded = mesh(index_id)
                    except (OSError, ValueError, struct.error, OverflowError, IndexError):
                        record('unsupported_body', obj_name, first)
                        continue
                    if decoded is None:
                        record('missing_mesh_context', obj_name, first)
                        continue
                    (target, obj_name, _, bounds), geometry = decoded
                    if not component.matches(bounds):
                        record('inconsistent_local_bounds', obj_name, first)
                        continue
                    if not geometry:
                        record('no_valid_triangle_or_convex_payload', obj_name, first)
                        missing_collision[target + ':' + obj_name] += 1
                        continue
                    for path in (asset, target):
                        if path not in source_ids:
                            source_ids[path] = len(sources)
                            sources.append(path)
                    for num, pose in enumerate(component.poses()):
                        before = total_faces
                        for kind, points, faces in raw_geom(geometry, pose):
                            v_out.write(points.tobytes())
                            f_out.write((faces + total_vertices).astype('<u4').tobytes())
                            all_bounds[0] = np.minimum(all_bounds[0], points.min(axis=0))
                            all_bounds[1] = np.maximum(all_bounds[1], points.max(axis=0))
                            total_vertices += len(points)
                            total_faces += len(faces)
                            parts.append([total_faces, total_placements, source_ids[asset], source_ids[target],
                                          obj_name, num, 'SPFastGeoContainer', kind])
                            counts[kind] += 1
                        if total_faces == before:
                            counts['rejected_placements'] += 1
                            continue
                        profiles.append(profile)
                        total_placements += 1
                    if total_placements > first:
                        total_components += 1
                        if component.instances is not None:
                            counts['instanced_fastgeo_components'] += 1
                            counts['instanced_placements'] += total_placements - first
                    record('recovered' if total_placements > first else 'no_usable_pose', obj_name, first)
                mesh.cache_clear()
            if k % 500 == 0:
                print('Containers checked:', k, 'placed collision triangles:', total_faces, dict(outcomes), flush=True)
    assert v_out.closed and f_out.closed
    assert len(parts) and total_faces and all_bounds.shape == (2,3)
    counts.update(outcomes)
    report = dict(bounds=all_bounds.tolist(), vertices=total_vertices, triangles=total_faces, placementCount=total_placements,
                  decodedComponents=total_components, scannedContainers=len(index), counts=counts, parts=parts, sources=sources, profiles=profiles,
                  method='FastGeo asset index, local union and world bounds, per-instance poses and Pawn responses')
    with (RECOVERED / 'model.json').open('w', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, separators=(',', ':'))
    (RECOVERED / 'component-coverage.json').write_text(json.dumps({
        'component_outcomes': outcomes, 'instances_by_profile': profiles_seen, 'counts': counts,
        'offset_origin': 'first byte after container properties',
        'units': 'Unreal XYZ centimetres, Z up',
        'vehicle_only': 'BlockVehicle retained for review, excluded from Recast',
    }, indent=2, sort_keys=True), encoding='utf-8')
    (RECOVERED / 'unresolved-shapes.json').write_text(json.dumps({'external_packages': missing_packages, 'collision_payloads': missing_collision}, indent=2), encoding='utf-8')
    print({key: val for key, val in report.items() if key not in {'parts','sources','profiles'}},flush=True)


if __name__ == '__main__':
    main()
