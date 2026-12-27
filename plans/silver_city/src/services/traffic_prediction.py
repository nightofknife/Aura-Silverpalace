"""Short-horizon PC collision prediction from directed lanes and tram splines.

Only a unique, same-observation speed/station match may constrain a junction.
Slots are ephemeral. We keep no slot-to-vehicle identity or target across frames.
All distances are cm, yaw is in degrees on input, times are seconds.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from math import cos, hypot, isfinite, radians, sin
from zipfile import BadZipFile

import numpy as np

from .traffic_forecast import TRACKING_MARGIN_CM, TrafficBody
from .traffic_map import DEFAULT_TRAFFIC_MAP, load_traffic_map


# Longer commitments require a calibrated line and observed steady progress.
COMMIT_S = 2.
_FORECAST_S = 6.
_TIMES = np.linspace(0., _FORECAST_S, 121)
_PAD_TIMES = (0., .5, 1., 1.5, 2., _FORECAST_S)
_LONG_PAD = (TRACKING_MARGIN_CM, 100., 200., 300., 550., 750.)
_SIDE_PAD = (TRACKING_MARGIN_CM, 100., 200., 225., 250., 300.)
# Only this line has a measured constant cruise in the retained PC recordings.
_RAIL_CRUISE = {"tram:103": 500.}
# Include rest separately. Finer steps keep chassis corners covered on bends
# without making the entire unoccupied inside of a curve impassable.
_PENDING_RAIL_SPEEDS = (100., 200., 300., 400., 500., 600.)


def _time_weights(t):
    """Reuse uniform grid indices for all axes and branches, even for unsorted ETAs."""
    u = t * ((len(_TIMES)-1) / _FORECAST_S)
    i = np.minimum(u.astype(np.intp), len(_TIMES)-2)
    return i, i+1, u-i


def _sample(values, weights):
    left, right, fraction = weights
    a = values[left]
    return a + (values[right]-a) * fraction


@dataclass(frozen=True)
class _RailMotion:
    track: int
    lane: str
    owners: frozenset
    partial: bool
    history: tuple
    speed: float
    pending: bool
    cruise: bool
    envelope: tuple


def _rail_motion(scene, graph, bodies, fixes, prior, dt, counts):
    """Carry a spline derivative through a unique, consecutive streaming change.

    Component tracking is deliberately left intact. A door and a streamed
    chassis can have different track IDs. A shared owner alone is insufficient
    because the game reuses identifiers after an object leaves the query.
    """
    if not graph or not any(b.kind == "tram" for b in bodies):
        return {}
    vehicles = {v["track_id"]: v for v in scene.get("vehicles", ()) if v["kind"] == "tram"}
    owners = {c["component_id"]: c["owner_id"] for c in scene.get("components", ())
              if c.get("owner_id") and c.get("blocks_player")}
    now = scene.get("game_s")
    observations = {}
    candidates = {}
    uses = Counter()
    for i, (body, options) in enumerate(zip(bodies, fixes)):
        if body.kind != "tram" or not options:
            continue
        lane = graph.lanes[options[0].lane]
        v = vehicles.get(body.track, {})
        ids = frozenset(owners[k] for k in v.get("component_ids", ()) if k in owners)
        partial = v.get("geometry") == "tram_parts_only"
        observations[i] = lane, v, ids, partial
        if dt is None or not .025 <= dt <= .25 or len(options) != 1:
            continue
        for old in prior:
            if old.lane != lane.key:
                continue
            if ids and old.owners and ids.isdisjoint(old.owners):
                continue
            same_track = old.track == body.track and v.get("state") not in ("new", "discontinuity")
            changed = old.partial != partial and ids.intersection(old.owners)
            if not same_track and not changed:
                continue
            step = (options[0].s - old.history[-1][1] + lane.length*.5) % lane.length - lane.length*.5
            if not -3. <= step <= 850.*dt+15.:
                continue
            if not same_track and not old.pending and abs(step-old.speed*dt) > 25.+100.*dt**2:
                continue
            candidates.setdefault(i, []).append(old)
            uses[old.track] += 1
    result = {}
    for i, (lane, vehicle, ids, partial) in observations.items():
        body = bodies[i]
        possible = candidates.get(i, ())
        old = possible[0] if len(possible) == 1 and uses[possible[0].track] == 1 else None
        if old and old.track != body.track:
            counts["rail_stream_transfers"] += 1
        # A short baseline absorbs per-tick jitter at spline joints. Use a
        # separate estimate per vehicle, never a city-wide or per-route speed.
        history = tuple(p for p in old.history if now-p[0] <= .36) if old else ()
        station = fixes[i][0].s
        speed = body.speed
        pending = (not old and speed <= 1. and body.uncertain and not vehicle.get("trend")
                   and vehicle.get("state") != "stationary")
        observed = None
        if history:
            t0, s0 = history[0]
            ds = (station-s0+lane.length*.5) % lane.length - lane.length*.5
            observed = max(0., ds/(now-t0))
            if not vehicle.get("trend") and body.uncertain:
                speed = observed
            elif observed >= 300. and .5*speed <= observed <= 2.*speed:
                speed = observed
        history += ((now, station),)
        calibrated = _RAIL_CRUISE.get(lane.key)
        if calibrated and .75*calibrated <= speed <= 1.25*calibrated and (
                len(history) < 3 or abs(observed-calibrated) <= .12*calibrated):
            speed = calibrated
        cruise = bool(calibrated and speed == calibrated and old and old.speed == calibrated
                      and len(history) >= 3 and abs(observed-calibrated) <= .12*calibrated
                      and not partial and len(fixes[i]) == 1)
        # Never infer a gap through an incompletely streamed vehicle. Widen
        # immediately on loss of parts, relax gradually when they return.
        x, y, lo, hi = body.extent
        extra = 48. if body.uncertain else 0.
        x, y = x+extra, y+extra
        if old:
            ox, oy, ol, oh = old.envelope
            decay = 0. if partial else 175.*dt
            x, y = max(x, ox-decay), max(y, oy-decay)
            lo, hi = min(lo, ol+decay), max(hi, oh-decay)
        result[i] = _RailMotion(body.track, lane.key, ids, partial, history, speed, pending,
                                cruise, (x, y, lo, hi))
    return result


def _observed_speeds(scene):
    """Road components can report velocity before the tracker has a second frame."""
    components = {c["component_id"]: c.get("native_velocity_cm_s")
                  for c in scene.get("components", ()) if c.get("blocks_player")}
    observed = {}
    for vehicle in scene.get("vehicles", ()):
        if vehicle["kind"] != "road" or not vehicle["component_ids"]:
            continue
        native = components.get(vehicle["component_ids"][0])
        if native is not None:
            speed = hypot(*native[:2])
            if isfinite(speed):
                observed[vehicle["track_id"]] = speed
    return observed


def _pair(intents, fixes, speeds):
    """Reject ambiguity in both directions. No global minimum can force a match."""
    if not intents or not fixes:
        return {}
    rows = []
    for record in intents:
        if not isinstance(record, dict):
            continue
        s, speed = record.get("distance_cm"), record.get("speed_cm_s")
        if all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in (s, speed)):
            rows.append(record)
    if not rows:
        return {}
    station = np.array([r["distance_cm"] for r in rows])
    velocity = np.array([r["speed_cm_s"] for r in rows])
    cost = np.full((len(fixes), len(rows)), np.inf)
    proposals = {}
    for i, options in enumerate(fixes):
        if not options:
            continue
        dv = np.abs(velocity - speeds[i])
        for f in options:
            np.minimum(cost[i], np.abs(station-f.s) + .35*f.score + dv, out=cost[i])
        j = int(cost[i].argmin())
        if dv[j] >= 65. or np.count_nonzero(cost[i] <= cost[i, j] + 30.) != 1:
            continue
        near = tuple(f for f in options if abs(f.s-station[j]) < 95.
                     and abs(f.s-station[j])+.35*f.score+dv[j] <= cost[i, j]+30.)
        if near:
            proposals[i] = (j, near)
    return {i: (rows[j], near) for i, (j, near) in proposals.items()
            if np.count_nonzero(cost[:, j] <= cost[i, j]+30.) == 1}


def _curve(graph, fix, path, body, speed):
    """One path, prepared once per observation for all candidate player paths."""
    line = graph.lanes[fix.lane]
    xyz = np.asarray(body.poses[0][:3])
    yaw = radians(body.poses[0][3])
    d = speed * _TIMES
    delta = xyz - line.sample(fix.s)
    if line.rail:
        center = line.sample(fix.s+d)
        forward = line.sample(fix.s+d+12.) - line.sample(fix.s+d-12.)
        center += delta * np.maximum(0., 1.-d/200.)[:, None]
    else:
        # The car pivot tracks the lane. Its heading follows the chassis chord,
        # which appreciably lags the tangent while crossing an intersection.
        def at(s):
            result = graph.sample(fix, path, s)
            result[:, 2] += delta[2]
            result[:, :2] += delta[:2] * np.maximum(0., 1.-s/200.)[:, None]
            return result

        center = at(d)
        back = d-240.
        rear = at(np.maximum(0., back))
        behind = back < 0
        rear[behind, :2] = xyz[:2] + back[behind, None] * (cos(yaw), sin(yaw))
        forward = center - rear
    angle = np.unwrap(np.arctan2(forward[:, 1], forward[:, 0]))
    angle[0] += (yaw-angle[0]+np.pi) % (2*np.pi) - np.pi
    center[0] = xyz
    return np.ascontiguousarray(np.vstack((center.T, angle)))


@dataclass(frozen=True)
class PredictedBody(TrafficBody):
    """A TrafficBody with independent directed alternatives for one observation."""

    lane: str | None
    selected: str | None
    paths: tuple
    _curves: tuple = field(repr=False, compare=False)
    _counts: Counter = field(repr=False, compare=False)
    _rail: _RailMotion | None = field(default=None, repr=False, compare=False)

    @property
    def commit_s(self):
        """Hard conflict horizon. Farther queries are early warnings."""
        return 5. if self._rail and self._rail.cruise else COMMIT_S

    @property
    def speed_pending(self):
        return bool(self._rail and self._rail.pending)

    def clearances(self, xyz, seconds, radius, height):
        return self.forecast(xyz, seconds, radius, height)

    def forecast(self, points, seconds, radius, height, *, slack_s=0.):
        """Signed capsule/vehicle distance per point at its own arrival time.

        Positive means separated. Use the worst legal branch at that time,
        without converting a moving vehicle's entire path to a permanent wall.
        Arrival-time slack contributes longitudinal travel and a turn allowance.
        """
        xyz = np.asarray(points, dtype=float)
        t = np.asarray(seconds, dtype=float)
        if xyz.ndim < 1 or xyz.shape[-1] != 3 or not isfinite(slack_s) or slack_s < 0.:
            raise ValueError("expected XYZ points and nonnegative time slack")
        shape = np.broadcast_shapes(xyz.shape[:-1], t.shape)
        t = np.broadcast_to(np.clip(t, 0., _FORECAST_S), shape)
        if self.kind == "road" and self.speed <= 1.:
            gap = self._stopped(xyz, t, radius, height, slack_s)
        elif self._curves:
            gap = self._mapped(xyz, t, radius, height, slack_s)
        else:
            gap = super().clearances(xyz, t, radius, height) - self.speed*slack_s
        counts = self._counts
        counts["forecast_calls"] += 1
        counts["forecast_points"] += int(gap.size)
        counts["warning_points"] += int(np.count_nonzero(t > self.commit_s))
        counts["overlap_points"] += int(np.count_nonzero(gap <= 0.))
        return gap

    def _stopped(self, xyz, t, radius, height, slack):
        # In 80 low-speed windows the largest observed front advance after
        # 2.15 s was 168 cm, lateral change 10 cm, reverse change 0 cm.
        # Allow a restart in front without sealing either side or the rear.
        x, y, z, yaw = self.poses[0]
        c, s = cos(radians(yaw)), sin(radians(yaw))
        dx, dy = xyz[..., 0]-x, xyz[..., 1]-y
        front, side, low, high = self.extent
        margin = TRACKING_MARGIN_CM + (48. if self.uncertain else 0.)
        restart = 43. * np.minimum(t + slack, 2.15)**2
        along = np.abs(c*dx+s*dy-restart*.5) - (front+restart*.5)
        across = np.abs(c*dy-s*dx)-side
        distance = (np.hypot(np.maximum(0., along), np.maximum(0., across))
                    + np.minimum(0., np.maximum(along, across)) - radius - margin)
        dz = xyz[..., 2]-z
        return np.where((dz <= high+8.) & (dz+height >= low-8.), distance, np.inf)

    def _mapped(self, xyz, t, radius, height, slack):
        half_x, half_y, low, high = self._rail.envelope if self._rail else self.extent
        travel = slack * self.speed
        shift = 0.
        if self.kind == "tram":
            along_pad = TRACKING_MARGIN_CM + 12.*t
            side_pad = TRACKING_MARGIN_CM + 4.*t
            if self.speed_pending:
                # Motion is unresolved for one observation. The prepared
                # alternatives cover a stationary car and forward rail travel.
                shift = travel = .5*_PENDING_RAIL_SPEEDS[-1]*slack
            elif not self._rail.cruise:
                # Include braking on approach even while still travelling at
                # cruise. Low speed also permits a departure from the stop.
                span2 = np.minimum(t+slack, 2.15)**2
                advance = 30. * min(1., max(0., (500.-self.speed)/150.)) * span2
                brake = np.minimum(self.speed*t, 50.*span2)
                shift = (advance-brake)*.5
                along_pad = along_pad + (advance+brake)*.5
        else:
            along_pad = np.interp(t, _PAD_TIMES, _LONG_PAD)
            side_pad = np.interp(t, _PAD_TIMES, _SIDE_PAD)
            if self.speed < 75.:
                # Blend from the stopped envelope into ordinary lane motion.
                moving = self.speed/75.
                shift = .5*(1.-moving) * 43. * np.minimum(t+slack, 2.15)**2
                along_pad = TRACKING_MARGIN_CM + moving*(along_pad-TRACKING_MARGIN_CM) + shift
                side_pad = TRACKING_MARGIN_CM + moving*(side_pad-TRACKING_MARGIN_CM)
        extra = 48. if self.uncertain and not self._rail else 0.
        half_x += along_pad + travel + extra
        base_width = half_y + side_pad + extra
        gap = np.full(t.shape, np.inf)
        current = _time_weights(t)
        if slack:
            later = _time_weights(np.minimum(t+slack, _FORECAST_S))
            earlier = _time_weights(np.maximum(t-slack, 0.))
        for cx, cy, cz, yaw in self._curves:
            angle = _sample(yaw, current)
            width = base_width
            if slack:
                # Turning moves the ends sideways even if the pivot is on its lane.
                bend = np.maximum(abs(_sample(yaw, later)-angle), abs(_sample(yaw, earlier)-angle))
                width = width + (self.extent[0]+travel*.5)*np.minimum(1., bend)
            c, s = np.cos(angle), np.sin(angle)
            dx = xyz[..., 0] - _sample(cx, current)
            dy = xyz[..., 1] - _sample(cy, current)
            z = xyz[..., 2] - _sample(cz, current)
            along = np.abs(c*dx+s*dy-shift)-half_x
            across = np.abs(c*dy-s*dx)-width
            distance = (np.hypot(np.maximum(0., along), np.maximum(0., across))
                        + np.minimum(0., np.maximum(along, across)) - radius)
            np.minimum(gap, distance, out=gap, where=(z <= high+8.) & (z+height >= low-8.))
        return gap


class TrafficPredictor:
    """Per-session map projection and diagnostics. No game reads, input or policy."""

    def __init__(self, map_path=DEFAULT_TRAFFIC_MAP):
        self._map_path = map_path
        self._graph = None
        self._error = None
        self._prior = {}
        self._last_s = None
        self._stamp = None
        self._rail_history = ()
        self._counts = Counter()
        self._lanes = Counter()
        self._rails = Counter()
        self._actions = Counter()

    def report(self):
        fields = ("frames", "road", "tram", "mapped_road", "mapped_tram", "unmatched",
                  "matched_intents", "observed_choice", "observed_crossing", "branching",
                  "paths", "stopped", "fallback", "forecast_calls", "forecast_points",
                  "warning_points", "overlap_points", "rail_stream_transfers",
                  "rail_speed_pending", "rail_confirmed_cruise")
        return {"map_version": self._graph.version if self._graph else None, "map_error": self._error,
                "commit_s": COMMIT_S, "forecast_s": _FORECAST_S,
                "lane_hits": dict(self._lanes), "rail_hits": dict(self._rails),
                "actions": dict(self._actions), **{k: self._counts[k] for k in fields}}

    def update(self, scene, bodies):
        """Return same-order bodies. Cold map loading is skipped when the road is empty."""
        bodies = list(bodies)
        counts = self._counts
        counts["frames"] += 1
        now = scene.get("game_s")
        dt = None if now is None or self._last_s is None else now - self._last_s
        self._last_s = now
        prior, self._prior = self._prior, {}
        rail_prior, self._rail_history = self._rail_history, ()
        sample = scene.get("sample") or {}
        seq = sample.get("seq")
        stamp = (scene.get("map_id"), sample.get("generation"))
        if self._stamp and (self._stamp[0] != stamp or
                            (seq is not None and self._stamp[1] is not None and seq != self._stamp[1]+1)):
            prior, rail_prior = {}, ()
        self._stamp = stamp, seq
        if not bodies:
            return []
        if self._graph is None and self._error is None:
            try:
                self._graph = load_traffic_map(self._map_path)
            except (OSError, ValueError, KeyError, IndexError, BadZipFile) as exc:
                self._error = type(exc).__name__
        graph = self._graph
        if graph and scene.get("map_id", graph.map_id) != graph.map_id:
            graph = None
        speeds = _observed_speeds(scene)
        matches, observed = [], []
        for body in bodies:
            xyz = list(body.poses[0][:3])
            if body.kind == "road":
                xyz[2] += body.extent[2] + 1.5
            key = (body.kind, body.track)
            fixes = (graph.locate(body.kind, xyz, body.poses[0][3], prior.get(key), dt)
                     if graph else ())
            matches.append(fixes)
            observed.append(speeds.get(body.track, body.speed))
            self._prior[key] = fixes
        road = [m if b.kind == "road" else () for b, m in zip(bodies, matches)]
        pairs = _pair(scene.get("traffic_intents"), road, observed)
        rails = _rail_motion(scene, graph, bodies, matches, rail_prior, dt, counts)
        self._rail_history = tuple(r for i, r in rails.items() if len(matches[i]) == 1)
        counts["matched_intents"] += len(pairs)
        result = []
        for i, (body, fixes) in enumerate(zip(bodies, matches)):
            counts[body.kind] += 1
            speed = body.speed
            rail = rails.get(i)
            selected = None
            if i in pairs:
                row, plausible = pairs[i]
                if body.uncertain and speed == 0.:
                    speed = row["speed_cm_s"]
                choices = [(fix, graph.selected(fix, row.get("movement_index"), row.get("reservation_state")))
                           for fix in plausible]
                valid = [(fix, movement) for fix, movement in choices if movement is not None]
                if len(valid) == 1:
                    fix, selected = valid[0]
                    fixes = (fix,)
                    counts["observed_crossing" if fix.lane == selected else "observed_choice"] += 1
                    self._actions[selected] += 1
            lane = fixes[0].lane if fixes else None
            paths, curves = [], []
            if not fixes:
                counts["unmatched"] += 1
            else:
                counts["mapped_"+body.kind] += 1
                (self._rails if body.kind == "tram" else self._lanes)[lane] += 1
                if rail:
                    speed = rail.speed
                    counts["rail_speed_pending"] += int(rail.pending)
                    counts["rail_confirmed_cruise"] += int(rail.cruise)
                if 1. < speed <= 1800. or (body.kind == "tram" and 0. <= speed <= 1.):
                    for fix in fixes:
                        for path in graph.paths(fix, speed*_FORECAST_S, selected):
                            paths.append(path)
                            curves.append(_curve(graph, fix, path, body, speed))
                            if rail and rail.pending:
                                # A new component has no derivative. Include
                                # plausible progress on the same authored line
                                # until the next temporal baseline is available.
                                curves.extend(_curve(graph, fix, path, body, v) for v in _PENDING_RAIL_SPEEDS)
                counts["paths"] += len(paths)
                if len(paths) > 1:
                    counts["branching"] += 1
            if speed <= 1. and not (rail and rail.pending):
                counts["stopped"] += 1
            elif not curves:
                counts["fallback"] += 1
            result.append(PredictedBody(body.kind, body.track, body.extent, body.poses, speed,
                                        body.uncertain, lane, selected, tuple(paths), tuple(curves), counts, rail))
        return result
