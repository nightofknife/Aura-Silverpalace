import csv
import json
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from export_pc_navigation import DESTINATION, RETOC, WORK, archive_path, compatible_toc, guid, run_reader, stage_payload, windows_path
from iostore import read_index


report_path = DESTINATION / 'extraction-report.json'
report = json.loads(report_path.read_text(encoding='utf-8'))
with zipfile.ZipFile(sys.argv[1]) as bundle:
    keys = {k.lower(): bytes.fromhex(v.removeprefix('0x')) for k, v in json.loads(bundle.read('keys-by-guid.json')).items()}

remaining = []
installed = []
for error in report['unavailable_files']:
    archive = archive_path(error['archive'])
    toc = archive.read_bytes()
    key = keys.get(guid(toc)) if toc[80] & 2 else None
    if toc[80] & 2 and key is None:
        remaining.append(error)
        continue
    records = {name: (chunk, size) for name, chunk, size in read_index(toc, key)}
    chunk, size = records.get(error['asset'], ('', 0))
    if not size:
        remaining.append(error)
        continue
    with tempfile.TemporaryDirectory(dir=WORK, prefix='pc-nav-retry-') as directory:
        staged = Path(directory) / archive.name
        staged.write_bytes(compatible_toc(bytearray(toc)))
        stage_payload(archive, staged)
        result = run_reader(RETOC, key, ('get', staged, chunk))
        if not result.returncode and len(result.stdout) == size:
            dest = Path(windows_path(DESTINATION / PurePosixPath(error['asset'])))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(result.stdout)
            installed.append((error['asset'], error['archive'], size, error['role'], 'verified'))
            report['verified_by_role'][error['role']] += 1
            report['verified_bytes'] += size
        else:
            failure = result.stderr.decode('utf-8', errors='replace')
            if key:
                failure = failure.replace(key.hex(), '[redacted]')
            if failure:
                error['reader_reason'] = failure.splitlines()[0][:250]
            remaining.append(error)

if installed:
    with (DESTINATION / 'asset-index.csv').open('a', encoding='utf-8-sig', newline='') as index:
        csv.writer(index).writerows(installed)
report['unavailable_files'] = remaining
report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
print('Recovered', len(installed), 'unavailable', len(remaining), flush=True)
for error in remaining:
    print(error, flush=True)
