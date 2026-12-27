"""PC stair landings missing from the walking mesh. A candidate never authorizes a crossing."""
from __future__ import annotations

from dataclasses import dataclass
from math import cos, dist, isfinite, radians, sin

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import feet, first_leg
from .ground_path import GroundPath, geometry
from .interaction_landing import _xyz
from .navigation_arrival import overrun_path, walk_back


# Both pairs of slopes in this export stop at the same unbaked corner.
# Their coordinate frame follows the handrails. Do not extend to another mesh.
_MESH = "050cf0d463106a76454c5a264c6062d62edad436c4b11eecd0a1c3960e4fe8a7"
_LOWER, _UPPER = 5158002, 5117054
_MARKER = (117053.71, 114691.81, 33537.39)
_COS, _SIN = cos(.0465), sin(.0465)


def _fail(reason, **detail):
    raise TargetRuntimeError("navigation_landing_unverified", "Stair landing not confirmed.",
                             dict(reason=reason, **detail))


@dataclass(frozen=True)
class _Stairs:
    key: str
    x: float
    y: float
    sign: int

    def point(self, along, back, dz=0.):
        return (self.x + _COS*along - self.sign*_SIN*back,
                self.y + _SIN*along + self.sign*_COS*back, 32799.2+dz)

    def turn(self):
        # One rounded centre line, not individual stops at the stair edges.
        return tuple(self.point(155*(1-cos(a)), 155*(1-sin(a))) for a in
                     map(radians, (0, 22.5, 45, 67.5, 90)))


_STAIRS = (_Stairs("watch_north", 116145., 116423., -1),)


def _matches(nav):
    return nav.info.get("map_id") == "SP_OW_Main" and nav.info.get("mesh_revision") == _MESH


def _anchor(nav, candidate, region):
    hit = nav.locate(candidate, snap_z_cm=40)
    actual = hit.get("feet_cm")
    if (hit.get("status") != "ok" or hit.get("region") != region or not _xyz(actual)
            or dist(candidate[:2], actual[:2]) > .5 or abs(candidate[2]-actual[2]) > 40):
        _fail("anchor", candidate_cm=candidate)
    return tuple(actual)


def _endpoints(nav, stairs):
    stage = _anchor(nav, stairs.point(0, 1050, -355), _LOWER)
    goal = _anchor(nav, (_MARKER[0]+130, *_MARKER[1:]), _UPPER)
    return stage, goal


def approaches(nav, marker_cm):
    """Possible approaches for a disconnected target. Check the lower walk separately."""
    if not _xyz(marker_cm) or dist(marker_cm, _MARKER) > 2 or not _matches(nav):
        return []
    result = []
    for stairs in _STAIRS:
        try:
            stage, goal = _endpoints(nav, stairs)
        except TargetRuntimeError as exc:
            if exc.code != "navigation_landing_unverified":
                raise
            continue
        result.append(dict(landing=stairs.key, stage_cm=stage, goal_cm=goal,
                           seconds=14. if stairs.sign == -1 else 15.6))
    return result


def _flight(nav, start, end, *, final=False):
    route = nav.plan(start, end, grounded=True, capabilities=[], route_style="fastest" if final else "short",
                     camera_yaw=2.66, character_yaw=2.66, camera_pitch=-10.)
    if route.get("status") != "ok" or len(route["segments"]) != 1:
        _fail("flight", start_cm=start, end_cm=end, status=route.get("status"), cause=route.get("reason"))
    path, _ = first_leg(route, nav)
    if not path.heights_cm or dist(path.points_cm[-1], end) > .5:
        _fail("profile")
    return path


def _candidate(nav, stairs, position, *, descending=False):
    stage, goal = _endpoints(nav, stairs)
    approach = goal if descending else stage
    if not _xyz(position) or dist(position[:2], approach[:2]) > 55 or abs(position[2]-approach[2]) > 35:
        _fail("not_at_stairs", expected_cm=approach, feet_cm=position)
    base = _anchor(nav, position, _UPPER if descending else _LOWER)
    lower = _anchor(nav, stairs.point(0, 215, -25), _LOWER)
    upper = _anchor(nav, stairs.point(215, 0, 35), _UPPER)
    exit_cm = _anchor(nav, stairs.point(825, 0, 299), _UPPER)
    if descending:
        # Query all three directed walks again from the actual upper pose.
        head = _flight(nav, base, exit_cm, final=True)
        incoming = _flight(nav, exit_cm, upper)
        outgoing = _flight(nav, lower, stage)
        if dist(head.points_cm[-1], incoming.points_cm[0]) > .5:
            _fail("split_entry")
        link = (incoming.points_cm[-1], *reversed(stairs.turn()), outgoing.points_cm[0])
        join = tuple((a[2], b[2]) for a, b in zip(link, link[1:]))
        heights = (*head.heights_cm, *incoming.heights_cm, *join, *outgoing.heights_cm)
        points = (*head.points_cm, *incoming.points_cm[1:], *link[1:-1], *outgoing.points_cm)
        return GroundPath(points, revision=outgoing.revision, allow_grade=True,
                          includes_start=True, heights_cm=heights), link
    incoming = _flight(nav, base, lower)
    outgoing = _flight(nav, upper, exit_cm)
    tail = _flight(nav, exit_cm, goal, final=True)
    link = (incoming.points_cm[-1], *stairs.turn(), outgoing.points_cm[0])
    if dist(outgoing.points_cm[-1], tail.points_cm[0]) > .5:
        _fail("split_exit")
    join = tuple((a[2], b[2]) for a, b in zip(link, link[1:]))
    heights = (*incoming.heights_cm, *join, *outgoing.heights_cm, *tail.heights_cm)
    points = (*incoming.points_cm, *link[1:-1], *outgoing.points_cm, *tail.points_cm[1:])
    return GroundPath(points, revision=tail.revision, allow_grade=True, includes_start=True, heights_cm=heights), link


def _on_landing(stairs, xyz):
    x, y, z = xyz
    dx, dy = x-stairs.x, y-stairs.y
    a = dx*_COS+dy*_SIN
    b = (-dx*_SIN+dy*_COS)*stairs.sign
    return -80 <= a <= 205 and -80 <= b <= 205 and min(a, b) < 112 and abs(z-32799.2) <= 40


def _landing_validator(nav, stairs, path):
    """Validate each rolling window on the full surveyed walk, in either direction.

    The last planned flight only owns the last mesh corridor. Both flights
    still require swept mesh checks. Only the live-checked intermediate
    landing can connect them, within the same tolerance as the pilot replay.
    """
    legs = geometry(path, path.points_cm[0])[0][1:]
    def project(p):
        along = 0.
        best = None
        for leg in legs:
            left, _, error = leg.project(p)
            if error <= 70 and (best is None or error < best[0]):
                best = (error, along + min(leg.length, max(0., leg.length-left)), leg.height_at(left))
            along += leg.length
        if best is None or abs(best[2]-p[2]) > 40:
            return None
        return best[1]

    def validate(revision, feet_cm, traces):
        if revision != path.revision or not _matches(nav):
            return dict(status="discard_stale")
        if not _xyz(feet_cm) or not 1 <= len(traces) <= 16:
            return dict(status="invalid_request")
        for index, trace in enumerate(traces):
            if not 6 <= len(trace) <= 480 or len(trace) % 3:
                return dict(status="invalid_request")
            points = [feet_cm, *(trace[i:i+3] for i in range(0, len(trace), 3))]
            if not all(_xyz(q) for q in points):
                return dict(status="invalid_request")
            if any(dist(a[:2], b[:2]) > 80 for a, b in zip(points, points[1:])):
                continue
            stations = [project(p) for p in points]
            if None in stations or any(b < a-5 for a, b in zip(stations, stations[1:])):
                continue
            heights = []
            i = 0
            while i < len(points):
                if _on_landing(stairs, points[i]):
                    heights.append(32799.2)
                    i += 1
                    continue
                j = i+1
                while j < len(points) and not _on_landing(stairs, points[j]):
                    j += 1
                result = nav.ground_trace(revision, points[i:j])
                if result.get("status") == "blocked":
                    break
                zs = result.get("heights_cm", ())
                if (result.get("status") != "ok" or result.get("route_revision") != revision
                        or result.get("mesh_revision") != _MESH):
                    return dict(status="discard_stale")
                if (result.get("start_region") not in (_LOWER, _UPPER)
                        or result["start_region"] != result.get("end_region") or len(zs) != j-i
                        or any(not isfinite(z) or abs(q[2]-z) > 40 for q,z in zip(points[i:j], zs))):
                    break
                heights.extend(zs)
                i = j
            else:
                if all(_on_landing(stairs, p) for p in points):
                    # Even a short window inside the survey must belong to
                    # the current route, whose first anchor is on the mesh.
                    anchor = nav.ground_trace(revision, [path.points_cm[0]])
                    if (anchor.get("status") != "ok" or anchor.get("route_revision") != revision
                            or anchor.get("mesh_revision") != _MESH):
                        return dict(status="discard_stale")
                return dict(status="ok", route_revision=revision, index=index, heights_cm=heights[1:])
        return dict(status="blocked")
    return validate


def _confirm_curve(nav, stairs, path, pose, gait, check):
    from .navigation_time import MotionScorer

    if gait not in ("walk", "run"):
        _fail("gait")
    seed = (pose["yaw"], pose["pitch"], pose["character_yaw"], 0., 0., gait.title())
    prediction = MotionScorer(nav.actor, character=nav.character).replay(path, seed)
    if prediction["status"] != "reached" or prediction["peak_cm"] > 70:
        _fail("model", status=prediction["status"], peak_cm=prediction["peak_cm"])
    trace = prediction["trace"]
    for i in range(0, len(trace), 3):
        if i % 72 == 0:
            check()
        x, y, z = trace[i:i+3]
        # Only the surveyed corner and its two stair lips may bridge the gap.
        if _on_landing(stairs, (x, y, z)):
            continue
        hit = nav.locate([x, y, z], snap_z_cm=40)
        if hit["status"] != "ok" or hit["region"] not in (_LOWER, _UPPER):
            _fail("outside_landing", feet_cm=[x, y, z])
    return prediction


def cross_landing(session, nav, landing, *, check, on_event=None, descending=False):
    """Walk the surveyed turn in one direction after checking the origin and support."""
    from .device_travel import DeviceTravel
    from .stair_observation import check_support

    stairs = next((s for s in _STAIRS if s.key == landing), None)
    if not stairs or not _matches(nav) or type(descending) is not bool:
        _fail("mesh_or_landing")
    trip = DeviceTravel(session, nav, check=check, timeout_ms=45000, on_event=on_event,
                        max_transfers=0, local_avoidance=True)
    state = trip.stand()
    if state["world"].get("in_combat") is not False:
        _fail("world")
    origin = feet(state)
    trip.emit("start", state=state)
    path, _ = _candidate(nav, stairs, origin, descending=descending)
    prediction = _confirm_curve(nav, stairs, path, state["pose"], state["support"]["gait"], trip.check)
    points = [origin, *(stairs.point(a, b) for a in range(-150, 151, 50) for b in range(-150, 151, 50))]
    check_support(session.target.binding.pid, trip.generation, points, trip.check)
    fresh = trip.stand()
    if dist(feet(fresh), origin) > 10 or fresh["world"].get("in_combat") is not False:
        _fail("origin_changed")
    trip.emit("stair_landing", landing=landing, descending=descending, points_cm=path.points_cm,
              seconds=prediction["seconds"], peak_cm=prediction["peak_cm"])
    trip.walk(path, local_validator=_landing_validator(nav, stairs, path))
    return _finish(trip, path, landing, descending)


def _finish(trip, path, landing, descending):
    goal = path.points_cm[-1]
    passed = False
    for attempt in range(2):
        report = trip.walks[-1]
        actual = report["after"]["feet_xyz_cm"]
        err, dz = dist(actual[:2], goal[:2]), abs(actual[2]-goal[2])
        hit = trip.nav.locate(actual, snap_z_cm=path.tolerance_z_cm)
        if (not report["stationary"] or dz > path.tolerance_z_cm or hit.get("status") != "ok"
                or hit.get("region") != (_LOWER if descending else _UPPER)):
            _fail("end", feet_cm=actual, error_xy_cm=err, error_z_cm=dz)
        if err <= path.radius_cm:
            break
        back = None if attempt else overrun_path(trip.nav, path, report, actual)
        if back is None:
            _fail("end", feet_cm=actual, error_xy_cm=err, error_z_cm=dz)
        if descending:
            # The lower stand is a handoff. The next walk uses the actual feet.
            passed = True
            break
        trip.check_keys()
        if dist(feet(trip.stand()), actual) > 10:
            _fail("origin_changed")
        if walk_back(trip, path, back) is None:
            _fail("end", feet_cm=actual, error_xy_cm=err, error_z_cm=dz)
    return dict(ok=True, background=True, system_input=False, stationary=True, after=report["after"],
                walks=trip.walks, error_xy_cm=err, error_z_cm=dz, landing=landing, passed_through=passed)
