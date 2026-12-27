"""Persistent read-only PC snapshot channel, independent of the game's pipe lifetime."""
from __future__ import annotations

from base64 import b64decode, b64encode
from collections.abc import Mapping
from dataclasses import asdict
import json
import math
from struct import Struct

from .environment_delta import SceneDeltaEncoder, decode_delta
from .environment_query import NearbyQuery
from .environment_scene import decode_scene
from .read_service import Identity, Observation, Snapshot, Timing, freeze, mutable
from .shared_snapshot import SharedPublisher, SharedReader

# Magic, topic number, flags, game PID/generation/birth time, map epoch, revision,
# publication clock, game clock, queue / acquisition / parse ms, template revision,
# metadata length and payload length. Outer slot carries sequence, sample time and CRC.
_HEADER = Struct("<4sHHIIQQQQdfffQII")
_MAGIC = b"SCR2"
_COMPLETE, _DELTA = 1, 2


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def _pack_value(value):
    if isinstance(value, bytes):
        return {"$bytes": b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        if all(type(k) is str and k not in ("$pairs", "$bytes") for k in value):
            return {k: _pack_value(v) for k, v in value.items()}
        return {"$pairs": [[_pack_value(k), _pack_value(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        return list(map(_pack_value, value))
    return value


def _object(pairs):
    if len(pairs) == 1 and pairs[0][0] == "$bytes":
        return b64decode(pairs[0][1], validate=True)
    if len(pairs) == 1 and pairs[0][0] == "$pairs":
        return {freeze(k): v for k, v in pairs[0][1]}
    return dict(pairs)


class Publisher:
    """One persistent mapping per topic. Rigid templates get their own slower stream."""
    def __init__(self, identity, name, spec, *, capacity):
        self.identity, self.name, self.spec = identity, name, spec
        self._data = SharedPublisher(capacity=capacity)
        self._templates = self._encoder = None
        self._table_revision = 0
        if name == "environment":
            self._templates = SharedPublisher()
            self._encoder = SceneDeltaEncoder()

    @property
    def descriptor(self):
        return dict(format=2, topic=self.name, number=self.spec.number, max_age_ms=self.spec.max_age_ms,
                    identity=asdict(self.identity), stream=self._data.descriptor,
                    templates=self._templates.descriptor if self._templates else None)

    def publish(self, frame):
        if frame.topic != self.name or frame.identity != self.identity:
            raise ValueError("Mismatched topic or session.")
        clock = frame.value.game_s
        flags = _COMPLETE if frame.complete else 0
        meta = dict(version=self.identity.client_version, map=frame.value.map_id, reason=frame.value.reason,
                    topic=self.name, max_age_ms=self.spec.max_age_ms)
        table_revision = 0
        if self._encoder and frame.value.wire is not None:
            text, query = frame.value.wire
            delta = self._encoder.encode(text, session=(frame.identity, frame.epoch))
            table_revision = delta.revision
            if table_revision != self._table_revision:
                if not self._templates.publish(delta.templates, seq=frame.seq, sampled_ns=frame.sampled_ns):
                    return False
                self._table_revision = table_revision
            scene = frame.data
            # Only derived fields are added. Reconstruct the geometry from this
            # frame and its immutable table, never a previous reader's motion.
            meta.update(query=mutable(query), motion=[mutable(c["motion"]) for c in scene["components"]],
                        vehicles=mutable(scene["vehicles"]), issues=mutable(scene["issues"]),
                        quality=scene["quality"], sample=mutable(scene["sample"]))
            payload = delta.packet
            flags |= _DELTA
        else:
            payload = _json(_pack_value(frame.data))
        metadata = _json(meta)
        t = frame.timing
        header = _HEADER.pack(_MAGIC, self.spec.number, flags, self.identity.pid, self.identity.generation,
                              self.identity.created_ns, frame.epoch, frame.revision, frame.published_ns,
                              -1 if clock is None else clock, t.queue_ms, t.acquire_ms, t.parse_ms,
                              table_revision, len(metadata), len(payload))
        return self._data.publish(header + metadata + payload, seq=frame.seq, sampled_ns=frame.sampled_ns)

    def invalidate(self):
        self._data.invalidate()

    def close(self):
        self._data.close()
        if self._templates:
            self._templates.close()


class SnapshotReader:
    """Attach once to a registered numeric topic. Receivers cannot issue bridge calls."""
    def __init__(self, descriptor):
        if descriptor["format"] != 2:
            raise ValueError("Unsupported snapshot format.")
        self.name = descriptor["topic"]
        self.identity = Identity(**descriptor["identity"])
        self._number = descriptor["number"]
        self._age = descriptor["max_age_ms"]
        self._data = SharedReader(descriptor["stream"])
        self._templates = SharedReader(descriptor["templates"]) if descriptor["templates"] else None
        self._table_revision, self._table = 0, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._data.close()
        if self._templates:
            self._templates.close()

    def latest(self, *, after_seq=0, max_age_ms=None, after_ns=0, require_complete=True):
        ttl = self._age if max_age_ms is None else min(self._age, max_age_ms)
        record = self._data.latest(after_seq=after_seq, max_age_ms=ttl)
        if record is None or record.sampled_ns <= after_ns or len(record.data) < _HEADER.size:
            return None
        try:
            frame = self._decode(record, require_complete)
        except (KeyError, ValueError, IndexError, TypeError, OverflowError, RecursionError):
            return None
        return frame if frame is not None and frame.age_ms <= ttl else None

    def _decode(self, record, require_complete):
        data = record.data
        (magic, number, flags, pid, generation, birth, epoch, rev, published, clock, queue, acquire,
         parse, table_rev, meta_size, payload_size) = _HEADER.unpack_from(data)
        end = _HEADER.size + meta_size
        if (magic != _MAGIC or number != self._number or flags & ~3 or end + payload_size != len(data)
                or (require_complete and not flags & _COMPLETE) or published < record.sampled_ns
                or not all(math.isfinite(n) for n in (clock, queue, acquire, parse))):
            return None
        meta = json.loads(data[_HEADER.size:end].decode("utf8"))
        if (Identity(pid, generation, meta["version"], birth) != self.identity
                or meta["topic"] != self.name or meta["max_age_ms"] != self._age):
            return None
        payload = data[end:]
        if flags & _DELTA:
            if self._templates is None or table_rev <= 0:
                return None
            candidate = self._table
            if table_rev != self._table_revision:
                table = self._templates.latest()
                if table is None or table.seq > record.seq:
                    return None
                candidate = table.data
            text = decode_delta(payload, candidate, expected_revision=table_rev)
            value = decode_scene(text, NearbyQuery(**meta["query"]))
            for item, motion in zip(value["components"], meta["motion"], strict=True):
                item["motion"] = motion
            value.update({key: meta[key] for key in ("vehicles", "sample", "issues", "quality")})
            self._table, self._table_revision = candidate, table_rev
        else:
            value = json.loads(payload.decode("utf8"), object_pairs_hook=_object)
        observation = Observation(freeze(value), None if clock < 0 else clock, meta["map"],
                                  bool(flags & _COMPLETE), meta["reason"])
        return Snapshot(self.name, self.identity, epoch, record.seq, rev, record.sampled_ns, published,
                        observation, Timing(queue, acquire, parse, ()))
