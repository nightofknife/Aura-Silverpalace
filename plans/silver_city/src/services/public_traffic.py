"""Read-only PC traffic observer. Each read uses one typed public batch."""

from __future__ import annotations

from collections import Counter
import gzip
import json
from math import dist, hypot
from pathlib import Path
import re
from time import monotonic, time, time_ns

from .environment_scene import SCHEMA, SceneError
from .local_obstacles import ENEMY_CLASSES
from .public_host import PublicHost, SUPPORTED_SCHEMAS
from .public_traffic_prediction import (
    PublicTrafficPredictor, STATIONARY_MARGIN_CM, StationaryBounds, is_stationary_bounds,
)
from .public_traffic_scene import QUERY, SceneDecoder


__all__ = ["PublicTrafficReader", "PublicTrafficPredictor", "SceneDecoder", "StationaryBounds",
           "STATIONARY_MARGIN_CM", "is_stationary_bounds"]
_REDACT = re.compile(r'(?<![A-Za-z0-9])(?:s-[a-f0-9]{12,}|p-[a-f0-9]{8}-)(?=[."]|\d+)')


def _gap(component, player):
    feet = player["feet_cm"]
    shape = component["shape"]
    p, h = shape["center_cm"], shape["aabb_half_cm"]
    dz = max(feet[2] - p[2] - h[2], p[2] - h[2] - feet[2] - 2 * player["half_height_cm"])
    if shape["kind"] == "sphere" or shape["kind"] == "capsule" and abs(shape["axis"][2]) > .99999:
        gap = dist(feet[:2], p[:2]) - shape["radius_cm"] - player["radius_cm"]
        kind = shape["kind"] + "_xy"
    else:
        gap = hypot(*(max(abs(feet[i] - p[i]) - h[i], 0.) for i in (0, 1))) - player["radius_cm"]
        kind = "world_aabb_xy"
    return round(gap, 2), round(dz, 2), kind


class PublicTrafficReader:
    """One observer session. Diagnostics are optional and private to this reader."""

    def __init__(self, game_pid, host_pid, epoch=None, output_dir=None):
        self.pid, self.host_pid, self.epoch = game_pid, host_pid, epoch
        self.output_dir = Path(output_dir) if output_dir else None
        self.host = self.decoder = self._stream = self.logfile = None
        self.frames = 0
        self.bad, self.classes, self.near = Counter(), Counter(), Counter()
        self.minima = {}
        self.total_ms = self.max_ms = 0.
        self.last = None

    def __enter__(self):
        if self.decoder is not None:
            raise RuntimeError("Traffic observers are single use.")
        host = PublicHost(self.pid, self.host_pid).__enter__()
        try:
            if self.epoch is not None and host.epoch != self.epoch:
                raise SceneError("session_changed")
            if host.info.get("schema_version") not in SUPPORTED_SCHEMAS:
                raise SceneError("unexpected_public_schema")
            self.epoch = host.epoch
            self.decoder = SceneDecoder(self.pid, self.epoch, host.info["game_version"])
            if self.output_dir:
                self.output_dir.mkdir(exist_ok=True, parents=True)
                self.logfile = self.output_dir / f"traffic-{time_ns()}.jsonl.gz"
                self._stream = gzip.open(self.logfile, "xt", encoding="utf8", compresslevel=1)
            self._write("start", host_pid=self.host_pid, game_pid=self.pid, scene_epoch=self.epoch,
                        schema=host.info["schema_version"], version=host.info["game_version"], query=QUERY,
                        note="OID prefixes redacted. World AABB gaps are approximate.")
        except BaseException:
            try:
                host.close()
            finally:
                if self._stream:
                    self._stream.close()
                    self._stream = None
            raise
        self.host = host
        return self

    def __exit__(self, *exc):
        try:
            if self.host:
                self.host.__exit__(*exc)
        finally:
            self.host = None
            if self._stream:
                try:
                    self._write("end", report=self.report())
                finally:
                    self._stream.close()
                    self._stream = None

    def _write(self, kind, **fields):
        if self._stream:
            line = json.dumps(dict(kind=kind, wall_s=time(), monotonic_s=monotonic(), **fields),
                              ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            self._stream.write(_REDACT.sub("redacted", line) + "\n")
            if kind == "frame" and self.frames % 25 == 0:
                self._stream.flush()

    def observe_plan(self, choice, *, reason=None, elapsed_ms, predictions=()):
        """Attach one local decision to the most recent observation by sequence."""
        self._write("plan", seq=self.frames, valid=choice is not None, mode=getattr(choice, "mode", None),
                    reason=choice.reason if choice is not None else reason,
                    component_id=getattr(choice, "component_id", None),
                    conflict_cm=getattr(choice, "conflict_cm", None), obstacle=getattr(choice, "kind", None),
                    elapsed_ms=round(elapsed_ms, 3), predictions=predictions if choice is not None else ())

    def report(self):
        return dict(path=str(self.logfile) if self.logfile else None, frames=self.frames,
                    accepted=self.frames - sum(self.bad.values()), issues=dict(self.bad),
                    samples=dict(self.classes), min_gap_cm=dict(self.minima), overlap_samples=dict(self.near),
                    half_width_cm=QUERY["items"][-1]["args"]["radius_cm"], game_intent_available=False,
                    mean_read_ms=round(self.total_ms / max(self.frames, 1), 2), max_read_ms=round(self.max_ms, 2))

    def read(self):
        if self.host is None:
            raise RuntimeError("Use with PublicTrafficReader(...) as reader")
        start = monotonic()
        self.frames += 1
        try:
            meta, rows = self.host.request("data.batch", QUERY, timeout=.28)
        except Exception as exc:
            reason = getattr(exc, "code", type(exc).__name__)
            self.bad[reason] += 1
            self.decoder.reset()
            self.last = None
            self._write("read_error", seq=self.frames, reason=reason, started_s=start)
            raise
        finally:
            elapsed = (monotonic() - start) * 1000
            self.total_ms += elapsed
            self.max_ms = max(self.max_ms, elapsed)
        return self._decode(meta, rows, start, elapsed)

    def received(self, start, meta, rows):
        """Count observer queue time as sample age, including thread scheduling."""
        elapsed = (monotonic() - start) * 1000
        self.frames += 1
        self.total_ms += elapsed
        self.max_ms = max(self.max_ms, elapsed)
        return self._decode(meta, rows, start, elapsed)

    def _decode(self, meta, rows, start, elapsed):
        try:
            scene = self.decoder.decode(meta, rows, age_ms=elapsed)
        except SceneError as exc:
            reason = str(exc)
            self.bad[reason] += 1
            scene = dict(schema=SCHEMA, quality="unavailable", issues=[reason], components=None,
                         vehicles=None, player=None, coverage=None,
                         sample=dict(seq=self.frames, generation=self.epoch, age_ms=elapsed))
        self.last = scene
        key = self._summary(scene)
        # Keep source shapes separate from the planning envelopes so contact
        # screening can independently measure them against the player capsule.
        self._write("frame", seq=self.frames, started_s=start, read_ms=round(elapsed, 3), sample=meta,
                    scene=rows[0], player=rows[1], collision=rows[2], quality=scene["quality"],
                    issues=scene["issues"], key=key, vehicles=scene["vehicles"])
        return scene

    def _summary(self, scene):
        if scene["components"] is None:
            return []
        kinds = {cid: v["kind"] for v in scene["vehicles"] for cid in v["component_ids"]}
        key = []
        for c in scene["components"]:
            label = kinds.get(c["component_id"], "pawn" if c["object_channel"] == 2 else "object")
            if c["actor_class"] in ENEMY_CLASSES:
                label = "enemy_skipped"
            self.classes[label] += 1
            gap, dz, geometry = _gap(c, scene["player"])
            if dz < 0:
                self.minima[label] = min(gap, self.minima.get(label, float("inf")))
                self.near[label] += int(gap <= 0)
            if self._stream and (gap < 550 or label in ("tram", "road", "pawn")):
                key.append(dict(component_id=c["component_id"], group=label, track=c["motion"]["track_id"],
                                cls=c["actor_class"], center_cm=c["origin_cm"], motion=c["motion"],
                                source=geometry, xy_gap_cm=gap, z_gap_cm=dz, approximate=c["approximate"]))
        return key
