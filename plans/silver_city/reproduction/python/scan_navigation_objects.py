import os
import re
import struct
from pathlib import Path


ROOT = Path(os.environ["GRAYBOX_ASSET_ROOT"]).resolve()
EXPORT = struct.Struct('<QQIIQQQQQIB3x')
SCRIPT_ENTRY = re.compile(r'^(.*):\n  global_index:\s+Some\((\d+)\)\n  outer_index:\s+(?:Some\((\d+)\)|None)$', re.M)


def script_classes():
    path = Path(os.environ['GRAYBOX_WORK']) / 'script-objects.txt'
    text = path.read_text(encoding='utf-8-sig')
    return {int(number): (name, int(outer) if outer else None) for name, number, outer in SCRIPT_ENTRY.findall(text)}


def class_path(index, exports, script):
    if index in script:
        name, outer = script[index]
        parent = script.get(outer)
        return parent[0] + '.' + name if parent else name
    if index < len(exports):
        return exports[index]['name']
    return f'index:{index:016x}'


def name_batch(archive, offset, limit):
    count, size = struct.unpack_from('<II', archive, offset)
    strings = offset + 16 + 10 * count
    if count == 0 or strings + size > limit:
        raise ValueError('invalid name batch size')
    names = []
    pos = strings
    for n in range(count):
        flag, tail = struct.unpack_from('BB', archive, offset + 16 + 8 * count + 2 * n)
        wide = bool(flag & 128)
        length = ((flag & 127) * 256 + tail) * (2 if wide else 1)
        if pos + length > strings + size:
            raise ValueError('name outside batch')
        names.append(archive[pos:pos + length].decode('utf-16-le' if wide else 'utf-8'))
        pos += length
    if pos != strings + size:
        raise ValueError('name batch size mismatch')
    return names, pos


def load_names(archive, limit):
    versioning, = struct.unpack_from('<I', archive)
    start = 52
    if versioning:
        count, = struct.unpack_from('<i', archive, start + 16)
        if not 0 <= count <= 1000:
            raise ValueError('custom version count')
        start += 20 + 20 * count
    for offset in (start, start + 8):
        try:
            return name_batch(archive, offset, limit)[0]
        except (ValueError, struct.error, UnicodeError):
            continue
    raise ValueError('name map did not validate')


def load_exports(archive):
    header_size = struct.unpack_from('<I', archive, 4)[0]
    names_limit, imports, export_map, export_bundles = struct.unpack_from('<4I', archive, 24)
    if not 52 <= names_limit <= imports <= export_map <= export_bundles <= header_size <= len(archive):
        raise ValueError('offset order')
    if (export_bundles - export_map) % EXPORT.size:
        raise ValueError('export alignment')
    names = load_names(archive, names_limit)
    results = []
    for offset in range(export_map, export_bundles, EXPORT.size):
        local, size, name, number, outer, kind, parent, template, public, flags, filters = EXPORT.unpack_from(archive, offset)
        if name >= len(names) or header_size + local + size > len(archive):
            raise ValueError('export offset or name index')
        results.append({'name': names[name] + (f'_{number - 1}' if number else ''), 'outer': outer,
                        'offset': header_size + local, 'size': size, 'class_index': kind,
                        'template': template, 'public': public, 'flags': flags})
    return names, results


def win_path(path):
    return '\\\\?\\' + str(Path(path).resolve())
