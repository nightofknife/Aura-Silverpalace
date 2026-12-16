import collections
import csv
import json
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from export_pc_navigation import DESTINATION, extract_archive, inventory
from mesh_mounts import dependency_asset


nav = Path(os.environ.get('GRAYBOX_NAV_SOURCE', DESTINATION / 'navigation'))
analysis_path = nav / 'fastgeo-main/unresolved-shapes.json'
analysis = json.loads(analysis_path.read_text(encoding='utf-8'))
wanted = {asset for package in analysis['external_packages'] if (asset := dependency_asset(package))}
regular = Path(os.environ['GRAYBOX_WORK']) / 'regular-mesh-packages.json'
if regular.is_file():
    wanted.update(asset for package in json.loads(regular.read_text(encoding='utf-8'))
                  if (asset := dependency_asset(package, explicit_mesh=True)))
index_path = DESTINATION / 'asset-index.csv'
with index_path.open(encoding='utf-8-sig', newline='') as stream:
    existing = {row['asset'].casefold() for row in csv.DictReader(stream)}
wanted.difference_update(existing)

with zipfile.ZipFile(sys.argv[1]) as bundle:
    keys = {k.lower(): bytes.fromhex(v.removeprefix('0x')) for k, v in json.loads(bundle.read('keys-by-guid.json')).items()}
    manifest = json.loads(bundle.read('keys-full-manifest.json'))['entries']


def classify_dependency(asset):
    return 'static_mesh' if asset.as_posix().casefold() in wanted else None


records, rejected = inventory(keys, {row['utoc_rel']: row['category'] for row in manifest if row['utoc_rel']}, classify_dependency)
groups = collections.defaultdict(list)
for row in records:
    if not row[4]:
        groups[row[0]].append(row)
print('Referenced PC static meshes', len(wanted), 'resolved in the mounted indexes', sum(map(len, groups.values())),
      'bytes', sum(row[2] for values in groups.values() for row in values), flush=True)
verified, unavailable = [], []
with ThreadPoolExecutor(max_workers=3) as workers:
    jobs = [workers.submit(extract_archive, archive, rows, keys) for archive, rows in groups.items()]
    for job in jobs:
        files, errors = job.result()
        verified.extend(files)
        unavailable.extend(errors)

added = [row for row in verified if row[1].as_posix().casefold() not in existing]
with index_path.open('a', encoding='utf-8-sig', newline='') as stream:
    writer = csv.writer(stream)
    for archive, asset, size, role, _, _ in added:
        writer.writerow((asset.as_posix(), archive, size, role, 'verified'))
report_path = nav / 'collision-dependencies.json'
report = {'requested': len(wanted), 'added': len(added), 'bytes': sum(row[2] for row in added),
          'unavailable': unavailable, 'unreadable_indexes': rejected,
          'not_available': sorted(wanted - {row[1].as_posix().casefold() for row in verified})}
report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
print('Verified additional PC meshes', len(added), 'unavailable', len(report['not_available']), flush=True)
