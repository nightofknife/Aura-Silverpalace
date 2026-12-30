"""Optional orthographic reference layer from the V9 building collision components.

It is intentionally separate from the ground mesh. Roofs, facades, arches and
structures at different elevations can overlap in this projection.
"""
from pathlib import Path
import argparse
import hashlib
import json
import re

import numpy as np


def project(ground: Path, out: Path):
    import cv2
    from PIL import Image

    index = json.loads((ground / 'navigation-index.json').read_bytes())
    src = ground / 'fastgeo-main'
    data = json.loads((src / 'model.json').read_bytes())
    if (data['decodedComponents'] != index['fastgeo_components']
            or any(index['fastgeo_counts'].get(k) != data['counts'][k] for k in ('BoxElems', 'ConvexElems'))):
        raise ValueError('Wrong collision overlay for this ground')
    pos = np.memmap(src / 'positions.f32', '<f4', 'r').reshape(-1, 3)
    faces = np.memmap(src / 'indices.u32', '<u4', 'r').reshape(-1, 3)
    if len(pos) != data['vertices'] or len(faces) != data['triangles']:
        raise ValueError('Incomplete FastGeo arrays')
    # Unreal X/Y centimetres. A 40 cm pixel is only for the visual reference;
    # all hit testing uses the packaged Detour geometry instead.
    lo_x, lo_y, hi_x, hi_y = -80000, -103000, 218000, 225000
    cell = 40
    canvas = np.zeros(((hi_y-lo_y)//cell, (hi_x-lo_x)//cell), np.uint8)
    scale = 100 / cell
    include = re.compile(r'BLDN|Building|_POI_|_Tower_|_Church_|_House_|_Palace_', re.I)
    exclude = re.compile(r'Stair|Garden|Pavement|Rail|Planter|FloorDecal|Road_|Street_|Sidewalk|Tree_|Fence', re.I)
    starts = np.array([0] + [p[0]*3 for p in data['parts']], dtype=np.int64)
    if starts[-1] != faces.size or (np.diff(starts) <= 0).any():
        raise ValueError('Unexpected collision part layout')
    use = np.fromiter((bool(include.search(p[4]) and not exclude.search(p[4]))
                       for p in data['parts']), bool, len(data['parts']))
    simple = np.fromiter((p[7] in ('BoxElems', 'ConvexElems') for p in data['parts']), bool, len(use))
    del data
    idx = faces.reshape(-1)
    # Find each component's actual vertical extent before projecting. Flat
    # floors are not a substitute for building massing in an alley survey.
    z = pos[idx, 1]
    height = np.maximum.reduceat(z, starts[:-1]) - np.minimum.reduceat(z, starts[:-1])
    del z
    selected = np.flatnonzero(use & (height >= 1.8))
    xy = np.rint(pos[:, (0, 2)] * scale - np.array([lo_x/cell, -hi_y/cell], np.float32)).astype(np.int32)
    print('Projecting', len(selected), 'collision parts', flush=True)
    for i in selected:
        points = xy[idx[starts[i]:starts[i+1]]]
        if simple[i]:
            cv2.fillConvexPoly(canvas, cv2.convexHull(points), 1)
        else:
            for tri in points.reshape(-1, 3, 2):
                cv2.fillConvexPoly(canvas, tri, 1)
    # Flat footprint with a thin plan outline. No camera, lighting or extrusion.
    mask = cv2.morphologyEx(canvas, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    mask += cv2.erode(mask, np.ones((3, 3), np.uint8))
    out.parent.mkdir(parents=True, exist_ok=True)
    image = Image.frombytes('P', (mask.shape[1], mask.shape[0]), mask.tobytes())
    image.putpalette([0, 0, 0, 164, 177, 184, 186, 198, 204])
    image.save(out, format='PNG', transparency=0, bits=2, optimize=True)
    payload = out.read_bytes()
    meta = dict(revision=index['mesh_revision'], source='FastGeo', parts=len(selected),
                box=[lo_x, lo_y, hi_x, hi_y], cell_cm=cell, sha256=hashlib.sha256(payload).hexdigest())
    out.with_suffix('.json').write_text(json.dumps(meta), encoding='utf-8')
    print(meta)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ground', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    project(args.ground, args.output)
