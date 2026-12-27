"""Wider ground search for persistent obstacles outside the short rolling window."""
from __future__ import annotations

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, replace
from math import ceil, dist, isfinite

from .ground_path import GroundPath
from .public_traffic_prediction import is_stationary_bounds
from .traffic_forecast import TRACKING_MARGIN_CM


@dataclass(frozen=True)
class Bypass:
    path: GroundPath
    token: int
    detail: dict


def stationary_shapes(blockers, player):
    """Use the complete outer shape. Never turn a moving trajectory into a fixed wall."""
    shapes = []
    for b in blockers:
        if b.speed > 1. or getattr(b, "speed_pending", False):
            continue
        padding = TRACKING_MARGIN_CM + (48. if b.uncertain else 0.)
        pose, extent = b.poses[0], b.extent
        vehicle = b.kind in ("road", "tram")
        if is_stationary_bounds(b):
            pose = (*b.world_center_cm, 0.)
            w, h, z = b.world_half_cm
            extent = (w, h, -z, z)
            padding = b.margin_cm + float(b.restart_padding_cm(2.15))
        elif vehicle:
            padding += 43.*2.15**2
        gap = b.current_gap(player)
        # A late world AABB can be larger than its solid. Retreat monotonically
        # from that approximate bound only. Never grant entry, exempt related
        # shapes, or depart through a solid, a vehicle or another floor.
        approximate = b.kind == "object" and getattr(b, "source", None) == "public_world_aabb"
        escape = gap is not None and (gap > 0. or approximate and gap <= 0.)
        shapes.append(dict(pose=list(map(float, pose)), extent=list(map(float, extent)),
                           round=float(getattr(b, "rounding", 0.)), padding=padding, escape=bool(escape)))
    return shapes


def _anchors(line, conflict_cm):
    """Ordered candidate stations before the first action, never a nearest XY lookup."""
    begin = line.station + max(600., (conflict_cm or 0.)+280.)
    finish = min(line.total, line.station+7800.)
    stations = []
    at = begin
    while at < finish-100.:
        stations.append(at)
        at += 225. if at-line.station < 3100. else 425.
    stations.append(finish)
    # If a whole street is closed, a viable walk may only reconnect past
    # the next block. The long anchors use the portal graph, not a larger grid.
    for limit in (11500., 16500., 23000.):
        station = min(line.total, line.station + limit)
        if station > stations[-1] + .1:
            stations.append(station)
    for station in stations:
        index = min(bisect_left(line.ends, station), len(line.ends)-1)
        leg = line.legs[index]
        left = max(0., line.ends[index]-station)
        if left < 25.:
            left = 0.
        p = (leg.target[0]-left*leg.axis[0], leg.target[1]-left*leg.axis[1], leg.height_at(left))
        yield index, left, p


def _splice(path, line, anchor, result, actual):
    index, left, join = anchor
    coords = [tuple(p) for p in result["points_cm"]]
    heights = [tuple(z) for z in result["heights_cm"]]
    if (len(coords) < 2 or len(heights)+1 != len(coords) or not heights[-1] or
            any(len(p) != 3 or not all(isfinite(x) for x in p) for p in coords) or
            dist(coords[0][:2], actual[:2]) > .51 or abs(coords[0][2]-actual[2]) > 40 or
            dist(coords[-1][:2], join[:2]) > .01 or abs(coords[-1][2]-join[2]) > 12):
        raise ValueError("Invalid bypass seam")
    coords[-1] = join
    heights[-1] = (*heights[-1][:-1], join[2])
    if left:
        leg = line.legs[index]
        count = max(1, ceil(left/25))
        heights.append((join[2], *(leg.height_at(left*(1-j/count)) for j in range(1,count)), leg.target[2]))
        coords.append(leg.target)
    # geometry() includes the initial zero-length leg, so the leg index
    # denotes its target vertex, not the source of the corresponding chord.
    return replace(path, points_cm=(*coords, *path.points_cm[index+1:]),
                   heights_cm=(*heights, *path.heights_cm[index:]))


def find_bypass(nav, path, line, player, blockers, conflict_cm, *, token=None):
    """Build a new *local* reference, preserving the task, global revision, and final approach."""
    if not path.heights_cm or len(line.legs) != len(path.points_cm) or line.total-line.station < .5:
        return None, {"reason": "no_reference"}
    anchors = list(_anchors(line, conflict_cm))
    actual = player["feet_cm"]
    result = nav.local_bypass(path.revision, actual, [a[2] for a in anchors], stationary_shapes(blockers, player),
                              radius_cm=player["radius_cm"], height_cm=2*player["half_height_cm"], local_token=token)
    fields = ("status", "reason", "expanded", "grid_cm", "margin_cm", "local_token", "terrain", "closed_portals")
    detail = {k: result[k] for k in fields if k in result}
    if result.get("status") != "ok":
        return None, detail
    index = result.get("goal")
    if (result.get("route_revision") != path.revision or type(index) is not int or not 0 <= index < len(anchors)
            or type(result.get("local_token")) is not int or result["local_token"] <= (token or 0)):
        return None, {**detail, "reason": "invalid_search_reply"}
    try:
        candidate = _splice(path, line, anchors[index], result, actual)
    except (KeyError, ValueError, IndexError, TypeError):
        return None, {**detail, "reason": "invalid_height_profile"}
    detail.update(points_cm=result["points_cm"], from_station_cm=line.station,
                  join_station_cm=line.ends[anchors[index][0]]-anchors[index][1])
    return Bypass(candidate, result["local_token"], detail), detail


class BypassSearch:
    """One pending search, outside both the control and observation loops."""

    def __init__(self):
        self.job = self.executor = self.candidate = self.previous = None
        self.attempted = self.last_result = None
        self.source = None
        self.started = self.count = self.accepted = 0

    def close(self):
        if self.executor is not None:
            self.executor.shutdown(wait=True, cancel_futures=True)

    def consider(self, nav, path, line, player, blockers, choice, now, *, stopped, token):
        if not stopped or choice.reason not in ("no_clear_lane", "unverified_curve"):
            self.candidate = self.previous = None
            return
        issue = next((b for b in blockers if b.track == choice.track and b.kind == choice.kind), None)
        if choice.reason == "no_clear_lane" and (
                issue is None or issue.speed > 1 or getattr(issue, "speed_pending", False)
                or issue.uncertain and not is_stationary_bounds(issue)):
            self.candidate = self.previous = None
            return
        # Geometry identifies the same physical blockage across tracking-id
        # changes. A new location or a different obstacle permits a new try.
        key = (choice.kind, choice.reason, tuple(round(x/25) for x in player["feet_cm"]),
               tuple(round(x/10) for x in (*issue.poses[0], *issue.extent)) if issue else ())
        if self.candidate != key or self.previous is None or not 0 < now-self.previous <= .35:
            self.candidate, self.since, self.samples = key, now, 0
        self.previous = now
        self.samples += 1
        if (self.samples < 4 or now-self.since < .38 or key == self.attempted or self.count >= 12
                or self.job is not None or not callable(getattr(nav, "local_bypass", None))):
            return
        self.attempted = key
        self.count += 1
        if self.executor is None:
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SilverLocalSearch")
        self.started = now
        self.source = issue
        self.last_result = None
        self.job = self.executor.submit(find_bypass, nav, path, copy(line), player, tuple(blockers),
                                        choice.conflict_cm, token=token)

    def current(self, blockers):
        """Reconfirm the original body on the fresh post-search observation."""
        source = self.source
        return source is None or any(
            b.track == source.track and b.kind == source.kind and b.speed <= 1
            and not getattr(b, "speed_pending", False) and not b.uncertain
            and (not is_stationary_bounds(source) or is_stationary_bounds(b))
            and dist(source.poses[0], b.poses[0]) <= 5. and dist(source.extent, b.extent) <= 5.
            for b in blockers)

    def take(self, now, blockers):
        job, self.job = self.job, None
        result, detail = job.result()
        if not self.current(blockers):
            result, detail = None, dict(status="revoked", reason="obstacle_changed")
            self.attempted = self.candidate = self.previous = None
        self.last_result = {**detail, "solve_ms": round(1000*(now-self.started), 1)}
        if result:
            self.accepted += 1
        return result
