"""PC main-world props spawned from the destructible object tables.

Use the intact mesh's simple collision. Group transforms describe streaming,
children already carry world transforms. Template trigger volumes are not
character collision, even when the trigger and the mesh have similar bounds.
"""
import collections
import csv
import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np

import read_tagged_properties as tags
from export_collision import body_shapes, enum, matrix, pawn_exclusion, unreal_rotator
from export_movement import field, substruct, table
from mesh_mounts import asset_package
from scan_navigation_objects import ROOT, class_path, load_exports, script_classes
from wire_format import fields


MODE = 'DestructableObjectEditMode'
SCENE = f'silverpalace/content/scenemanagement/static/100/{MODE.lower()}/'
CLIENT = 'silverpalace/content/tabledata/binary/client/'
INSTANCES = CLIENT + 'c_doinstancesheetname.data'
GROUPS = CLIENT + 'c_dogroupsheet.data'
TEMPLATES = 'silverpalace/content/logicres/configs/data/dt_destructableobjecttemplatetable.uasset'


def vector(payload, marker):
    values = list(fields(payload))
    if len(values) != 4 or any(k != 1 for k, _ in values) or values[0][1] != marker:
        raise ValueError(f'Invalid {marker!r} in destructible table')
    xyz = tuple(float(value) for _, value in values[1:])
    if not all(map(math.isfinite, xyz)):
        raise ValueError('Invalid destructible transform')
    return xyz


def records(data, *, groups):
    head = dict(fields(data))
    kind = b'C_DOGroupSheet' if groups else b'C_DOInstanceSheetName'
    if b'message ' + kind + b'{' not in head[1]:
        raise ValueError('Unexpected destructible object table')
    result = {}
    for key, payload in fields(head[2]):
        pairs = list(fields(payload))
        row = dict(pairs)
        ident = row[1]
        if key != 1 or not isinstance(ident, int) or not 0 < ident < 2**53 or ident in result:
            raise ValueError(f'Invalid or duplicate destructible ID {ident}')
        if groups:
            result[ident] = [value for field_id, value in pairs if field_id == 4]
        else:
            result[ident] = (vector(row[2], b'FVector'), vector(row[3], b'FRotator'),
                             (row[4], row[5], row[6]), row.get(7, 0))
    return result


def membership(worlds, partitions):
    """Cross-check partition IDs. Neither set of bounding boxes is geometry."""
    ids = set()
    for world in worlds:
        if world.get('multipleInstanceIds'):
            raise ValueError('Unsupported multi-instance destructible layer')
        for ident in world['instanceIds']:
            if ident in ids:
                raise ValueError(f'Duplicate world object {ident}')
            ids.add(ident)
    partition_ids = set()
    for grid in partitions:
        for cell in grid['streamingCells'] + grid['nonStreamingCells']:
            source = cell['instanceBySystemMap'][MODE]
            if grid['bIsDynamic'] or any(v for key, v in source.items() if key.endswith('Map')):
                raise ValueError('Conditional destructible layer needs separate review')
            partition_ids.update(source['instanceIds'])
    if not ids or ids != partition_ids:
        raise ValueError('Destructible partition membership mismatch')
    return ids


def expand(ids, groups, instances):
    rows = {}
    for parent in sorted(ids):
        if parent in groups and (parent in instances or not groups[parent]):
            raise ValueError(f'Ambiguous destructible group {parent}')
        for ident in groups.get(parent, [parent]):
            if ident in rows or ident not in instances:
                raise ValueError(f'Duplicate or missing world instance {ident}')
            location, rotation, quality, sublevel = instances[ident]
            if sublevel or len(set(quality)) != 1:
                raise ValueError(f'Conditional sublevel or quality variant at {ident}')
            rows[ident] = dict(id=ident, parent=parent, template=quality[0],
                               xyz_cm=location, rotation_deg=rotation)
    return list(rows.values())


def mesh_geometry(data, script, record):
    names, exports = load_exports(data)
    bodies = [obj for obj in exports if class_path(obj['class_index'], exports, script) == '/Script/Engine.BodySetup']
    if len(bodies) != 1:
        raise ValueError(f"Expected a single BodySetup for {record['mesh']}")
    obj, = bodies
    raw = data[obj['offset']:obj['offset'] + obj['size']]
    props, _ = tags.from_object(raw, names)
    body = substruct(props['DefaultInstance'], names) if 'DefaultInstance' in props else {}
    profile = field(body, 'CollisionProfileName', names)
    record.update(profile=profile, trace=enum(props.get('CollisionTraceFlag'), names))
    reason = pawn_exclusion(body, names, profile)
    if reason:
        record['excluded'] = reason
        return []
    if record['trace'] != 'CTF_UseSimpleAsComplex' or profile not in {'LevelBuilding', 'LevelLargeDecoration'}:
        raise ValueError(f"Unhandled destructible collision policy for {record['mesh']}")
    shapes = list(body_shapes(props, names))
    if not shapes:
        raise ValueError(f"Missing destructible shape for {record['mesh']}")
    record['primitives'] = [kind for kind, _ in shapes]
    return [geometry for _, geometry in shapes]


def read_index(path):
    rows = {}
    if path.is_file():
        with path.open(encoding='utf-8-sig', newline='') as stream:
            for row in csv.DictReader(stream):
                if row.get('state', 'verified') == 'verified':
                    rows[row['asset'].casefold()] = row
    return rows


def load_layer():
    explicit = os.environ.get('GRAYBOX_DESTRUCTIBLE_ROOT')
    root = Path(explicit).resolve() if explicit else ROOT
    assets = read_index(root / 'asset-index.csv')
    paks = read_index(root / 'pak-navigation-index.csv')
    if not explicit and TEMPLATES not in assets and INSTANCES not in paks and GROUPS not in paks:
        return None  # Older snapshots have no instance tables.
    digests = {}

    def source(key, *, pak=False):
        row = (paks if pak else assets).get(key)
        if row is None:
            raise ValueError(f'Incomplete destructible input: {key}')
        asset = row['asset']
        path = ((root / 'pak-supplement' if pak else root) / asset).resolve()
        if not path.is_relative_to(root) or path.stat().st_size != int(row['bytes']):
            raise ValueError(f'Invalid destructible input: {key}')
        digests[asset] = hashlib.sha256(path.read_bytes()).hexdigest()
        return path

    def selection(suffix):
        return [json.loads(source(key, pak=True).read_text(encoding='utf-8-sig'))
                for key in sorted(paks) if key.startswith(SCENE) and key.endswith(suffix)]

    worlds = selection('_wb.json')
    partitions = selection('_partition.json')
    ids = membership(worlds, partitions)
    groups = records(source(GROUPS, pak=True).read_bytes(), groups=True)
    instances = records(source(INSTANCES, pak=True).read_bytes(), groups=False)
    rows = expand(ids, groups, instances)
    counts = collections.Counter(row['template'] for row in rows)
    names, templates = table(source(TEMPLATES))
    packages = {asset_package(key): key for key in assets if key.endswith('.uasset')}
    script = script_classes()
    catalog, geometry = {}, {}
    for key, props in templates:
        ident = int(key)
        if ident not in counts:
            continue
        package = tags.fname(props['DefaultMesh'].data, 0, names)
        record = dict(mesh=package.rsplit('/', 1)[-1], instances=counts[ident])
        catalog[ident] = record
        if package == 'None':
            record.update(excluded='no_static_mesh', actor=tags.fname(props['BPAssetPath'].data, 0, names))
            geometry[ident] = []
            continue
        asset = packages.get(package.casefold())
        if asset is None:
            raise ValueError(f'Missing destructible model {package}')
        geometry[ident] = mesh_geometry(source(asset).read_bytes(), script, record)
    if set(catalog) != set(counts):
        raise ValueError('Missing main-world destructible template')
    included = sum(count for ident, count in counts.items() if geometry[ident])
    summary = dict(state='intact_assumed', worlds=len(worlds), partitions=len(partitions),
                   groups=len(ids.intersection(groups)), singles=len(ids.difference(groups)),
                   instances=len(rows), included=included, excluded=len(rows) - included,
                   outside_world=len(instances) - len(rows), templates=len(catalog))
    return dict(summary=summary, templates=catalog, instances=rows, sha256=digests), geometry


def shapes(layer, first_triangle):
    model, geometry = layer
    for row in model['instances']:
        parts = geometry[row['template']]
        if not parts:
            continue
        pose = matrix((unreal_rotator(row['rotation_deg']), row['xyz_cm'], (1, 1, 1)))
        row['first_triangle'] = first_triangle
        for points, faces in parts:
            xyz = points @ pose[:3, :3].T + pose[:3, 3]
            if not np.isfinite(xyz).all() or np.abs(xyz).max() > 1_000_000:
                raise ValueError(f"Invalid world coordinates for {row['id']}")
            yield xyz, faces
            first_triangle += len(faces)
        row['end_triangle'] = first_triangle
