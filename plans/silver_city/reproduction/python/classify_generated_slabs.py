import hashlib
import json


import numpy as np

from export_movement import OUT
PROFILE_CATEGORIES = {'AirWall': 'air_wall', 'BlockVehicle': 'vehicle_blocker'}


def main():
    root = OUT / 'fastgeo-main'
    meta = json.loads((root / 'model.json').read_text(encoding='utf-8'))
    positions = np.memmap(root / 'positions.f32', dtype='<f4', mode='r', shape=(meta['vertices'], 3))
    indices = np.memmap(root / 'indices.u32', dtype='<u4', mode='r', shape=(meta['triangles'], 3))
    rules = {'mesh_prefix': 'Engine_Generated_Collision_Mesh_', 'primitive': 'ConvexElems',
             'min_short_span_m': 24, 'min_long_span_m': 64, 'max_thickness_m': 10,
             'max_thickness_ratio': .12, 'min_upward_projected_area_m2': 1200}
    reports = []
    profiles = meta['profiles']
    assert len(profiles) == meta['placementCount']
    layers = {key: {'count': 0, 'wire_positions': [], 'placements': set()}
              for key in ['slab', *PROFILE_CATEGORIES.values()]}
    first = 0
    for end, placement, source, mesh, name, instance, kind, primitive in meta['parts']:
        start, first = first, end
        profile = profiles[placement]
        category = PROFILE_CATEGORIES.get(profile)
        if not category and (not name.startswith(rules['mesh_prefix']) or kind != 'SPFastGeoContainer' or primitive != rules['primitive']):
            continue
        triangles = positions[indices[start:end]]
        grouped = triangles.reshape(-1, 3)
        minimum, maximum = grouped.min(axis=0), grouped.max(axis=0)
        dx, dy, dz = maximum - minimum
        short, long = sorted((dx, dz))
        if not category and (short < rules['min_short_span_m'] or long < rules['min_long_span_m']
                or dy > rules['max_thickness_m'] or dy > short * rules['max_thickness_ratio']):
            continue
        normals = np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0])
        upward = normals[:,1] > .98 * np.linalg.norm(normals, axis=1)
        projected = float(np.maximum(normals[upward,1], 0).sum()/2)
        if not category and projected < rules['min_upward_projected_area_m2']:
            continue
        category = category or 'slab'
        top = triangles[int(np.argmax(normals[:,1]))].mean(axis=0)
        reports.append(dict(first_triangle=start, end_triangle=end, placement=placement,
                            asset=meta['sources'][mesh], map_cell=meta['sources'][source], object=name, instance=instance,
                            bounds_m=[minimum.tolist(), maximum.tolist()], projected_area_m2=round(projected, 3),
                            representative_top_m=top.tolist(), profile=profile, category=category))
        layer = layers[category]
        layer['placements'].add(placement)
        # Exact convex edges from the source, with coincident shared edges drawn once.
        points, mapping = np.unique(grouped, axis=0, return_inverse=True)
        edges = set()
        for a,b,c in mapping.reshape(-1,3):
            for u,v in ((a,b),(b,c),(c,a)):
                if u != v:
                    edges.add((min(u,v), max(u,v)))
        for a,b in sorted(edges):
            layer['wire_positions'].extend(float(x) for x in points[a])
            layer['wire_positions'].extend(float(x) for x in points[b])
    for layer in layers.values():
        layer['count'] = len(layer.pop('placements'))
    revision = hashlib.sha256(json.dumps(reports,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    document = dict(source_triangle_count=meta['triangles'], revision=revision, rules=rules, parts=reports,
                    layers=layers, count=len(reports),
                    excluded_triangles=sum(x['end_triangle']-x['first_triangle'] for x in reports if x['category'] != 'air_wall'))
    (OUT / 'generated-slab-review.json').write_text(json.dumps(document,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    print('Reviewed volume counts:', {key: layer['count'] for key, layer in layers.items()})
    print('Excluded from pawn geometry:', document['excluded_triangles'], 'triangles')


if __name__ == '__main__':
    main()
