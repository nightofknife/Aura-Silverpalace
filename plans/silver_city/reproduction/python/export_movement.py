import bisect
import collections
import itertools
import json
import math
import os
import struct
from pathlib import Path

import read_tagged_properties as tags
from scan_navigation_objects import load_exports


import wire_format as protobuf


SRC = Path(os.environ['GRAYBOX_WORK']).resolve()
OUT = Path(os.environ['GRAYBOX_NAV_SOURCE']).resolve()
IDENTITY = ((0.0, 0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0))


def field(props, field_name, names, default=None):
    if field_name not in props:
        return default
    value = tags.basic(props[field_name], names)
    return default if value is None else value


def substruct(prop, names):
    result, end = tags.tagged(prop.data, names)
    if end != len(prop.data):
        raise ValueError(f'incomplete tagged struct {prop.name}')
    return result


def transform(prop, names):
    if prop is None:
        return IDENTITY
    values = substruct(prop, names)
    return tuple(field(values, name, names, default)
                 for name, default in zip(('Rotation', 'Translation', 'Scale3D'), IDENTITY))


def rotate(q, values):
    x, y, z, w = q
    a, b, c = values
    ux, uy, uz = (2 * (y * c - z * b), 2 * (z * a - x * c), 2 * (x * b - y * a))
    return (a + w * ux + y * uz - z * uy, b + w * uy + z * ux - x * uz, c + w * uz + x * uy - y * ux)


def apply(tr, point):
    q, shift, scale = tr
    rotated = rotate(q, tuple(x * s for x, s in zip(point, scale)))
    return tuple(round(x + d, 4) for x, d in zip(rotated, shift))


def primary_object(path):
    archive = path.read_bytes()
    names, objects = load_exports(archive)
    root = next(item for item in objects if item['name'] == path.stem)
    payload = archive[root['offset']:root['offset'] + root['size']]
    props, end = tags.from_object(payload, names)
    return names, props, payload, end


def table(path):
    names, props, payload, pos = primary_object(path)
    if 'RowStruct' not in props or struct.unpack_from('<I', payload, pos)[0]:
        raise ValueError(f'unexpected table header {path.name}')
    count, = struct.unpack_from('<I', payload, pos + 4)
    pos += 8
    rows = []
    for _ in range(count):
        name = tags.fname(payload, pos, names)
        row, pos = tags.tagged(payload, names, pos + 8)
        rows.append((name, row))
    if pos != len(payload):
        raise ValueError(f'unread table bytes {path.name}')
    return names, rows


def interp_points(prop, names):
    curve = substruct(prop, names)
    return tags.struct_array(curve['Points'], names), field(curve, 'bIsLooped', names, False)


def read_spline(prop, names):
    values = substruct(prop, names)
    tr = transform(values.get('SplineTransform'), names)
    positions, loop = interp_points(values['Position'], names)
    distance_rows, _ = interp_points(values['ReparamTable'], names)
    points = []
    for pos in positions:
        mode_bytes = pos['InterpMode'].data
        points.append({'input': field(pos, 'InVal', names, 0.0), 'position': field(pos, 'OutVal', names),
                       'arrive': field(pos, 'ArriveTangent', names), 'leave': field(pos, 'LeaveTangent', names),
                       'mode': tags.fname(mode_bytes, 0, names) if len(mode_bytes) == 8 else None})
    reparam = [(field(row, 'InVal', names, 0.0), field(row, 'OutVal', names, 0.0)) for row in distance_rows]
    return {'transform': tr, 'points': points, 'reparam': reparam,
            'loop': field(values, 'bClosedLoop', names, loop),
            'length_cm': field(values, 'SplineLength', names, reparam[-1][0] if reparam else 0)}


def spline_at_distance(spline, distance):
    points = spline['points']
    reparam = spline['reparam']
    if not points or not reparam:
        return None
    span = [row[0] for row in reparam]
    index = max(0, min(len(span) - 2, bisect.bisect_right(span, distance) - 1)) if len(span) > 1 else 0
    d0, k0 = reparam[index]
    d1, k1 = reparam[min(index + 1, len(reparam) - 1)]
    ratio = max(0.0, min(1.0, (distance - d0) / (d1 - d0))) if d0 != d1 else 0.0
    time = k0 + ratio * (k1 - k0)
    i = max(0, bisect.bisect_right([point['input'] for point in points], time) - 1)
    left = points[i]
    if i == len(points) - 1 and not spline['loop']:
        return apply(spline['transform'], left['position'])
    right = points[(i + 1) % len(points)]
    width = (right['input'] - left['input']) if i + 1 < len(points) else max(1.0, reparam[-1][1] - left['input'])
    t = max(0.0, min(1.0, (time - left['input']) / width)) if width else 0.0
    mode = left['mode'] or ''
    if 'Constant' in mode:
        components = left['position']
    elif 'Linear' in mode or not left['leave'] or not right['arrive']:
        components = tuple(a + t * (b - a) for a, b in zip(left['position'], right['position']))
    else:
        components = tuple((2*t**3 - 3*t**2 + 1)*a + (t**3 - 2*t**2 + t)*width*c
                           + (-2*t**3 + 3*t**2)*b + (t**3 - t**2)*width*d
                           for a, b, c, d in zip(left['position'], right['position'], left['leave'], right['arrive']))
    return apply(spline['transform'], components)


def resolve_spline(prop, names):
    path = tags.fname(prop.data, 0, names)
    if path == 'None':
        return None, None
    path = 'SilverPalace/Content/' + path.removeprefix('/Game/') + '.uasset'
    local = Path(os.environ['GRAYBOX_ASSET_ROOT']) / path
    if not local.is_file():
        return None, path
    snames, sprops, _, _ = primary_object(local)
    return read_spline(sprops['SplineData'], snames), path


def membership():
    results = collections.defaultdict(set)
    for mode in ('Duct', 'SpecialMove', 'Elevator', 'CableCar', 'Tram'):
        local = Path(os.environ['GRAYBOX_MEMBERSHIP_ROOT'])
        for asset in local.glob(f'SilverPalace/Content/SceneManagement/StaticMobile/*/{mode}EditMode/*/*_Partition.json'):
            data = json.loads(asset.read_text(encoding='utf-8-sig'))
            for key in ('streamingCells', 'nonStreamingCells'):
                for cell in data.get(key, []):
                    for system in cell.get('instanceBySystemMap', {}).values():
                        for group in ('instanceIds',):
                            for instance in system.get(group, []):
                                results[mode, instance].add(asset.parent.name)
    return results


def export_movement():
    OUT.mkdir(parents=True, exist_ok=True)
    sources = json.loads((SRC / 'logic/sources.json').read_text(encoding='utf-8'))
    nodes, edges, splines, candidates, geometric_links = {}, [], {}, [], []
    membership_index = membership()

    def node(ident, position, **details):
        nodes[ident] = {'id': ident, 'xyz_cm': position, **details}
        return ident

    def edge(a, b, kind, **details):
        edges.append({'from': a, 'to': b, 'kind': kind, **details})

    duct_asset = Path(os.environ['GRAYBOX_MEMBERSHIP_ROOT']) / 'SilverPalace/Content/TableData/Binary/Client/p_ductinstanceobject.data'
    blob = dict(protobuf.fields(duct_asset.read_bytes()))
    dname, drows = table(SRC / 'logic/DT_DuctInstanceTable.uasset')
    for _, row in drows:
        dev = field(row, 'InstanceId', dname)
        splines[f'duct:{dev}'] = read_spline(row['SplineDataStruct'], dname)
    declared_ducts = []
    for _, record in protobuf.fields(blob[2]):
        raw = dict(protobuf.fields(record))
        dev = raw[1]
        coordinate = tuple(float(value) for _, value in list(protobuf.fields(raw[2]))[1:4])
        node(f'duct:{dev}', coordinate, kind='duct', source='p_ductinstanceobject.data', region_id=raw.get(5),
             duct_type=raw.get(4), mobile_regions=sorted(membership_index['Duct', dev]),
             conditions={'task_completion': raw.get(6), 'security_level': raw.get(7),
                         'interacting_entity_id': raw.get(8), 'cost_id': raw.get(10), 'cost_count': raw.get(11)})
        if raw.get(12):
            declared_ducts.append((dev, raw[12]))
    for a, b in declared_ducts:
        source, target = f'duct:{a}', f'duct:{b}'
        if target in nodes:
            edge(source, target, 'duct_teleport', evidence='TeleportPointID', source='p_ductinstanceobject.data')
        else:
            candidates.append({'device': source, 'unresolved_target_id': b, 'source': 'p_ductinstanceobject.data'})
    for ident, spline in list(splines.items()):
        if ident not in nodes or not spline['points'] or not spline['length_cm']:
            continue
        start = spline_at_distance(spline, 0)
        end = spline_at_distance(spline, spline['length_cm'])
        alignment = math.dist(nodes[ident]['xyz_cm'], start) if start is not None else None
        if start is not None and end is not None and not spline['loop'] and alignment <= 50 and math.dist(start, end) > 100:
            finish = node(f'{ident}:spline_end', end, kind='duct_spline_end', source='DT_DuctInstanceTable.uasset',
                          region_id=nodes[ident]['region_id'])
            geometric_links.append({'from': ident, 'to': finish, 'kind': 'duct_spline', 'spline': ident,
                                    'evidence': 'spline_start_agrees_with_device_location',
                                    'source': 'DT_DuctInstanceTable.uasset', 'entry_alignment_cm': round(alignment, 3),
                                    'requires_runtime_validation': True})
        else:
            candidates.append({'device': ident, 'kind': 'duct_spline', 'spline': ident,
                               'start_xyz_cm': start, 'end_xyz_cm': end, 'source': 'DT_DuctInstanceTable.uasset',
                               'entry_alignment_cm': alignment})

    for path in sorted((SRC / 'logic').glob('DT_SpecialMoveSetup_100*.uasset')):
        names, rows = table(path)
        for _, row in rows:
            ident = field(row, 'SMSetup_ID', names)
            key = f'{path.stem.removeprefix("DT_SpecialMoveSetup_")}:{ident}'
            prop = row['SMSetup_Data']
            if len(prop.data) < 8:
                continue
            struct_size, = struct.unpack_from('<i', prop.data, 4)
            if struct_size != len(prop.data) - 8:
                raise ValueError(f'SpecialMove data length mismatch {path.name} {ident}')
            values, end = tags.tagged(prop.data, names, 8)
            if end != len(prop.data) or not values:
                continue
            family = next(iter(values)).split('_', 1)[0]
            if family in {'SMRapidAscent', 'SMRapidDescent'}:
                a = field(values, family + '_TriggerLocation', names)
                b = field(values, family + '_TargetLocation', names)
                if a is not None and b is not None and math.dist(a, b) > 0:
                    data = {'source': path.name, 'instance_id': ident, 'mobile_regions': sorted(membership_index['SpecialMove', ident]),
                            'interacting_object_id': field(row, 'SMSetup_InteractingObjectID', names)}
                    ka = node(f'special:{key}:trigger', a, kind=family, **data)
                    kb = node(f'special:{key}:target', b, kind=family, **data)
                    edge(ka, kb, family, evidence='TriggerLocation/TargetLocation', source=path.name)
                    continue
            candidates.append({'kind': family, 'device': f'special:{key}', 'source': path.name,
                               'xyz_cm': transform(row.get('SMSetup_Transform'), names)[1],
                               'fields': {key: tags.basic(value, names) for key, value in values.items()
                                          if tags.basic(value, names) is not None},
                               'mobile_regions': sorted(membership_index['SpecialMove', ident])})

    path = SRC / 'logic/DT_ElevatorConfig.uasset'
    names, rows = table(path)
    for _, row in rows:
        dev = field(row, 'ElevatorID', names)
        spline, spline_path = resolve_spline(row['SplineDataAsset'], names)
        tr = transform(row.get('ActorTransform'), names)
        ident = f'elevator:{dev}'
        if spline:
            splines[ident] = spline
        floors = []
        for floor in tags.struct_array(row['Floors'], names):
            stop = field(floor, 'FloorID', names)
            distance = field(floor, 'Distance', names)
            location = spline_at_distance(spline, distance) if spline is not None and distance is not None else None
            position = apply(tr, location) if location is not None else None
            floors.append(node(f'{ident}:floor:{stop}', position, kind='elevator_floor', source=path.name,
                               floor_id=stop, distance_cm=distance, spline_asset=spline_path, mobile_regions=sorted(membership_index['Elevator', dev]),
                               position_basis='actor_transform_applied_to_spline',
                               floor_call_interaction_id=field(floor, 'FloorCallInteractionID', names),
                               detection_relative_transform=transform(floor.get('DetectionRelativeTransform'), names),
                               detection_extent_cm=field(floor, 'DetectionExtent', names)))
        for first, second in itertools.permutations(floors, 2):
            edge(first, second, 'elevator', source=path.name, evidence='same_cabin_floor_config',
                 passenger_speed_cm_s=field(row, 'PassengerSpeed', names), spline=ident,
                 cabin_interaction_id=field(row, 'CabinInteractionID', names))

    for mode, path in (('tram', SRC / 'logic/DT_TramRouteInfo.uasset'), ('cable_car', SRC / 'logic/DT_CableCarRouteInfo.uasset')):
        names, rows = table(path)
        for _, row in rows:
            dev = field(row, 'RouteId', names)
            spline, path_to_spline = resolve_spline(row['SplineDataAsset'], names)
            ident = f'{mode}:{dev}'
            if spline:
                splines[ident] = spline
            stations = []
            for station in tags.struct_array(row['Stations'], names):
                serial = field(station, 'StationId', names)
                percent = field(station, 'StopPercent', names)
                dist = spline['length_cm'] * percent if spline is not None and percent is not None else None
                position = spline_at_distance(spline, dist) if dist is not None else None
                stations.append(node(f'{ident}:station:{serial}', position, kind=mode + '_station', source=path.name,
                                     region_id=field(row, 'SubregionID', names), stop_percent=percent, spline_asset=path_to_spline,
                                     position_basis='spline_distance_at_stop_percent', puzzle_id=field(station, 'PuzzleID', names)))
            period = field(row, 'CyclePeriod', names)
            timeline = substruct(row['SharedSchedule'], names) if 'SharedSchedule' in row else {}
            events = tags.struct_array(timeline['Events'], names) if 'Events' in timeline else []
            stops = [(field(event, 'Time', names), field(event, 'StationIndex', names)) for event in events
                     if str(field(event, 'EventType', names, '')).endswith('::Arrive')]
            covered = set()
            stops = sorted((time, index) for time, index in stops if time is not None and index is not None and 0 <= index < len(stations))
            if period and stops:
                stops.append((stops[0][0] + period, stops[0][1]))
            for (t0, a), (t1, b) in zip(stops, stops[1:]):
                if a == b or (a, b) in covered:
                    continue
                covered.add((a, b))
                edge(stations[a], stations[b], mode, evidence='scheduled_arrivals', source=path.name,
                     spline=ident if spline else None, period_seconds=period, arrival_to_arrival_seconds=round(t1 - t0, 3))
            if not covered:
                candidates.append({'kind': mode, 'device': ident, 'station_ids': stations,
                                   'source': path.name, 'reason': 'no distinct scheduled arrivals'})

    assert all(e['from'] in nodes and e['to'] in nodes for e in edges + geometric_links)
    out = {'coordinate_system': 'Unreal XYZ, centimetres, Z up; region IDs preserved',
           'nodes': list(nodes.values()), 'links': edges, 'geometric_links': geometric_links, 'unverified_candidates': candidates,
           'source_packages': sources}
    (OUT / 'movement-links.json').write_text(json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    (OUT / 'movement-splines.json').write_text(json.dumps(splines, ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    print('Nodes:', len(nodes), 'links:', collections.Counter(e['kind'] for e in edges), 'geometric links:', len(geometric_links), 'splines:', len(splines),
          'unverified:', collections.Counter(p.get('kind', 'unresolved') for p in candidates),
          'links missing endpoint coordinates:', sum(any(nodes[e[k]]['xyz_cm'] is None for k in ('from','to')) for e in edges))


if __name__ == '__main__':
    export_movement()
