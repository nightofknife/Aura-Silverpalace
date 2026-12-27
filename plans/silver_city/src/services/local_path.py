"""Short PC walking alternatives. The global route, destination and actor stay intact."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from math import atan2, cos, degrees, dist, hypot, radians, sin

import numpy as np

from .ground_path import geometry
from .local_obstacles import obstacles
from .local_window import (COMMIT_CM, PREVIEW_CM, RollingWindow, at as _at, lengths as _lengths,
                           project, rolling_window)
from .pc_gaits import SPEED, SPRINT
from .public_traffic_prediction import is_stationary_bounds
from .route_progress import RouteProgress
from .route_spline import fit_window
from .traffic_forecast import TRACKING_MARGIN_CM, TrafficBody, bodies
from .traffic_prediction import COMMIT_S


# Additional *preferred* clearance beyond the predicted car envelope. It
# never changes the physical dimensions of a vehicle or of a tram.
ROAD_SPACE_CM = 150.
_MOVING_CM_S = 65.
_MIN_PACE_CM_S = 125.


def _smooth(t):
    t = np.clip(t, 0., 1.)
    return t*t*t*(10.-15.*t+6.*t*t)


@dataclass(frozen=True)
class Detour:
    """Corresponding global and local distances. Projection stays on the current arm of a crossing."""
    stations: np.ndarray
    arc: np.ndarray
    xyz: np.ndarray
    merge: float
    offset: int
    contact_prefix: int = 0
    outward: tuple | None = None
    cost_cm: float = 0.
    obstacle_kind: str | None = None
    component_id: str | None = None

    def turning_out(self, feet, yaw):
        if self.outward is None or dist(feet[:2], self.xyz[0, :2]) >= 45:
            return False
        c, s = self.outward
        return c*cos(radians(yaw)) + s*sin(radians(yaw)) < .42

    def view(self, station, feet, distances):
        start, err = project(self.stations, self.arc, self.xyz, station, feet)
        return _at(start+np.asarray(distances), self.arc, self.xyz), err


@dataclass(frozen=True)
class Choice:
    mode: str
    curve: Detour | None = None
    kind: str | None = None
    conflict_cm: float | None = None
    reason: str | None = None
    window: RollingWindow | None = None
    component_id: str | None = None
    track: int | str | tuple | None = None


class LocalPlanner:
    def __init__(self, path, *, actor=None, character="Munin", surfaces=None, blocked_at=None):
        self.revision = path.revision
        self.line = RouteProgress(geometry(path, path.points_cm[0])[0])
        self.active = None
        self.actor = actor
        self.character = character
        self.surfaces = surfaces
        self._scorer = None
        self._version = 0
        self._recent = []
        self._yielding_road = False
        self._blocked_at = blocked_at
        self._blocker = None
        self.speed_cm_s = 550.
        # Keep the original corners and every mesh height knot. The global
        # reference is built once and is never spliced or retargeted.
        knots = [0.]
        for end, leg in zip(self.line.ends, self.line.legs):
            if leg.length:
                knots.extend(np.linspace(end-leg.length, end, max(2, len(leg.heights_cm)))[1:])
        self._stations = np.unique(knots)
        self._reference = self._geometry(self._stations)

    def _window(self, station, feet):
        if self.active is None:
            return rolling_window(self.revision, self._version, self._stations, self._stations,
                                  self._reference, station, feet, 0.)
        curve = self.active
        return rolling_window(self.revision, self._version, curve.stations, curve.arc, curve.xyz,
                              station, feet, self.line.total-curve.stations[-1])

    def _pace(self, player, now, *, road=False):
        # Only estimates time of arrival at a potential crossing. This value
        # never becomes an action, a speed limit or an actor observation.
        v = hypot(*player["velocity_cm_s"][:2])
        if self._recent and not 0 < now-self._recent[-1][0] <= .6:
            self._recent.clear()
        self._recent = [(t, x) for t, x in self._recent if now-t <= .65]
        self._recent.append((now, min(715., v)))
        moving = [x for _, x in self._recent if x >= _MOVING_CM_S]
        # A stop is evidence against a flying start. Expiring the last
        # moving sample must never turn a yield into a 5.5 m/s crossing.
        estimate = np.mean(moving) if moving else 550.
        if road and v < _MOVING_CM_S:
            estimate = v
        self.speed_cm_s = float(np.clip(estimate, _MIN_PACE_CM_S, 710.))
        return self.speed_cm_s

    def _obstruction(self, vehicles, station, player):
        # An observed failed stride supplies one temporary position constraint,
        # scoped to this walk. Never add a permanent object to the world map.
        if self._blocked_at is not None:
            foot, self._blocked_at = self._blocked_at, None
            if dist(foot, player["feet_cm"]) <= 65 and not any(
                    (gap := v.current_gap(player)) is not None and gap < 70 for v in vehicles):
                a, b = self._base([station, station+100.])
                d = b-a
                if hypot(*d[:2]) > 10:
                    d /= hypot(*d[:2])
                    center = np.asarray(foot)+d*(player["radius_cm"]+27.)
                    pose = (*center, degrees(atan2(d[1], d[0])))
                    self._blocker = TrafficBody("obstruction", -1, (24., 55., -50., 210.),
                                                (pose,)*3, 0., False)
        return [*vehicles, self._blocker] if self._blocker else vehicles

    def _clears_contact(self, curve, vehicle, player, pose):
        if self._scorer is None:
            from .navigation_time import MotionScorer
            self._scorer = MotionScorer(self.actor, character=self.character)
        if pose is None:
            yaw = player["yaw_deg"]
            pose = (yaw, -10., yaw, 0., 0., "Run")
        try:
            prediction = self._scorer.departure(curve.xyz.tolist(), pose)
        except ValueError:
            return False
        if prediction["status"] != "departed":
            return False
        xyz = np.asarray(prediction["trace"]).reshape(-1, 3)
        if is_stationary_bounds(vehicle):
            return vehicle.opening(xyz, player)
        gap = vehicle.clearances(xyz, np.zeros(len(xyz)), player["radius_cm"], 2*player["half_height_cm"])
        # The measured envelope can already overlap by a centimetre. Reject
        # starts that increase that penetration during the turn animation.
        initial = vehicle.current_gap(player)
        gap += TRACKING_MARGIN_CM
        return initial is not None and gap.min() >= min(0., initial)-2 and gap[-1] > initial+12

    def _base(self, stations):
        return _at(stations, self._stations, self._reference)

    def _geometry(self, stations):
        line = self.line
        points = []
        for s in stations:
            i = min(len(line.legs)-1, bisect_right(line.ends, s))
            leg = line.legs[i]
            d = max(0., line.ends[i]-s)
            points.append((leg.target[0]-d*leg.axis[0], leg.target[1]-d*leg.axis[1], leg.height_at(d)))
        return np.asarray(points)

    def _samples(self, station, end):
        knots = [x for x in self.line.ends if station < x < end]
        return np.unique(np.r_[np.arange(station, end, 30.), knots, end])

    @staticmethod
    def _risk(vehicles, points, speed, delay, player):
        return LocalPlanner._forecast(vehicles, points, delay + _lengths(points)/speed, delay, player)

    @staticmethod
    def _forecast(vehicles, points, t, delay, player):
        radius, height = player["radius_cm"], 2*player["half_height_cm"]
        slack = min(.45, .12 + max(0., delay))
        return np.stack([v.forecast(points, t, radius, height, slack_s=slack)
                         if hasattr(v, "forecast") else v.clearances(points, t, radius, height)
                         for v in vehicles])

    @staticmethod
    def _critical(vehicles, risk, seconds):
        # A distant car is an early warning. Do not make a hypothetical turn
        # at a later junction close a lane now. A stopped body remains solid.
        critical = risk.copy()
        for i, vehicle in enumerate(vehicles):
            if (vehicle.speed > 1 or getattr(vehicle, "speed_pending", False)) and hasattr(vehicle, "forecast"):
                horizon = getattr(vehicle, "commit_s", COMMIT_S)
                critical[i, seconds > horizon] = np.inf
        return critical

    @staticmethod
    def _gap(risk, run, contact_index, prefix):
        if contact_index is not None:
            # Only the initial contact may overlap, and separation must grow.
            if not _separating(risk[contact_index], run):
                return -np.inf
            risk[contact_index, :prefix] = np.inf
        return float(risk.min())

    def _margin(self, vehicles, points, speed, delay, player, contact_index, prefix):
        run = _lengths(points)
        seconds = delay + run/speed
        risk = self._forecast(vehicles, points, seconds, delay, player)
        return self._gap(self._critical(vehicles, risk, seconds), run, contact_index, prefix)

    def _shoulder(self, points):
        """Estimate crossfall on a sloped road. local_walk still checks every chord."""
        if not callable(self.surfaces) or len(points) < 3:
            return None
        knots = [0, *range(7, len(points)-1, 9), len(points)-1]
        offsets = []
        for i in knots:
            p = points[i]
            result = self.surfaces(p.tolist(), snap_z_cm=120, snap_xy_cm=.5)
            if not isinstance(result, dict) or result.get("status") != "ok":
                return None
            floors = [q["feet_cm"][2] for q in result.get("candidates", ())]
            if not floors or max(floors)-min(floors) > 10:
                return None
            offsets.append(floors[0]-p[2])
        if abs(offsets[0]) > 45 or abs(offsets[-1]) > 45:
            return None
        adjusted = points.copy()
        adjusted[:, 2] += np.interp(range(len(points)), knots, offsets)
        return adjusted

    def _select(self, choices, validate, feet, vehicles, speed, elapsed, player, contact, pose, *, rank_roads=False):
        """Rank geometry first. Recheck all vehicles at the returned ground heights."""
        if not choices:
            return None
        prefixes = [c.xyz[:bisect_right(c.stations, c.merge)] for c in choices]
        projected = False
        while choices:
            traces = [a[1:].ravel().tolist() for a in prefixes]
            options = {"costs_cm": [c.cost_cm for c in choices]} if rank_roads else {}
            answer = validate(self.revision, feet, traces, **options)
            if (answer.get("status") == "blocked" and not projected and self.surfaces is not None
                    and any(np.ptp(a[:, 2]) > 45 for a in prefixes)):
                # Never promote a height guess to an accepted route. Limit extra
                # lookups on the observer thread and reject ambiguous layers.
                projected = True
                pairs = [(c, fit) for c, a in zip(choices[:4], prefixes[:4])
                         if (fit := self._shoulder(a)) is not None]
                choices = [c for c, _ in pairs]
                prefixes = [a for _, a in pairs]
                continue
            if answer.get("status") != "ok" or answer.get("route_revision") != self.revision:
                return None
            index, heights = answer.get("index"), answer.get("heights_cm")
            if type(index) is not int or not 0 <= index < len(choices) or not isinstance(heights, list):
                return None
            if len(heights)*3 != len(traces[index]) or not np.isfinite(heights).all():
                return None
            curve = choices[index]
            curve.xyz[1:1+len(heights), 2] = heights
            margin = self._margin(vehicles, curve.xyz[:1+len(heights)], speed, elapsed, player,
                                  contact, curve.contact_prefix)
            if margin > 0 and (contact is None or self._clears_contact(curve, vehicles[contact], player, pose)):
                return curve
            if rank_roads:
                # The map worker may have chosen a later, less exposed
                # alternative. Earlier candidates can still be viable.
                choices = choices[:index]+choices[index+1:]
                prefixes = prefixes[:index]+prefixes[index+1:]
            else:
                choices, prefixes = choices[index+1:], prefixes[index+1:]
        return None

    def plan(self, scene, validate, *, elapsed=0., origin=None, vehicles=None, pose=None, rank_roads=False):
        p = scene["player"]
        feet = tuple(p["feet_cm"])
        if origin is not None:
            # The controller's ordered projection survives an observation gap.
            self.line.station, self.line.previous = origin
            self.line.slow_origin = None
        self.line.project(feet)
        station = self.line.station
        old = self.active
        if old is not None and station >= old.merge:
            self.active = None
        if vehicles is None:
            vehicles = [*bodies(scene), *obstacles(scene)]
        vehicles = self._obstruction(vehicles, station, p)
        moving_cars = any(v.kind == "road" and v.speed > 1. for v in vehicles)
        speed = self._pace(p, scene.get("game_s", 0.), road=moving_cars)
        choice = self._choose(p, station, feet, vehicles, speed, elapsed, validate, pose, rank_roads=rank_roads)
        if old is not self.active:
            self._version += 1
            if self.active:
                for array in (self.active.stations, self.active.arc, self.active.xyz):
                    array.flags.writeable = False
        if choice.mode == "yield":
            if choice.kind == "road":
                self._yielding_road = True
            return choice
        return replace(choice, window=self._window(station, feet))

    def verified(self, choice, player, validate, vehicles, *, elapsed):
        """Check the actor's decoded geometry, including lateral recovery.

        Geometry-only unit tests may call plan() on their own. The production
        reader never publishes an unchecked spline. Check the existing return
        to the same floor when the spline ends midway through a bypass.
        """
        if choice.window is None:
            return choice
        station, feet = self.line.station, player["feet_cm"]
        restart_conflict = False
        for adaptive in (True, False):
            window = replace(choice.window, adaptive=adaptive)
            curve = fit_window(window, station, feet)
            if curve.length_cm < .5:
                return replace(choice, window=window)
            d = np.linspace(0., curve.length_cm, max(3, int(np.ceil(curve.length_cm/30.))+1))
            path = curve.sample(d)
            # The spline's zero is a projection, not an instruction to walk
            # back to the centreline. Sweep the first stride from actual feet.
            path[0] = feet
            trace = path
            if choice.curve is not None:
                c = choice.curve
                start, _ = project(c.stations, c.arc, c.xyz, station, feet)
                after = (c.arc > start+curve.length_cm+.001) & (c.stations <= c.merge)
                trace = np.vstack((trace, c.xyz[after]))
            if len(trace) > 160:
                continue
            answer = validate(self.revision, feet, [trace.ravel().tolist()])
            if answer.get("status") == "blocked":
                continue
            z = answer.get("heights_cm")
            if (answer.get("status") != "ok" or answer.get("route_revision") != self.revision
                    or answer.get("index") != 0 or not isinstance(z, list) or len(z) != len(trace)
                    or not np.isfinite(z).all()):
                return Choice("yield", reason="unverified_ground")
            if vehicles:
                # A fit must not turn a clear chord into an occupied one.
                # Prior contact and a previously chosen escape are evaluated
                # against the original path, not blanket exemptions.
                path[:, 2] = z[:len(path)]
                # A stopped public vehicle has a resolved motion state, but
                # its bounds are still approximate. Limit the outward check
                # to the initial close departure, never an ordinary bypass.
                if not self._opens_gap(vehicles, path, player):
                    continue
                # Releasing forward still leaves measurable coasting speed.
                # A yield ends only after a safe restart has been verified.
                if self._restart_conflict(player, vehicles, path, d, elapsed, resuming=self._yielding_road):
                    restart_conflict = True
                    continue
                seconds = elapsed+d/self.speed_cm_s
                risk = self._forecast(vehicles, path, seconds, elapsed, player)
                danger = self._critical(vehicles, risk, seconds)
                if np.any(danger <= 0.):
                    raw, _ = window.view(station, feet, d)
                    raw[0] = feet
                    old = self._forecast(vehicles, raw, seconds, elapsed, player)
                    worse = (danger <= 0.) & (danger < np.minimum(0., old)-3.)
                    # A rounded path can leave a large enclosing AABB a few
                    # cm later than its polyline. _opens_gap has already proved
                    # every chord outward through clearance with no re-entry.
                    # Keep the full comparison for every other component.
                    if any(not self._inside_approximate(vehicles[i], player)
                           for i in np.flatnonzero(worse.any(axis=1))):
                        continue
            self._yielding_road = False
            return replace(choice, window=window)
        if restart_conflict:
            self._yielding_road = True
            return Choice("yield", kind="road", reason="unsafe_departure")
        return Choice("yield", kind=choice.kind, reason="unverified_curve")

    @staticmethod
    def _inside_approximate(body, player):
        return (body.kind == "object" and getattr(body, "source", None) == "public_world_aabb"
                and body.speed < 1. and (gap := body.current_gap(player)) is not None and gap <= 0.)

    @staticmethod
    def _opens_gap(vehicles, path, player):
        for body in vehicles:
            if not is_stationary_bounds(body) and getattr(body, "source", None) != "public_world_aabb":
                continue
            gap = body.current_gap(player)
            if gap is None:
                continue
            if is_stationary_bounds(body) and gap <= body.margin_cm:
                clearance = body.distances(path, player["radius_cm"])
                clear = np.flatnonzero(clearance > body.margin_cm + 40)
                if not body.opening(path[:int(clear[0])+1 if len(clear) else len(path)], player):
                    return False
            elif LocalPlanner._inside_approximate(body, player):
                # For a late collider, even an outward polyline can curve
                # inwards when refit. Check the actual decoded departure.
                xyz = np.vstack([player["feet_cm"], path])
                def clearance(points):
                    return body.clearances(points, np.zeros(len(points)), player["radius_cm"],
                                           2 * player["half_height_cm"])
                gaps = clearance(xyz)
                clear = np.flatnonzero(gaps > 0.)
                if not len(clear) or np.any(gaps[clear[0]:] <= 0.):
                    return False
                end = int(clear[0])
                # Signed distance to the convex box has a nondecreasing
                # directional derivative. Test the start of every chord,
                # even where an entire box fits between adjacent samples.
                first = xyz[:end] + 1.e-6 * np.diff(xyz[:end+1], axis=0)
                if (np.any(clearance(first) < gaps[:end]-1.e-8)
                        or not _separating(gaps, _lengths(xyz))):
                    return False
        return True

    @staticmethod
    def _restart_conflict(player, vehicles, path, distance, elapsed, *, resuming=False):
        """Validate occupancy during a restart, not only at one assumed ETA.

        During alignment the first step can happen later than requested.
        Test the reachable prefix against the moving car throughout the
        commitment interval. A stationary car still uses the contact escape
        checks, and rail prediction keeps its own timing.
        """
        if not resuming and hypot(*player["velocity_cm_s"][:2]) >= _MOVING_CM_S:
            return False
        cars = [v for v in vehicles if v.kind == "road" and v.speed > 1.]
        if not cars:
            return False
        times = np.linspace(0., COMMIT_S, 21)
        # Include alignment, acceleration and coast. The outer bound is
        # full sprint from zero delay, not a requested speed or gait.
        i, j = np.nonzero((distance[:, None] <= SPEED[SPRINT]*times + 15.) &
                          (times <= .65 + distance[:, None]/_MIN_PACE_CM_S))
        risk = LocalPlanner._forecast(cars, path[i], elapsed+times[j], elapsed, player)
        return bool(np.any(risk <= 0.))

    def _choose(self, p, station, feet, vehicles, speed, elapsed, validate, pose, *, rank_roads=False):
        # The controller may consume a later worker tick than the one which
        # installed this curve. Keep its source on the immutable geometry.
        keep = (Choice("detour", self.active, self.active.obstacle_kind,
                       component_id=self.active.component_id) if self.active else Choice("direct"))
        if not vehicles or station >= self.line.total-.5:
            return keep
        window = self._window(station, feet)
        start, _ = window._project(station, feet)
        end = window.arc[-1]-start
        run = np.unique(np.r_[np.arange(0., end, 25.), end])
        baseline, _ = window.view(station, feet, run)
        # Forecast on the same decoded geometry, including lateral recovery,
        # that the actor will see. The far part remains a world-space strip.
        near = run <= COMMIT_CM
        baseline[near] = fit_window(window, station, feet).sample(run[near])
        baseline[0] = feet
        risk = self._risk(vehicles, baseline, speed, elapsed, p)
        for i, v in enumerate(vehicles):
            if (not v.uncertain and v.speed < 1 and risk[i, 0] <= 0 and _separating(risk[i], run)):
                # A car behind us must not trigger another turn away after we
                # have already begun to open the gap.
                risk[i] = np.inf
        seconds = elapsed+_lengths(baseline)/speed
        critical = self._critical(vehicles, risk, seconds)
        warnings = (risk <= 0.) & (seconds <= 5.)
        unsafe = np.flatnonzero(np.min(critical, axis=0) <= 0)
        preview = not len(unsafe)
        preferred_gap = None
        if preview:
            # Only offer a distant change for an actual lane/rail path. There
            # is no evidence for extrapolating an unassociated body that far.
            for i, vehicle in enumerate(vehicles):
                if not getattr(vehicle, "lane", None):
                    risk[i] = np.inf
            unsafe = np.flatnonzero((np.min(risk, axis=0) <= 0)
                                    & (elapsed+run/speed <= 5.) & (run >= COMMIT_CM))
            if self.active is not None:
                return keep
            if not len(unsafe):
                # Also offer a wider route in a close but passable lane.
                # Never stop for this preference if no better line fits.
                cars = np.array([v.kind == "road" and not v.uncertain for v in vehicles])
                # A car alongside or behind us is not a reason to turn
                # when the current line is already opening the gap.
                risk = np.where(cars[:, None] & (critical <= critical[:, :1]+1.), critical, np.inf)
                unsafe = np.flatnonzero((np.min(risk, axis=0) < ROAD_SPACE_CM) &
                                        (run >= 280.) & (run <= COMMIT_CM))
                if not len(unsafe):
                    return keep
                preferred_gap = min(ROAD_SPACE_CM, float(risk[:, unsafe].min())+15.)
        else:
            risk = critical
        first = unsafe[0]
        conflict_index = int(np.argmin(risk[:, first]))
        issue = vehicles[conflict_index]
        distance = float(run[first])
        # A car touching the capsule needs an outward first stride. For
        # oncoming traffic, compare holding our position with leaving its lane.
        touching = distance == 0 and issue.speed < 1 and not issue.uncertain
        holding_gap = float("inf")
        resolved = not issue.uncertain or (issue.kind == "tram" and bool(getattr(issue, "lane", None)))
        if issue.speed > 0 and resolved:
            holding_gap = issue.clearances(np.tile(feet, (17, 1)), np.linspace(0., 1.6, 17),
                                           p["radius_cm"], 2*p["half_height_cm"]).min()
        escape = 0 < distance < 280 and ((self.active is None and holding_gap < 0) or holding_gap >= 0)
        if validate and resolved and (distance >= 280 or touching or escape):
            # A hard time horizon can end *part way past* a vehicle. Finish
            # passing it before bending back, even when we expect to slow down.
            extended = np.flatnonzero(warnings[conflict_index] & (run >= distance))
            last = float(run[max(unsafe[-1], extended[-1] if len(extended) else 0)])
            # New traffic may make part of the previously safe prefix
            # unavailable. Unlock only the distance necessary for the bend.
            anchor = COMMIT_CM if preview and preferred_gap is None else min(COMMIT_CM, max(0., distance-535.))
            if touching or escape:
                anchor = 0.
            alternatives = self._alternatives(station, feet, distance, last, vehicles, speed, elapsed, p,
                                              issue if touching else None, anchor=anchor, escape=escape,
                                              preferred_gap=preferred_gap,
                                              compact=issue.kind in ("pawn", "object"))
            selected = self._select(alternatives, validate, feet, vehicles, speed, elapsed, p,
                                    conflict_index if touching else None, pose,
                                    rank_roads=rank_roads and issue.kind == "road" and not touching and not escape)
            if selected is None and touching and issue.kind == "road":
                # A diagonal queue can make a constant-width shoulder impossible.
                # Clear the car nose first, then fan out along the queue.
                alternatives = self._queue(station, feet, last, vehicles, speed, elapsed, p, conflict_index)
                selected = self._select(alternatives, validate, feet, vehicles, speed, elapsed, p,
                                        conflict_index, pose)
            if selected is not None:
                self.active = replace(selected, obstacle_kind=issue.kind,
                                      component_id=getattr(issue, "component_id", None))
                return Choice("detour", self.active, issue.kind, distance, "depart" if touching else "bypass",
                              component_id=self.active.component_id)
        if preview:
            return keep
        closing = speed + issue.speed
        # An escape already underway can be safer than stopping in front
        # of the car. This relative comparison cannot authorize a restart.
        continuing = issue.kind != "road" or (
            not self._yielding_road and hypot(*p["velocity_cm_s"][:2]) >= _MOVING_CM_S)
        if self.active and holding_gap < 0 and continuing:
            # Oncoming traffic can occupy the very spot where a yield would
            # leave us. Keep a verified escape if the near portion is clear
            # and staying put predicts a smaller separation from the vehicle.
            other_clear = all(np.all(row > 0) for i, row in enumerate(risk) if i != conflict_index)
            gap = issue.current_gap(p)
            if (other_clear and risk.min() > holding_gap+20
                    and gap is not None and gap > 0
                    and (np.all(risk[:, run < speed*.18] > 0) or issue.moving_out(p))):
                return keep
        if distance <= max(450., closing*.8):
            return Choice("yield", kind=issue.kind, conflict_cm=distance, reason="no_clear_lane",
                          component_id=getattr(issue, "component_id", None), track=issue.track)
        return keep

    def _queue(self, station, feet, last, vehicles, speed, delay, player, contact):
        direction = _departure(feet, vehicles[contact])
        start = np.asarray(feet)
        options = []
        # A reference that already bends towards a sidewalk can rotate its
        # normal across a queue. Try both a parallel offset and a shoulder
        # along the chord to the rejoin point. Sweep both on the actual mesh.
        for beyond, straight in ((150., False), (460., False), (150., True), (460., True)):
            span = max(900., last+beyond)
            merge = min(span+(1200. if straight else 920.), self.line.total-station-130.)
            if merge-span < 400.:
                continue
            nodes = self._samples(station, station+merge)
            base = self._base(nodes)
            tangent = self._base(np.minimum(self.line.total, nodes+75))-self._base(np.maximum(0., nodes-75))
            d = nodes-station
            fade = 1.-_smooth((d-span)/(merge-span))
            if straight:
                axis = base[-1,:2]-start[:2]
                length = np.linalg.norm(axis)
                if length < .8*merge:
                    continue
                tangent[:,:2] = axis/length
                chord = start[:2] + d[:,None]*tangent[:,:2]
                base[:,:2] += (chord-base[:,:2])*fade[:,None]
            normal = np.column_stack([-tangent[:, 1], tangent[:, 0], np.zeros_like(nodes)])
            normal /= np.maximum(.01, np.linalg.norm(normal, axis=1))[:, None]
            side = 1 if np.dot(normal[0, :2], direction) > 0 else -1
            tail = self._samples(nodes[-1], min(self.line.total, nodes[-1]+1700.))[1:]
            extra = self._base(tail) if len(tail) else np.empty((0, 3))
            for width in (610, 700, 780, 860, 940):
                # A gradual divergence leaves room for a narrow starting
                # shoulder. The curve and its derivative vanish at the merge.
                offset = side * (350.+(width-350.)*np.minimum(1., d/span))
                xyz = base + normal*(offset*fade)[:, None]
                prefix = max(2, int(dist(start, xyz[0])/27.)+1)
                if prefix + len(nodes) > 161:
                    continue
                retreat = np.linspace(start, xyz[0], prefix, endpoint=False)
                t = (np.arange(prefix)/prefix)[:, None]
                retreat[:, :2] += (t*(1-t)*90.)*direction
                pts = np.vstack((retreat, xyz))
                step = np.diff(pts[:, :2], axis=0)
                lengths = np.linalg.norm(step, axis=1)
                if (lengths.max() > 75 or lengths.min() < .001
                        or np.any((step[prefix:]*tangent[:-1, :2]).sum(axis=1) <= 0)):
                    continue
                gap = self._margin(vehicles, pts, speed, delay, player, contact, prefix)
                if gap <= 0:
                    continue
                line = np.vstack((pts, extra))
                curve = Detour(np.r_[np.full(prefix, station), nodes, tail], _lengths(line), line,
                               nodes[-1], side*width, prefix, direction)
                options.append((lengths.sum()-merge+.30*width-min(110., gap)*.75, curve))
        return [curve for _, curve in sorted(options, key=lambda pair: pair[0])]

    def _alternatives(self, station, feet, near, last, vehicles, speed, delay, player, contact=None, *,
                      anchor=0., escape=False, preferred_gap=None, compact=False):
        """Bend a *single* strip to either side. Preserve the near part in world
        coordinates and rank the rest by clearance, continuity and extra length.
        The part after 30 m only certifies a connected return on this layer.
        """
        contact_index = vehicles.index(contact) if contact is not None else None
        direction = _departure(feet, contact) if contact is not None else None
        options = []
        old = self.active
        if old is not None and anchor:
            progress, _ = project(old.stations, old.arc, old.xyz, station, feet)
            anchor = max(0., float(np.interp(progress+anchor, old.arc, old.stations))-station)
        rise = 0. if contact else min(anchor+900., max(anchor+420., near+50.))
        if escape:
            rise = max(near+50., 120.)
        # Smaller shoulders can fit between a pedestrian and the curb.
        # Every width goes through the same ground and clearance tests.
        widths = ((95, 125, 155, 190, 235, 295, 380, 485) if compact and not contact
                  else (220, 265, 300, 385, 485, 535, 600, 700))
        for extension, tapers in ((0., (1., .44, .24)), (810., (1.,))):
            plateau = max(rise+80., last+150.+extension)
            merge = min(plateau+850., self.line.total-station-130.)
            if merge-plateau < 315.:
                continue
            nodes = self._samples(station, station+merge)
            if escape:
                # Replace the uniform prefix instead of stacking two almost
                # coincident grids. Retain the actual reference vertices.
                knots = [x for x in self.line.ends if station < x < station+rise]
                count = min(int(np.ceil(rise/6.)), 161 - len(knots) - int(np.sum(nodes >= station+rise)))
                if count <= 0 or rise/count > 12.:
                    continue
                nodes = np.unique(np.r_[np.linspace(station, station+rise, count, endpoint=False),
                                        knots, nodes[nodes >= station+rise]])
            if anchor:
                locked = [station+anchor]
                if old is not None:
                    locked.extend(old.stations[(old.stations>station) & (old.stations<station+anchor)])
                nodes = np.unique(np.r_[nodes, locked])
            if len(nodes) > 161:
                continue
            base = self._base(nodes)
            # A pointwise normal can fold a shoulder back on itself on
            # the inside of an ordinary corner. Spread the change of
            # heading over a stride arc comparable to the bypass width.
            tangent = self._base(nodes+330.)-self._base(nodes-330.)
            length = np.maximum(.01, np.hypot(tangent[:, 0], tangent[:, 1]))
            normal = np.column_stack([-tangent[:, 1]/length, tangent[:, 0]/length, np.zeros_like(length)])
            d = nodes-station
            up = np.ones_like(d) if contact else _smooth((d-anchor)/(rise-anchor))
            if escape:
                up = np.sin(.5*np.pi*np.minimum(1., d/rise))
            if not contact:
                # Carry the previous choice right up to the blend. Never
                # straighten an already committed corner into an obstacle.
                source = _at(nodes, old.stations, old.xyz) if old is not None else base.copy()
                if old is not None:
                    source[nodes >= old.merge] = base[nodes >= old.merge]
                source += (feet-source[0])*(1.-_smooth(d/min(300., rise)))[:, None]
                base = source+(base-source)*up[:, None]
            down = 1.-_smooth((d-plateau)/(merge-plateau))
            tail = self._samples(nodes[-1], min(self.line.total, nodes[-1]+PREVIEW_CM))[1:]
            rest = self._base(tail) if len(tail) else np.empty((0, 3))
            for taper in tapers:
                blend = up*down*(1.-(1.-taper)*_smooth((d-rise)/max(plateau-rise, 300.)))
                for width in widths:
                    if contact and width < 265:
                        continue
                    for sign in (1, -1):
                        offset = sign*width
                        xyz = base + normal*(blend*offset)[:, None]
                        along = nodes
                        count = 0
                        if contact:
                            # This is geometry only. No gait or key is requested.
                            shoulder = xyz[0].copy()
                            shoulder[:2] += np.asarray(direction)*175.
                            count = max(2, int(dist(feet, shoulder)/30)+1)
                            retreat = np.linspace(feet, shoulder, count, endpoint=False)
                            t = np.arange(count) / count
                            retreat[:, :2] += (t*(1.-t)*320.)[:, None]*direction
                            bend = np.linspace(shoulder, xyz[0], 6, endpoint=False)
                            xyz = np.vstack((retreat, bend, xyz))
                            along = np.r_[np.full(count+6, station), nodes]
                        delta = np.diff(xyz[:, :2], axis=0)
                        steps = np.hypot(delta[:, 0], delta[:, 1])
                        if (steps.max() > 75 or np.any(steps < .001) or len(xyz) > 161
                                or np.any((delta[-(len(nodes)-1):]*tangent[:-1, :2]).sum(axis=1) <= 0)):
                            continue
                        change = 280 if old and old.offset*sign < 0 else 0
                        arc = np.r_[0., np.cumsum(steps)]
                        cost = arc[-1]-merge+width*.29+change
                        options.append((cost, xyz, arc, along, offset, count, tail, rest))
        if not options:
            return []
        # One vectorized prediction per vehicle for all alternatives. Stopping,
        # restarting, tram and intersection traffic use the same comparison.
        xyz = np.vstack([item[1] for item in options])
        seconds = delay+np.concatenate([item[2] for item in options])/speed
        risk = self._forecast(vehicles, xyz, seconds, delay, player)
        critical = self._critical(vehicles, risk, seconds)
        rankings = []
        road = [i for i, v in enumerate(vehicles) if v.kind == "road"]
        car_gap = np.min(critical[road], axis=0) if road and contact is None else None
        first = 0
        for cost, xyz, arc, along, offset, count, tail, rest in options:
            sl = slice(first, first+len(xyz))
            first = sl.stop
            margin = self._gap(critical[:, sl], arc, contact_index, count)
            if margin <= 0:
                continue
            # Prefer avoiding a potential conflict past the reliable horizon,
            # but never treat every branch at the next junction as occupied now.
            warn = ((risk[:, sl] <= 0.) & (seconds[sl] > COMMIT_S) &
                    (seconds[sl] <= 5.) & (arc <= PREVIEW_CM))
            penalty = 0.
            if warn.any():
                penalty = 180. + .45 * min(500., -float(risk[:, sl][warn].min()))
            # Several widths can start with the same small gap at our feet.
            # Compare their later clearance too, so a tight return cannot
            # beat a wider, equally smooth route just by starting close.
            future = (arc > 200.) & (arc <= PREVIEW_CM)
            room = float(critical[:, sl][:, future].min(initial=np.inf))
            score = cost-min(90., margin)*.52-min(90., room)*.68+penalty
            if car_gap is not None:
                # The first part of each curve shares the same feet. Prefer
                # a wider pass once the alternatives have actually diverged.
                if preferred_gap is not None:
                    # A comfort-only turn has to earn its extra distance.
                    # Compare all cars across the same approach interval.
                    check = (arc >= 280.) & (arc <= COMMIT_CM)
                    if car_gap[sl][check].min(initial=np.inf) < preferred_gap:
                        continue
                close = car_gap[sl][future]
                if len(close):
                    deficit = np.maximum(0., ROAD_SPACE_CM-close)
                    score += 1.6*float(deficit.max()) + float(deficit.mean())
            rankings.append((score, xyz, along, offset, count, tail, rest))
        selected = []
        for score, xyz, along, offset, count, tail, rest in sorted(rankings, key=lambda x: x[0])[:16]:
            line = np.vstack((xyz, rest))
            selected.append(Detour(np.r_[along, tail], _lengths(line), line, along[-1],
                                   offset, count, direction, float(score)))
        return selected


def _separating(clearance, run):
    return bool(np.all(clearance >= np.minimum(0., clearance[0]+.11*run)-1.) and clearance[-1] > 0)


def _departure(feet, contact):
    x, y, _, yaw = contact.poses[0]
    c, s = cos(radians(yaw)), sin(radians(yaw))
    dx, dy = feet[0]-x, feet[1]-y
    u, v = c*dx+s*dy, -s*dx+c*dy
    if abs(u)-contact.extent[0] >= abs(v)-contact.extent[1]:
        return (c, s) if u >= 0 else (-c, -s)
    return (-s, c) if v >= 0 else (s, -c)
