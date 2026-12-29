"""One swept, continuous ground walk through ordered contact pickup positions."""
from dataclasses import dataclass
from math import ceil, dist, isfinite

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .ground_path import GroundPath, geometry
from .ground_pilot import GROUND_ARRIVAL_Z_CM, GroundGoal
from .interaction_landing import _xyz
from .route_height import SPACING_CM


_MAP_KEYS = ("map_id", "map_version", "mesh_revision")


@dataclass(frozen=True)
class ProfiledPass(GroundPath):
    """An approach may enter the pickup region before the first contact."""
    entry_region: int | None = None
    approach_cm: float = 0.


def _identity(nav):
    # ground_trace and the initial worker greeting both include mesh.meta.
    identity = tuple(nav.info.get(k) for k in _MAP_KEYS)
    if identity[0] != "SP_OW_Main" or not all(identity):
        raise TargetRuntimeError("navigation_state_lost", "连续采集缺少主世界步行地图信息。")
    return identity


def _trace(nav, identity, revision, points):
    result = nav.ground_trace(revision, points)
    if not isinstance(result, dict):
        return None
    if (_identity(nav) != identity or result.get("status") == "discard_stale"
            or any(k in result and result[k] != expected for k, expected in zip(
                (*_MAP_KEYS, "route_revision"), (*identity, revision)))):
        raise TargetRuntimeError("navigation_state_lost", "连续采集期间步行地图或路线版本已变化。")
    heights = result.get("heights_cm")
    if (result.get("status") != "ok" or type(result.get("route_revision")) is not int
            or not all(k in result for k in _MAP_KEYS)
            or any(type(result.get(k)) is not int for k in ("start_region", "end_region"))
            or not isinstance(heights, (list, tuple)) or len(heights) != len(points)
            or any(type(z) not in (int, float) or not isfinite(z) or abs(z-p[2]) > GROUND_ARRIVAL_Z_CM
                   for p, z in zip(points, heights))):
        return None
    return result


def _sweep(nav, identity, revision, region, points, *, entry=None, before_contact=False):
    result = _trace(nav, identity, revision, points)
    if result is None:
        return None
    a, b = result["start_region"], result["end_region"]
    if a == b == region or a == entry and (b == region or before_contact and b == entry):
        return result["heights_cm"]
    return None


def join_profiled_walks(nav, walks, region, entry, check):
    """Use the native height knots, then re-sweep every edge on the last live revision."""
    if len(walks) < 2 or type(region) is not int or type(entry) is not int:
        return None
    identity = _identity(nav)
    revision = walks[-1].revision
    vertices = [walks[0].points_cm[0]]
    profiles = []
    approach_cm = 0.
    for index, walk in enumerate(walks):
        if (not walk.heights_cm or dist(vertices[-1], walk.points_cm[0]) > .5
                or walk.walk_step_cm != nav.info.get("walk_step_cm")):
            return None
        samples = [vertices[-1]]
        for b, heights in zip(walk.points_cm[1:], walk.heights_cm, strict=True):
            a = vertices[-1]
            n = len(heights)-1
            if not index:
                approach_cm += dist(a[:2], b[:2])
            samples.extend((a[0]+(b[0]-a[0])*i/n, a[1]+(b[1]-a[1])*i/n, heights[i])
                           for i in range(1,n))
            samples.append(b)
            vertices.append(b)
            profiles.append((a[2], *heights[1:]))
        # The original plan of each leg has been superseded. Only its geometry
        # is carried forward. No edge, including a joint, skips a live sweep.
        expected = entry if not index else region
        for start in range(0,len(samples)-1,160):
            check()
            window = samples[start:start+161]
            hit = _trace(nav, identity, revision, window)
            if (not hit or hit["start_region"] != expected or hit["end_region"] not in (expected, region)
                    or any(abs(h-p[2]) > .5 for h,p in zip(hit["heights_cm"], window))):
                return None
            expected = hit["end_region"]
        if expected != region:
            return None
    try:
        return ProfiledPass(vertices, revision=revision, includes_start=True, allow_grade=True,
                            heights_cm=tuple(profiles), walk_step_cm=nav.info.get("walk_step_cm"),
                            entry_region=entry, approach_cm=approach_cm)
    except ValueError:
        return None


def build_pass_path(nav, revision, points, region, *, on_blocked=None):
    """Check every chord on the active mesh without committing another plan."""
    identity = _identity(nav)
    if (type(revision) is not int or not 0 < revision < 2**53 or type(region) is not int
            or not isinstance(points, (tuple, list)) or not 2 <= len(points) <= 2048):
        return None
    try:
        vertices = [GroundGoal(p).feet_cm for p in points]
    except ValueError:
        return None

    route, profiles = [], []
    for a, b in zip(vertices, vertices[1:]):
        length = dist(a[:2], b[:2])
        if not length:
            return None
        n = ceil(length / SPACING_CM)
        heights = []
        # The planner accepts 161 positions per sweep. Share one endpoint so
        # every edge (including the window boundary) is actually checked.
        for start in range(0, n, 160):
            samples = [tuple(x + (y-x)*i/n for x, y in zip(a, b))
                       for i in range(start, min(start+160, n) + 1)]
            zs = _sweep(nav, identity, revision, region, samples)
            if zs is None or (heights and abs(heights[-1]-zs[0]) > .5):
                if on_blocked is not None:
                    on_blocked(len(profiles))
                return None
            heights.extend(zs[1:] if heights else zs)
        if route:
            if abs(route[-1][2]-heights[0]) > .5:
                return None
            heights[0] = route[-1][2]
        else:
            route.append((*a[:2], heights[0]))
        route.append((*b[:2], heights[-1]))
        profiles.append(tuple(heights))
    try:
        return GroundPath(route, revision=revision, includes_start=True, allow_grade=True,
                          heights_cm=tuple(profiles), walk_step_cm=nav.info.get("walk_step_cm"))
    except ValueError:
        return None


def pass_validator(nav, path, region):
    """Validate rolling avoidance against all approved chords, including early legs."""
    identity = _identity(nav)
    legs = geometry(path, path.points_cm[0])[0][1:]

    def project(point):
        along = 0.
        best = None
        for leg in legs:
            left, _, error = leg.project(point)
            if error <= 70 and (best is None or error < best[0]):
                pos = along + min(leg.length, max(0., leg.length-left))
                best = error, pos, leg.height_at(left)
            along += leg.length
        if best is None or abs(point[2]-best[2]) > GROUND_ARRIVAL_Z_CM:
            return None
        return best[1:]

    def validate(revision, feet_cm, traces):
        if type(revision) is not int or revision != path.revision:
            return dict(status="discard_stale")
        if (not _xyz(feet_cm) or not isinstance(traces, (list, tuple)) or not 1 <= len(traces) <= 16
                or any(not isinstance(t, (list, tuple)) or not 6 <= len(t) <= 480 or len(t) % 3
                       for t in traces)):
            return dict(status="invalid_request")
        for index, trace in enumerate(traces):
            points = [feet_cm, *(trace[i:i+3] for i in range(0, len(trace), 3))]
            if not all(map(_xyz, points)):
                return dict(status="invalid_request")
            positions = [project(p) for p in points]
            if None in positions:
                continue
            # An avoidance arc may drift a few cm on a corner. Do not accept
            # a shortcut to a much later leg of a folded path.
            stations, levels = zip(*positions)
            steps = (dist(a[:2], b[:2]) for a, b in zip(points, points[1:]))
            if any(step > 80 or t < s-5 or t > s+2*step+5
                   for s, t, step in zip(stations, stations[1:], steps)):
                continue
            entry = None
            if isinstance(path, ProfiledPass) and stations[0] < path.approach_cm:
                entry = path.entry_region
            heights = _sweep(nav, identity, revision, region, points, entry=entry,
                             before_contact=entry is not None and stations[-1] < path.approach_cm)
            if heights is not None and all(abs(h-z) <= GROUND_ARRIVAL_Z_CM for h, z in zip(heights, levels)):
                return dict(status="ok", route_revision=revision, index=index, heights_cm=list(heights[1:]))
        return dict(status="blocked")

    return validate


def start_curve_clear(nav, path, region, origin):
    """Try the same stationary first window as LocalTraffic, without a live input lease."""
    from .local_path import LocalPlanner

    local = LocalPlanner(path, actor=getattr(nav, "actor", None),
                         character=getattr(nav, "character", "Munin"), surfaces=getattr(nav, "surfaces", None))
    validate = pass_validator(nav, path, region)
    player = dict(feet_cm=origin, velocity_cm_s=(0.,0.,0.))
    choice = local.plan(dict(player=player, game_s=0.), validate, vehicles=[])
    choice = local.verified(choice, player, validate, [], elapsed=0.)
    return choice.mode == "direct" and choice.window is not None
