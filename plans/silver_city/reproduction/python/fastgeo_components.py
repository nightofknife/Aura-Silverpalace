"""SP_OW_Main FastGeo placement records (PC builds 1.0.0.25 and 1.0.0.28).

Dimensions and matrices in this module stay in Unreal XYZ centimetres.
The local bounds of an instanced component describe the union, not an asset.
"""
from dataclasses import dataclass
import math
import re
import struct

import numpy as np

from export_collision import field, matrix, pawn_exclusion, tags


# Offsets in the checked PC layout. A variable array of primitive data floats
# separates the paired transform/bounds records from the tagged body instance.
BODY_OFFSET = 346
NAME_OFFSET = 286
INSTANCE_OFFSET = 104  # from the mesh index, after material overrides
ARRAY_MARKER = struct.pack('<f', .1)
BOUNDS_TOLERANCE_CM = .1


@dataclass
class Component:
    start: int
    mesh_index: int
    profile: str | None
    exclusion: str | None
    world: np.ndarray
    local_bounds: tuple
    instances: np.ndarray | None

    @property
    def quantity(self):
        return 1 if self.instances is None else len(self.instances)

    def matches(self, asset_bounds):
        """Check both corners of the component box before applying any pose."""
        center = np.asarray(asset_bounds[:3])
        half = np.asarray(asset_bounds[3:6])
        if self.instances is None:
            low, high = center - half, center + half
        else:
            transforms = self.instances[:, :3, :3]
            centers = transforms @ center + self.instances[:, :3, 3]
            sizes = np.abs(transforms) @ half
            low = (centers - sizes).min(axis=0)
            high = (centers + sizes).max(axis=0)
        origin = np.asarray(self.local_bounds[:3])
        extent = np.asarray(self.local_bounds[3:6])
        return (np.max(np.abs(low - (origin - extent))) <= BOUNDS_TOLERANCE_CM
                and np.max(np.abs(high - (origin + extent))) <= BOUNDS_TOLERANCE_CM)

    def poses(self):
        return self.world[None, :, :] if self.instances is None else self.world @ self.instances


def component_header(tail, body):
    """Find a validated FTransform, local bounds and world bounds before a body."""
    for count in range(129):
        start = body - BODY_OFFSET - 4 * count
        if start < 12:
            break
        if struct.unpack_from('<I', tail, start + 280)[0] != count:
            continue
        transform = struct.unpack_from('<10d', tail, start)
        if not all(math.isfinite(x) for x in transform) or abs(sum(x*x for x in transform[:4]) - 1) > 1e-5:
            continue
        if not all(1e-5 <= abs(x) <= 200 for x in transform[7:]) or max(map(abs, transform[4:7])) > 2e6:
            continue
        bounds = struct.unpack_from('<14d', tail, start + 160)
        if not all(math.isfinite(x) for x in bounds):
            continue
        world = matrix((transform[:4], transform[4:7], transform[7:]))
        center = world[:3, :3] @ bounds[:3] + world[:3, 3]
        extent = np.abs(world[:3, :3]) @ np.abs(bounds[3:6])
        if (np.max(np.abs(center - bounds[7:10])) <= BOUNDS_TOLERANCE_CM
                and np.max(np.abs(extent - bounds[10:13])) <= BOUNDS_TOLERANCE_CM):
            return start, world, bounds[:7]
    return None


def _string(tail, off, limit):
    length, = struct.unpack_from('<i', tail, off)
    if not 0 < abs(length) <= 4096:
        raise ValueError('invalid component name length')
    end = off + 4 + (length if length > 0 else -2 * length)
    if end > limit or tail[end-1] != 0:
        raise ValueError('truncated component name')
    return tail[off+4:end].decode('utf-8' if length > 0 else 'utf-16-le').removesuffix('\0'), end


def instance_array(tail, offset, limit):
    """Read one counted FMatrix array. Do not borrow an adjacent component."""
    if offset + 8 > limit or tail[offset-12:offset-8] != ARRAY_MARKER:
        raise ValueError('missing instance array')
    width, count = struct.unpack_from('<II', tail, offset)
    if width != 128 or not 1 <= count <= 800_000 or offset + 8 + width * count > limit:
        raise ValueError('invalid instance array length')
    rows = np.frombuffer(tail, dtype='<f8', count=16*count, offset=offset+8).reshape(-1, 4, 4)
    if (not np.isfinite(rows).all() or np.max(np.abs(rows)) > 1e9
            or np.max(np.abs(rows[:, :, 3] - (0, 0, 0, 1))) > 1e-5):
        raise ValueError('invalid instance transform')
    return rows.transpose(0, 2, 1)


def read_component(tail, names, body, header, limit):
    start, world, bounds = header
    props, end = tags.tagged(tail, names, body)
    profile = field(props, 'CollisionProfileName', names)
    exclusion = pawn_exclusion(props, names, profile, require_enabled=True)
    label, offset = _string(tail, end + NAME_OFFSET, limit)
    _, offset = _string(tail, offset, limit)  # owning actor
    # TArray of material indices, then the actual index in the Assets property.
    materials, = struct.unpack_from('<I', tail, offset)
    offset += 4 + 4 * materials
    if offset + 4 > limit:
        raise ValueError('invalid material overrides')
    index, = struct.unpack_from('<i', tail, offset)
    if label.startswith('Instance_'):
        instances = instance_array(tail, offset + INSTANCE_OFFSET, limit)
    elif label.startswith(('Static_', 'Duplicated_')):
        instances = None
    else:
        raise ValueError('unrecognized component kind')
    return Component(start, index, profile, exclusion, world, bounds, instances)


def read_components(tail, names, counts):
    """Partition before decoding variable arrays, including non-blocking records."""
    if 'CollisionEnabled' not in names or 'ByteProperty' not in names:
        return
    marker = struct.pack('<IIII', names.index('CollisionEnabled'), 0, names.index('ByteProperty'), 0)
    records = []
    for match in re.finditer(re.escape(marker), tail):
        body = match.start()
        header = component_header(tail, body)
        if header is None:
            counts['unverified_header_markers'] += 1
            continue
        records.append((body, header))
    for i, (body, header) in enumerate(records):
        limit = records[i+1][1][0] if i+1 < len(records) else len(tail)
        try:
            yield read_component(tail, names, body, header, limit)
        except (ValueError, struct.error, OverflowError, IndexError):
            counts['unsupported_component_layout'] += 1
