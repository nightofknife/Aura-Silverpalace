import collections
import csv
import json
import mmap
import os
import re
import shutil
import struct
import sys
from pathlib import Path


from scan_navigation_objects import class_path, load_exports, script_classes, win_path


assets = Path(os.environ['GRAYBOX_ASSET_ROOT'])
work = Path(os.environ['GRAYBOX_WORK'])
with (assets / 'asset-index.csv').open(encoding='utf-8-sig', newline='') as stream:
    manifest = list(csv.DictReader(stream))

if sys.argv[1] == 'movement':
    logic = work / 'logic'
    logic.mkdir(exist_ok=True)
    selected = re.compile(r'DT_(?:DuctInstanceTable|ElevatorConfig|CableCarRouteInfo|TramRouteInfo|SpecialMoveSetup_100\d+)\.uasset$', re.I)
    sources = {}
    for row in manifest:
        relative = row['asset']
        name = Path(relative).name
        if row['state'] != 'verified' or not selected.fullmatch(name):
            continue
        source = assets / relative
        target = logic / name
        if name in sources and sources[name]['asset'] != relative:
            raise ValueError(f'Multiple selected versions of {name}')
        if source != target and not (target.exists() and os.path.samefile(source, target)):
            shutil.copyfile(source, target)
        sources[name] = {'asset': relative, 'archive': row['archive']}
    (logic / 'sources.json').write_text(json.dumps(sources, indent=2), encoding='utf-8')
    assert len(sources) >= 18
    print('PC movement tables', len(sources), flush=True)
else:
    from export_collision import field, import_names, pawn_exclusion, resolve_object, substruct, tags

    script = script_classes()
    assert any(name == 'SPFastGeoContainer' for name, _ in script.values())
    found = collections.defaultdict(list)
    mesh_packages = set()
    errors = []
    scanned = 0
    for row in manifest:
        relative = row['asset']
        if row['state'] != 'verified' or row['role'] != 'map' or not relative.lower().endswith('.umap'):
            continue
        try:
            with open(win_path(assets / relative), 'rb') as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as archive:
                names, objects = load_exports(archive)
                imports = import_names(archive)
                package = tags.fname(archive, 8, names).casefold()
                scanned += 1
                for item in objects:
                    kind = class_path(item['class_index'], objects, script).rsplit('.', 1)[-1]
                    if kind == 'SPFastGeoContainer':
                        found[kind].append((item['size'], relative, item['name'], item['offset']))
                    if not item['size'] or not kind.endswith('Component') or 'StaticMesh' not in names:
                        continue
                    try:
                        pos = item['offset']
                        props, _ = tags.from_object(archive[pos:pos + item['size']], names)
                        key = field(props, 'StaticMesh', names, 0)
                        if key >= 0:
                            continue
                        body = substruct(props['BodyInstance'], names) if 'BodyInstance' in props else {}
                        if pawn_exclusion(body, names, field(body, 'CollisionProfileName', names)):
                            continue
                        ref = resolve_object(key, archive, imports, package, objects)
                        if ref:
                            mesh_packages.add(ref[0])
                    except (ValueError, struct.error, OverflowError, IndexError) as error:
                        errors.append({'asset': relative, 'component': item['name'], 'reason': str(error)})
        except (OSError, ValueError, struct.error, UnicodeError) as error:
            errors.append({'asset': relative, 'reason': str(error)})
    assert found['SPFastGeoContainer'], 'No PC FastGeo exports found'
    (work / 'fastgeo-export-index.json').write_text(json.dumps(found, ensure_ascii=False), encoding='utf-8')
    (work / 'regular-mesh-packages.json').write_text(json.dumps(sorted(mesh_packages)), encoding='utf-8')
    (work / 'map-scan-report.json').write_text(json.dumps({'maps_scanned': scanned, 'errors': errors}, indent=2), encoding='utf-8')
    print('PC map packages', scanned, 'FastGeo containers', len(found['SPFastGeoContainer']), 'scan failures', len(errors), flush=True)
