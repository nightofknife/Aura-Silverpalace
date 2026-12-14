import math
import struct
from dataclasses import dataclass


@dataclass
class Property:
    name: str
    nodes: tuple
    flags: int
    data: bytes

    @property
    def kind(self):
        return self.nodes[0]


def fname(data, offset, names):
    index, number = struct.unpack_from('<II', data, offset)
    if index >= len(names) or number >= 10**9:
        raise ValueError('property name outside local name map')
    return names[index] + (f'_{number - 1}' if number else '')


def tagged(data, names, start=0):
    position = start
    props = {}
    while position + 8 <= len(data):
        name = fname(data, position, names)
        position += 8
        if name == 'None':
            return props, position
        remaining = 1
        types = []
        while remaining:
            types.append(fname(data, position, names))
            arity, = struct.unpack_from('<i', data, position + 8)
            position += 12
            if not 0 <= arity <= 32 or len(types) >= 64:
                raise ValueError('invalid property type tree')
            remaining += arity - 1
        size, flags = struct.unpack_from('<iB', data, position)
        position += 5
        if flags & 1:
            index, = struct.unpack_from('<i', data, position)
            position += 4
            if index:
                name = f'{name}[{index}]'
        if flags & 2:
            position += 16
        if flags & 4:
            extension, = struct.unpack_from('<B', data, position)
            position += 1 + (5 if extension & 2 else 0)
        end = position + size
        if size < 0 or end > len(data):
            raise ValueError('property exceeds export size')
        props[name] = Property(name, tuple(types), flags, bytes(data[position:end]))
        position = end
    raise ValueError('missing None sentinel')


def from_object(payload, names):
    for offset in (1, 0):
        try:
            props, end = tagged(payload, names, offset)
            return props, end
        except (ValueError, struct.error):
            continue
    raise ValueError('invalid UObject property stream')


def struct_array(prop, names):
    count, = struct.unpack_from('<i', prop.data)
    if not 0 <= count <= 100_000:
        raise ValueError('invalid struct array count')
    if count == 0:
        return []
    for start in (4, 5):
        cursor = start
        result = []
        try:
            for _ in range(count):
                row, cursor = tagged(prop.data, names, cursor)
                result.append(row)
            if cursor == len(prop.data):
                return result
        except (ValueError, struct.error):
            continue
    raise ValueError('struct array does not end at expected offset')


def vector(data, count=3):
    if len(data) not in (count * 4, count * 8):
        raise ValueError('incompatible vector width')
    values = struct.unpack('<' + ('d' if len(data) == count * 8 else 'f') * count, data)
    if not all(math.isfinite(value) for value in values):
        raise ValueError('nonfinite coordinates')
    return values


def basic(prop, names):
    b = prop.data
    if prop.kind == 'BoolProperty':
        return bool(prop.flags & 16)
    if prop.kind == 'FloatProperty':
        return struct.unpack('<f', b)[0]
    if prop.kind == 'DoubleProperty':
        return struct.unpack('<d', b)[0]
    types = {'IntProperty': 'i', 'UInt32Property': 'I', 'Int64Property': 'q', 'UInt64Property': 'Q',
             'ObjectProperty': 'i', 'ByteProperty': 'B', 'Int16Property': 'h', 'UInt16Property': 'H'}
    if prop.kind in types and len(b) == struct.calcsize(types[prop.kind]):
        return struct.unpack('<' + types[prop.kind], b)[0]
    if prop.kind in ('NameProperty', 'EnumProperty') and len(b) == 8:
        return fname(b, 0, names)
    if prop.kind == 'StructProperty' and len(prop.nodes) >= 2:
        if prop.nodes[1] in ('Vector', 'Vector3f', 'Vector3d', 'Rotator'):
            return vector(b)
        if prop.nodes[1] in ('Quat', 'Quat4f', 'Quat4d'):
            return vector(b, 4)
        if prop.nodes[1] == 'Vector2D':
            return vector(b, 2)
    return None
