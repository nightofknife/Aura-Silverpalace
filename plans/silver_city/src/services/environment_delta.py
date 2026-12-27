"""Lossless local distribution of PC collision observations.

Publish the complete template table before the first packet of each revision.
A late subscriber needs only the latest matching pair, never earlier packets.
The source still samples every collider each tick. This codec operates after
the bridge and cannot recover geometry missing from a truncated observation.
"""

from __future__ import annotations

from dataclasses import dataclass
from secrets import randbits
from struct import Struct
from zlib import crc32

from .environment_query import MAX_REPLY_BUDGET
from .environment_scene import SceneError

_HEADER = Struct("<4sQQI")  # format, publisher, table revision, checksum
_MAX_BLOCK = 64 * 1024
_MAX_TEXT = MAX_REPLY_BUDGET + 600
_MAX_ENTRIES = 4096
_DYNAMIC = b"ECD1"
_TABLE = b"ECT1"


@dataclass(frozen=True, slots=True)
class SceneDelta:
    packet: bytes
    templates: bytes
    revision: int

    def decode(self) -> str:
        return decode_delta(self.packet, self.templates)


def _parts(line):
    # The full type row is compared every frame, including collision mode and
    # responses. Never infer it from the mesh name, actor ID or the last frame.
    if line.startswith(b"T|"):
        return b"", line
    if line.startswith(b"C|"):
        base, _, shape = line.rpartition(b"|")
        if (shape.startswith((b"V,", b"B,", b"C,", b"S,", b"G,"))
                and b";P," not in shape and len(shape) > 4):
            return base + b"|", shape
    # World bounds, every articulated part, transforms, motion, intentions and
    # completeness evidence always travel inside this tick's own packet.
    return line, b""


class SceneDeltaEncoder:
    """One writer per observation stream. Use a stable immutable session key."""

    def __init__(self, *, max_template_bytes: int = _MAX_BLOCK):
        if type(max_template_bytes) is not int or not 256 <= max_template_bytes <= _MAX_BLOCK:
            raise ValueError("Expected a template table of 256 to 65536 bytes.")
        self._limit = max_template_bytes
        self._publisher = randbits(64)
        self._revision = 0
        self.reset()

    def reset(self):
        self._scope = None
        self._entries = {}
        self._templates = b""

    def _update(self, parts):
        additions = dict.fromkeys(value for _, value in parts if value and value not in self._entries)
        if self._templates and not additions:
            return
        size = len(self._templates) or _HEADER.size
        if (size + sum(1 + len(v) for v in additions) > self._limit
                or len(self._entries) + len(additions) > _MAX_ENTRIES):
            # Retire obsolete templates together. If even this frame exceeds a
            # small configured limit, leave the excess descriptors inline.
            additions = dict.fromkeys(value for _, value in parts if value)
            size = _HEADER.size
            self._entries.clear()
        for value in additions:
            if len(self._entries) == _MAX_ENTRIES:
                break
            if size + len(value) + 1 <= self._limit:
                self._entries[value] = b"~%03x" % len(self._entries)
                size += len(value) + 1
        table = b"\n".join(self._entries)
        if self._templates and self._templates[_HEADER.size:] == table:
            return
        self._revision += 1
        self._templates = _HEADER.pack(_TABLE, self._publisher, self._revision, crc32(table)) + table

    def encode(self, payload: str, *, session) -> SceneDelta:
        """Encode an already validated scene, using its exact ASCII wire text."""
        if (session is None or not isinstance(payload, str) or len(payload) > _MAX_TEXT
                or not payload.isascii() or "~" in payload):
            raise SceneError("invalid_delta_source")
        raw = payload.encode("ascii")
        lines = raw.split(b"\n")
        header = lines[0].split(b"|")
        if len(header) < 16 or b"\nZ|" not in raw:
            raise SceneError("invalid_delta_source")
        scope = (session, header[0], header[1], header[3], *header[8:15], *header[16:])
        if scope != self._scope:
            self.reset()
            self._scope = scope
        parts = [_parts(line) for line in lines]
        self._update(parts)
        body = b"\n".join(base + self._entries.get(value, value) for base, value in parts)
        packet = _HEADER.pack(_DYNAMIC, self._publisher, self._revision, crc32(raw)) + body
        return SceneDelta(packet, self._templates, self._revision)


def _read_header(block, magic):
    if type(block) is not bytes or not _HEADER.size <= len(block) <= _MAX_BLOCK:
        raise SceneError("invalid_delta_size")
    kind, publisher, revision, check = _HEADER.unpack_from(block)
    if kind != magic or not revision:
        raise SceneError("invalid_delta_header")
    return (publisher, revision), check, block[_HEADER.size:]


def decode_delta(packet: bytes, templates: bytes, *, expected_revision=None) -> str:
    """Restore exact source text. Use decode_scene to validate semantic scope."""
    identity, checksum, body = _read_header(packet, _DYNAMIC)
    version, table_check, table = _read_header(templates, _TABLE)
    if version != identity or (expected_revision is not None and version[1] != expected_revision):
        raise SceneError("delta_revision_mismatch")
    if (crc32(table) != table_check or not table.isascii() or b"~" in table
            or table.count(b"\n") >= _MAX_ENTRIES or len(body) > _MAX_TEXT):
        raise SceneError("invalid_delta_table")
    entries = table.split(b"\n") if table else []
    result = bytearray()
    for number, line in enumerate(body.split(b"\n")):
        if number:
            result.append(10)
        if b"~" in line:
            prefix, _, token = line.partition(b"~")
            if len(token) != 3 or not all(c in b"0123456789abcdef" for c in token):
                raise SceneError("bad_delta_reference")
            index = int(token, 16)
            if index >= len(entries):
                raise SceneError("bad_delta_reference")
            result.extend(prefix)
            result.extend(entries[index])
        else:
            result.extend(line)
        if len(result) > _MAX_TEXT:
            raise SceneError("oversized_delta")
    if not result.isascii() or crc32(result) != checksum:
        raise SceneError("damaged_delta")
    return result.decode("ascii")
