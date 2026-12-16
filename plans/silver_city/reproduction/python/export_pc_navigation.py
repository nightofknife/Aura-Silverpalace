import argparse
import collections
import csv
import errno
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path, PurePosixPath

from iostore import mounted_files, unpack_directory
from mesh_mounts import asset_package
from pak_compat import compatible_pak_copy


WORK = Path(os.environ['GRAYBOX_WORK']).resolve()
CLIENT = Path(os.environ['GRAYBOX_GAME_ROOT']).resolve()
DESTINATION = Path(os.environ['GRAYBOX_ASSET_ROOT']).resolve()
RETOC = Path(os.environ['GRAYBOX_RETOC']).resolve()
REPAK = Path(os.environ['GRAYBOX_REPAK']).resolve()
CONTENT = PurePosixPath('SilverPalace/Content')
LOGIC = re.compile(r'/((DT_(SpecialMoveSetup_100\d+|DuctInstanceTable|ElevatorConfig|TramRouteInfo|CableCarRouteInfo)\.uasset)|([^/]*spline[^/]*\.uasset)|(p_(ductinstanceobject|teleportpointtemplatetable)\.data))$', re.I)
SUPPORTED_EXTENSIONS = {'.umap', '.uasset', '.ubulk', '.uexp', '.uptnl', '.data', '.json'}


def windows_path(path):
    absolute = os.path.abspath(path)
    if os.name != 'nt' or absolute.startswith('\\\\?\\'):
        return absolute
    if absolute.startswith('\\\\'):
        return '\\\\?\\UNC\\' + absolute[2:]
    return '\\\\?\\' + absolute


def archive_path(relative):
    path = PurePosixPath(relative.replace('\\', '/'))
    if not path.is_relative_to('SilverPalace') or any(part == '..' or ':' in part for part in path.parts):
        raise ValueError(f'Invalid client archive path: {relative}')
    return CLIENT / path


def stage_payload(source, destination):
    for payload in [source.with_suffix('.ucas'), *source.parent.glob(f'{source.stem}_s*.ucas')]:
        staged = destination.parent / payload.name
        try:
            os.link(windows_path(payload), windows_path(staged))
        except OSError:
            shutil.copyfile(windows_path(payload), windows_path(staged))


def install_asset(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, target)
    except OSError as error:
        if error.errno != errno.EXDEV and getattr(error, 'winerror', None) != 17:
            raise
        with tempfile.TemporaryDirectory(dir=target.parent, prefix='asset-') as scratch:
            staged = Path(scratch) / target.name
            shutil.copyfile(source, staged)
            os.replace(staged, target)


def classify(asset):
    lower = asset.as_posix().lower()
    if asset.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return None
    if lower.startswith('silverpalace/content/maps/wp/sp_ow_main/') or lower.endswith('/maps/wp/sp_ow_main.umap'):
        return 'map'
    if lower in {
        'silverpalace/content/logicres/configs/data/dt_destructableobjecttemplatetable.uasset',
        'silverpalace/content/tabledata/binary/client/c_doinstancesheetname.data',
        'silverpalace/content/tabledata/binary/client/c_dogroupsheet.data',
    }:
        return 'destructible'
    if lower.startswith(('silverpalace/content/scenemanagement/static/100/',
                         'silverpalace/content/scenemanagement/staticmobile/100/',
                         'silverpalace/content/scenemanagement/visibility/pvs/100/')):
        return 'scene_logic'
    if LOGIC.search(lower) or ('/splineda/' in lower and '/developgame/' in lower):
        return 'movement'
    if ('/artres/envres/openworld/' in lower or '/artres/envres/genericasset/' in lower) and asset.name.lower().startswith('sm_'):
        return 'static_mesh'
    return None


def priority(relative):
    component = PurePosixPath(relative).parent.name
    version = re.search(r'1\.0\.0\.(\d+)', component)
    patch = re.search(r'_(\d+)_P\.(?:utoc|pak)$', relative)
    return int(version.group(1)) if version else 0, int(patch.group(1)) if patch else 0, component.casefold(), relative.casefold()


def guid(header):
    return ''.join(f'{part:08x}' for part in struct.unpack_from('<4I', header, 64))


def archive_items(toc, key, classify_asset=classify):
    directory, _, count, length_offset = unpack_directory(toc, key)
    mount_len, = struct.unpack_from('<i', directory, 0)
    if mount_len == 2 and len(directory) >= 34:
        directory_count, = struct.unpack_from('<I', directory, 6)
        if directory_count == 1 and struct.unpack_from('<II', directory, 26) == (0, 0):
            # A root-only index can accompany a container header with no named assets.
            return
    if not 4 < mount_len < 500 or not directory[4:7] == b'../':
        raise ValueError('invalid mount path')
    mount = PurePosixPath(directory[4:3 + mount_len].decode().removeprefix('../../../'))
    tail = len(toc) - count * 33
    for name, index in mounted_files(directory):
        asset = PurePosixPath(name.replace('\\', '/'))
        if index >= count or any(p == '..' or ':' in p for p in asset.parts):
            continue
        if not asset.is_relative_to(CONTENT) and not asset_package(asset.as_posix()):
            continue
        role = classify_asset(asset)
        if role is None:
            continue
        offset = length_offset + 10 * index + 5
        size = int.from_bytes(toc[offset:offset+5], 'big')
        deleted = toc[16] == 7 and size == 0 and toc[tail + index * 33 + 32] & 4
        if size or deleted:
            yield asset, size, role, bool(deleted), mount


def inventory(keys, records, classify_asset=classify):
    relevant = {'map_world', 'base_table_script', 'artres', 'other'}
    effective = {}
    rejected = []
    for relative, category in sorted(records.items(), key=lambda pair: priority(pair[0])):
        path = archive_path(relative)
        if category not in relevant or not path.is_file() or not path.with_suffix('.ucas').is_file():
            continue
        toc = path.read_bytes()
        if toc[:16] != b'-==--==--==--==-' or not struct.unpack_from('<I', toc, 48)[0]:
            continue
        key = keys.get(guid(toc)) if toc[80] & 2 else None
        if toc[80] & 2 and key is None:
            rejected.append({'archive': relative, 'reason': 'no matching GUID'})
            continue
        try:
            parsed = list(archive_items(toc, key, classify_asset))
        except (struct.error, IndexError, RecursionError, ValueError) as error:
            rejected.append({'archive': relative, 'reason': str(error)})
            continue
        for asset, size, role, deleted, mount in parsed:
            identity = asset.as_posix().casefold()
            effective[identity] = (relative, asset, size, role, deleted, mount)
    return list(effective.values()), rejected


def compatible_toc(data):
    if data[80] & 4 and data[80] & 2:
        raise ValueError('signed encrypted container requires a GUID-aware reader')
    if data[80] & 2:
        data[64:80] = bytes(16)
    if data[16] != 7 or data[80] & 4:
        return data
    u32 = lambda offset: struct.unpack_from('<I', data, offset)[0]
    count = u32(24)
    start = u32(20) + 22*count + 4*(u32(84)+u32(96)) + u32(28)*u32(32) + u32(36)*u32(40) + u32(48)
    if len(data) - start != 33*count:
        raise ValueError('unrecognized TOC metadata layout')
    lengths = u32(20) + 12*count
    for index, flag in enumerate(data[start + 32::33]):
        offset = lengths + index*10 + 5
        if flag & 4 and not any(data[offset:offset+5]):
            data[start + index*33 + 32] = flag & 3
        elif flag & ~3:
            raise ValueError('unsupported metadata flag on nonempty chunk')
    return data


def run_reader(exe, key, args):
    options = ['-a', key.hex()] if key else []
    return subprocess.run([str(exe), *options, *map(str, args)], cwd=exe.parent, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900, check=False,
                          env=dict(os.environ, RAYON_NUM_THREADS='2'))


def extract_archive(relative, rows, keys):
    path = archive_path(relative)
    toc = path.read_bytes()
    key = keys[guid(toc)] if toc[80] & 2 else None
    verified = []
    missing = []
    try:
        pending = []
        for row in rows:
            _, asset, size, _, _, _ = row
            target = Path(windows_path(DESTINATION / asset))
            if target.is_file() and target.stat().st_size == size:
                verified.append(row)
            else:
                pending.append(row)
        if not pending:
            return verified, missing
        with tempfile.TemporaryDirectory(dir=WORK, prefix='pc-nav-') as folder:
            stage = Path(folder)
            local_toc = stage / path.name
            local_toc.write_bytes(compatible_toc(bytearray(toc)))
            stage_payload(path, local_toc)
            output = stage / 'out'
            result = run_reader(RETOC, key, ('unpack', local_toc, windows_path(output)))
            for row in pending:
                _, asset, size, role, _, mount = row
                source = Path(windows_path(output / asset.relative_to(mount)))
                target = Path(windows_path(DESTINATION / asset))
                if source.is_file() and source.stat().st_size == size:
                    install_asset(source, target)
                    verified.append(row)
                else:
                    missing.append(dict(archive=relative, asset=asset.as_posix(), role=role, status='reader_error' if result.returncode else 'size_mismatch'))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        checked = {row[1] for row in verified}
        missing.extend(dict(archive=relative, asset=asset.as_posix(), role=role, status=type(error).__name__)
                       for _, asset, _, role, _, _ in rows if asset not in checked)
    return verified, missing


def index_pak(entry):
    relative = entry['pak_rel']
    path = archive_path(relative)
    key = bytes.fromhex(entry['key_hex'][2:]) if entry['pak_encrypted'] else None
    result = run_reader(REPAK, key, ('list', path))
    compatible = None
    if result.returncode and key:
        try:
            compatible = compatible_pak_copy(path, WORK / 'pak-index' / str(int(entry['id'])), key.hex())
            result = run_reader(REPAK, key, ('list', compatible))
        except (ValueError, OSError, struct.error):
            pass
    if result.returncode:
        return relative, key, None, compatible
    assets = []
    for name in result.stdout.decode('utf-8-sig').splitlines():
        asset = PurePosixPath(name.replace('\\', '/'))
        if not asset.is_relative_to(CONTENT) or any(p == '..' or ':' in p for p in asset.parts):
            continue
        if classify(asset) in {'movement', 'scene_logic', 'destructible'}:
            assets.append(asset)
    return relative, key, assets, compatible


def extract_pak(relative, key, assets, source_pak):
    installed = []
    warnings = []
    with tempfile.TemporaryDirectory(dir=WORK, prefix='pc-pak-nav-') as folder:
        include = {PurePosixPath(*asset.parts[:5]).as_posix() if classify(asset) == 'scene_logic' else asset.as_posix()
                   for asset in assets}
        output = Path(folder) / 'out'
        args = ['unpack', source_pak, '-o', windows_path(output), '-q']
        for prefix in sorted(include):
            args.extend(('-i', prefix))
        outcome = run_reader(REPAK, key, args)
        for asset in assets:
            source = Path(windows_path(output / asset))
            if asset.suffix.lower() == '.json' and (not source.is_file() or not source.stat().st_size):
                # A failed prefix unpack can still contain individually readable scene partitions.
                retry = run_reader(REPAK, key, ('get', source_pak, asset.as_posix()))
                if not retry.returncode and retry.stdout:
                    try:
                        json.loads(retry.stdout)
                    except (UnicodeError, ValueError):
                        pass
                    else:
                        source.parent.mkdir(parents=True, exist_ok=True)
                        source.write_bytes(retry.stdout)
            if not source.is_file() or not (size := source.stat().st_size):
                warnings.append({'archive': relative, 'asset': asset.as_posix(), 'status': 'read_failed' if outcome.returncode else 'no_output'})
                continue
            target = Path(windows_path(DESTINATION / 'pak-supplement' / asset))
            install_asset(source, target)
            installed.append((asset.as_posix(), relative, size, classify(asset)))
    return installed, warnings


def export_paks(items):
    entries = sorted((row for row in items if row['pak_rel'] and row['category'] in {'base_table_script', 'other'}
                      and archive_path(row['pak_rel']).is_file()), key=lambda row: priority(row['pak_rel']))
    lookup = {}
    rejected = []
    groups = collections.defaultdict(list)
    keys = {}
    compatibility_copies = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        for relative, key, assets, compatible in pool.map(index_pak, entries):
            if compatible:
                compatibility_copies[relative] = compatible
            if assets is None:
                rejected.append(relative)
                continue
            keys[relative] = key
            for asset in assets:
                lookup[asset.as_posix().casefold()] = (relative, asset)
        for relative, asset in lookup.values():
            groups[relative].append(asset)
        print('Pak navigation inputs', len(lookup), 'archives', len(groups), flush=True)
        verified = []
        missing = []
        try:
            for result in as_completed(pool.submit(extract_pak, relative, keys[relative], assets, compatibility_copies.get(relative) or archive_path(relative))
                                       for relative, assets in groups.items()):
                installed, warnings = result.result()
                verified.extend(installed)
                missing.extend(warnings)
        finally:
            for path in compatibility_copies.values():
                path.unlink(missing_ok=True)
    DESTINATION.mkdir(parents=True, exist_ok=True)
    with (DESTINATION / 'pak-navigation-index.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('asset', 'archive', 'bytes', 'role'))
        writer.writerows(sorted(verified))
    report = {'verified': len(verified), 'bytes': sum(row[2] for row in verified), 'missing': missing, 'unreadable_paks': rejected}
    (DESTINATION / 'pak-navigation-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Pak navigation verified', len(verified), 'missing', len(missing), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--index-only', action='store_true')
    parser.add_argument('--pak-only', action='store_true')
    args = parser.parse_args()
    with zipfile.ZipFile(args.bundle) as bundle:
        keys = {k.lower(): bytes.fromhex(v.removeprefix('0x')) for k,v in json.loads(bundle.read('keys-by-guid.json')).items()}
        items = json.loads(bundle.read('keys-full-manifest.json'))['entries']
    if args.pak_only:
        export_paks(items)
        return
    effective, rejected = inventory(keys, {row['utoc_rel']: row['category'] for row in items if row['utoc_rel']})
    summary = collections.defaultdict(collections.Counter)
    groups = collections.defaultdict(list)
    for row in effective:
        relative, asset, size, role, deleted, _ = row
        counts = summary[role]
        if deleted:
            counts['latest_removal_markers'] += 1
        else:
            counts['files'] += 1
            counts['bytes'] += size
            groups[relative].append(row)
    print('Planned', json.dumps(summary, sort_keys=True), 'archives', len(groups), flush=True)
    if args.index_only:
        return
    DESTINATION.mkdir(parents=True, exist_ok=True)
    finished = []
    errors = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(extract_archive, relative, rows, keys) for relative, rows in groups.items()]
        for index, job in enumerate(as_completed(jobs), 1):
            verified, missing = job.result()
            finished.extend(verified)
            errors.extend(missing)
            if index == len(jobs) or index % 8 == 0:
                print(f'Archives {index}/{len(jobs)}, verified files {len(finished)}, unavailable files {len(errors)}', flush=True)
    with (DESTINATION / 'asset-index.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('asset', 'archive', 'bytes', 'role', 'state'))
        for relative, asset, size, role, _, _ in sorted(finished, key=lambda row: row[1].as_posix().casefold()):
            writer.writerow((asset.as_posix(), relative, size, role, 'verified'))
        for relative, asset, _, role, deleted, _ in effective:
            if deleted:
                writer.writerow((asset.as_posix(), relative, 0, role, 'removed_in_update'))
    report = {'planned': summary, 'verified_by_role': collections.Counter(row[3] for row in finished),
              'verified_bytes': sum(row[2] for row in finished), 'unavailable_files': errors, 'unreadable_indexes': rejected}
    (DESTINATION / 'extraction-report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Verified by role', report['verified_by_role'], 'bytes', report['verified_bytes'], flush=True)


if __name__ == '__main__':
    main()
