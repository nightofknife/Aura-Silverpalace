"""Choose walkable pickup positions, including roof access from free world pins."""
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
import json
from math import atan2, cos, dist, isfinite, sin, tau
from pathlib import Path

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .device_navigation import MODES, controlled, feet
from .fast_travel import FastTravelOptions
from .interaction_map import HookMap
from .material_grab import MAX_RANGE_CM, SNAIL, high_target
from .material_sight import Scene
from .motion_sampler import check_navigation_combat


SAND = 41030002
CORE = 41030003
TRANSFER_LIMIT = 4
# A search limit for contact candidates, not an inferred pickup radius.
CONTACT_SEARCH_CM = 200


@dataclass(frozen=True)
class Approach:
    feet: tuple
    region: int
    remote: bool


@dataclass(frozen=True)
class Trip:
    goal: Approach
    pin: int | None
    links: tuple
    seconds: float
    alternatives: tuple = ()


def in_reach(center, xyz):
    horizontal = dist(center[:2], xyz[:2])
    return (80 <= horizontal and dist(center, xyz) <= MAX_RANGE_CM
            and abs(xyz[2]-center[2]-45) <= 2*horizontal)


def _layers(nav, hits, resolve_layers):
    if not hits:
        return
    if all(abs(h["feet_cm"][2]-hits[0]["feet_cm"][2]) <= 5 for h in hits):
        yield hits[0]
    elif resolve_layers:
        # The same XY can contain a roof and a street. Only consider a layer
        # that can be uniquely located at its *own* foot height.
        for hit in hits:
            actual = nav.locate(hit["feet_cm"])
            if actual.get("status") == "ok" and actual["surface"] == hit["surface"]:
                yield hit


def positions(nav, point, origin, *, remote, resolve_layers=False, height=192., refine=False, check=None):
    # Contact materials can be on props above the walking mesh. Sand typically
    # sits on top of a chimney, so look for an offset, not a floor below it.
    x, y, z = point.xyz
    if point.item == SNAIL and remote:
        return
    if remote:
        radii, depth, above, count = (520, 350, 700, 810, 230, 950, 1100), MAX_RANGE_CM+height/2, 380, 16
        if refine:
            radii, count = range(120, 1141, 60), 72
    else:
        radii = (0, 85, 115, 155, 210) if point.item == CORE else (85, 0, 115, 155, 210)
        depth, above, count = (310 if point.item == CORE else 220), 45, 12
    step = tau/count
    start = round(atan2(origin[1]-y, origin[0]-x)/step)
    high = []
    for radius in radii:
        for i in range(count if radius else 1):
            if check and i % 12 == 0:
                check()
            angle = (start + (i+1)//2 * (-1 if i % 2 else 1))*step
            xy = (x+round(radius*cos(angle)), y+round(radius*sin(angle)))
            col = nav.surfaces([*xy, z], snap_z_cm=depth)
            if col.get("status") != "ok":
                continue
            hits = [c for c in col["candidates"] if -depth <= c["offset_cm"][2] <= above]
            for hit in _layers(nav, hits, resolve_layers):
                pos = tuple(hit["feet_cm"])
                if dist(pos[:2], xy) > 1:
                    continue
                stance = Approach(pos, hit["region"], remote)
                if remote:
                    center = (*pos[:2], pos[2]+height/2)
                    if not in_reach(center, point.xyz) or dist(center, point.xyz) > MAX_RANGE_CM-25:
                        continue
                    if z-center[2] > 350:
                        high.append((atan2(z-center[2], radius), stance))
                        continue
                yield stance
    for _, stance in sorted(high, key=lambda pair: pair[0]):
        yield stance


def _hook_index(nav):
    # Optional local index. Never activate hooks from nearest coordinates.
    bundled = nav._data / "hook-map.json"
    if bundled.is_file():
        index = HookMap(bundled)
        if not all(index.meta[k] == nav.info[k] for k in ("map_id", "map_version", "mesh_revision")):
            raise TargetRuntimeError("material_hook_map", "钩索索引与步行地图版本不一致。")
        return index
    if (nav._data / "navigation-fixed-hooks-type2.json").is_file():
        # A legacy index carrying the same mesh revision may omit new hook types.
        return None
    directory = Path(__file__).resolve().parents[4] / "dist/silver_city"
    for name in ("fixed-hook-20261219/hook-map-v7-fixed.json", "pc-interaction-20261218/hook-map-v7.json"):
        path = directory / name
        if path.is_file():
            index = HookMap(path)
            if all(index.meta[k] == nav.info[k] for k in ("map_id", "map_version", "mesh_revision")):
                return index
    return None


def contact_approaches(nav, point, start, check, *, height, avoid=None):
    """Walk near the object, including when the character is already in grab range."""
    x, y, z = point.xyz
    desired = (x, y, z-height/2)
    check()
    column = nav.surfaces(desired, snap_xy_cm=CONTACT_SEARCH_CM, snap_z_cm=CONTACT_SEARCH_CM)
    # Projection onto every nearby polygon recovers narrow edges that a
    # regular ring may miss. Interior points give the walker room to brake.
    goals = [Approach(tuple(hit["feet_cm"]), hit["region"], False)
             for hit in column.get("candidates", ()) if column.get("status") == "ok"]
    goals.extend(positions(nav, point, start, remote=False, resolve_layers=True, height=height))
    ranked = []
    seen = set()
    for goal in goals:
        check()
        pos = goal.feet
        gap = dist(pos, desired)
        if (gap > CONTACT_SEARCH_CM or pos in seen or high_target(point, pos[2], height)
                or (avoid is not None and dist(pos, avoid) < 45)):
            continue
        seen.add(pos)
        hit = nav.locate(pos)
        if hit.get("status") != "ok" or hit.get("region") != goal.region:
            continue
        # A point just inside the mesh is preferable to the exact rim when
        # it still puts the character within about a metre of the pickup.
        edge = any(nav.locate((pos[0]+dx, pos[1]+dy, pos[2])).get("status") != "ok"
                   for dx, dy in ((18, 0), (-18, 0), (0, 18), (0, -18)))
        cost = gap + (22 if edge and gap < 100 else 0)
        ranked.append(((cost, dist(start, pos)), goal))
    if not ranked:
        return [], "no_contact_stance"
    return [g for _, g in sorted(ranked, key=lambda row: row[0])], None


def visible_approaches(nav, point, start, grade_at, check, *, height, avoid=None, refine=False):
    """Check both sides of each obstacle before deduplicating any walk regions."""
    choices = []
    seen = set()
    if (avoid is None and high_target(point, start[2], height)
            and in_reach((*start[:2], start[2]+height/2), point.xyz)):
        grade = grade_at(start)
        if grade:
            current = nav.locate(start)
            if current.get("status") == "ok":
                # The current stance wins ties, but a wider view wins over it.
                choices.append(((-grade, 0), Approach(tuple(start), current["region"], True)))
                seen.add(tuple(start))
    for goal in positions(nav, point, start, remote=True, resolve_layers=True, height=height,
                          refine=refine, check=check):
        check()
        feet = goal.feet
        if feet in seen or (avoid is not None and dist(feet, avoid) < 150):
            continue
        if not high_target(point, feet[2], height):
            continue
        seen.add(feet)
        if dist(start, feet) <= 35:
            continue
        grade = grade_at(feet)
        if not grade:
            continue
        radius = dist(feet[:2], point.xyz[:2])
        score = dist(start, feet) + abs(radius-450)*.6 + max(0, 300-radius)*2
        choices.append(((-grade, score), goal))
    if not choices:
        # Only a high object with sampled but obstructed sight lines needs
        # the tighter fan. Do not spend a second pass on low pickups.
        if seen and not refine:
            return visible_approaches(nav, point, start, grade_at, check,
                                      height=height, avoid=avoid, refine=True)
        return [], "no_visible_stance" if seen else "no_surface"
    return [goal for _, goal in sorted(choices, key=lambda row: row[0])], None


def with_alternatives(trip, candidates):
    """Keep distinct sight-checked walking goals in the same local region."""
    if trip.links:
        return trip
    goals = [trip.goal.feet]
    for option in candidates:
        if (option.region == trip.goal.region and option.remote == trip.goal.remote
                and all(dist(option.feet, pos) >= 100 for pos in goals)):
            goals.append(option.feet)
            if len(goals) == 4:
                break
    return replace(trip, alternatives=tuple(goals[1:]))


def _options(devices):
    return dict(grounded=True, route_style="short", capabilities=list(devices),
                max_transfers=TRANSFER_LIMIT, **{MODES[k]: "estimated" for k in devices})


class Access:
    """Reject impossible component pairs only. A positive match still needs a directed preview."""
    def __init__(self, nav, devices):
        self.components = {}
        self.edges = defaultdict(list)
        self.cache = {}
        self.devices = devices
        self.observed = set()
        path = nav._data / "navigation-regions.json"
        if not path.is_file():
            return
        data = json.loads(path.read_bytes())
        if data["mesh_revision"] != nav.info["mesh_revision"] or len(data["regions"]) != nav.info["regions"]:
            return
        links = []
        for kind in devices:
            catalog = getattr(nav, MODES[kind])()
            if catalog["status"] != "ok":
                return
            links.extend(catalog["links"])
            self.observed.update(link["link_id"] for link in catalog["links"]
                                 if link.get("evidence") == "pc_observed")
        refs = {link[end] for link in links for end in ("from_surface", "to_surface")}
        surfaces = {}
        for row in data["regions"]:
            self.components[row["region"]] = row["component"]
            for ref in row["surfaces"]:
                if ref in refs:
                    surfaces[ref] = row["component"]
        if len(surfaces) != len(refs):
            self.components.clear()
            return
        for link in links:
            self.edges[surfaces[link["from_surface"]]].append((surfaces[link["to_surface"]], link["kind"]))

    def reachable(self, component, devices):
        key = component, devices
        if key not in self.cache:
            found = frontier = {component}
            for _ in range(TRANSFER_LIMIT):
                frontier = {v for u in frontier for v, kind in self.edges.get(u, ()) if kind in devices} - found
                if not frontier:
                    break
                found = found | frontier
            self.cache[key] = found
        return self.cache[key]

    def modes(self, source, target):
        a, b = self.components.get(source), self.components.get(target)
        if a is None or b is None:
            return self.devices
        if a == b:
            return ()
        rapid = ("SMRapidAscent", "SMRapidDescent")
        if b in self.reachable(a, rapid):
            return rapid
        return self.devices if b in self.reachable(a, self.devices) else None


def choose(nav, candidates, start, pins, access, check, *, avoid=None):
    """Compare physical approach regions first. Preview never moves the player."""
    travel = FastTravelOptions()
    anchors = [(None, start, 0.)] + [
        (key, pos, travel.seconds + travel.min_saving) for key, pos in pins.items()
        if dist(start, pos) > 150
    ]
    regions = {pin: nav.locate(pos).get("region") for pin, pos, _ in anchors}
    seen = set()
    tried = False
    for goal in candidates:
        check()
        if goal.region in seen or (avoid is not None and dist(avoid, goal.feet) < 150):
            continue
        seen.add(goal.region)
        tried = True
        best = None
        for pin, origin, overhead in sorted(anchors, key=lambda a: dist(a[1], goal.feet)/700 + a[2]):
            check()
            devices = access.modes(regions[pin], goal.region)
            if devices is None:
                continue
            if best and overhead + (0 if devices else dist(origin, goal.feet)/710) >= best.seconds:
                continue
            if pin is None and dist(origin, goal.feet) <= 20:
                return Trip(goal, None, (), 0.), None
            r = nav.preview(origin, goal.feet, **_options(devices))
            # A broken final corridor rejects this placement, not the
            # entire region. Try the next placement even on the same floor.
            if r.get("reason") == "incomplete_corridor" or r.get("endpoint") == "goal":
                seen.discard(goal.region)
            if (r.get("status") != "ok" and devices != access.devices
                    and access.edges.get(access.components.get(regions[pin]))):
                # Weak components may contain a one-way walk. A shortcut can still connect them.
                devices = access.devices
                r = nav.preview(origin, goal.feet, **_options(devices))
            cost = r.get("estimated_seconds")
            if (r.get("status") != "ok" or r.get("preview") is not True
                    or type(cost) not in (int, float) or not isfinite(cost) or cost < 0):
                continue
            links = tuple(r["links"])
            if len(links) > TRANSFER_LIMIT or any(k.partition("|")[0] not in devices for k in links):
                continue
            if not best or cost+overhead < best.seconds:
                best = Trip(goal, pin, links, cost+overhead)
            if pin is None and cost <= travel.seconds:
                break
        if best:
            return best, None
    return None, "navigation_no_route" if tried else "no_surface"


class MaterialNavigator:
    def __init__(self, session, nav, guard):
        self.session, self.nav, self.guard = session, nav, guard
        self.hooks = _hook_index(nav)
        self.devices = tuple(MODES) if self.hooks else ("SMRapidAscent", "SMRapidDescent")
        self.access = Access(nav, self.devices)
        self.pins = None
        self.previous = {}
        self.contact_attempted = set()
        self.height = None

    @cached_property
    def scene(self):
        return Scene.open(self.nav, self.guard.check_manual_keys)

    def stand(self):
        sampler = self.session.motion_sampler(interaction=True, timeout_ms=400)
        stable = 0
        for state in sampler.stream(hz=20, duration_ms=2500):
            self.guard.check_manual_keys()
            check_navigation_combat(state, "materials")
            if state["sample"].get("generation") != self.guard.service["generation"]:
                raise TargetRuntimeError("material_session", "采集过程中桥接已改变。")
            stable = stable+1 if controlled(state) and state["world"].get("in_combat") is False else 0
            if stable >= 3:
                pos = feet(state)
                # The live pawn location is the centre of the scaled capsule.
                # Take both coordinates from the same stationary frame.
                center = state["pose"].get("character_xyz_cm")
                if not center or len(center) != 3 or not isfinite(center[2]) or center[2] <= pos[2]:
                    raise TargetRuntimeError("material_height", "未能测量角色碰撞体高度。")
                self.height = 2*(center[2]-pos[2])
                return pos
        raise TargetRuntimeError("material_control", "无法确认角色在主世界停稳。")

    def visible(self, point, feet, *, prefer_open=False):
        if not high_target(point, feet[2], self.height):
            return False
        grade = self.scene.target(point).grade(feet, self.height)
        return grade == 3 if prefer_open else grade > 0

    def candidates(self, point, start, *, remote=False):
        if self.height is None:
            raise TargetRuntimeError("material_height", "选点前需要确认角色高度。")
        if not remote:
            return contact_approaches(self.nav, point, start, self.guard.check_manual_keys,
                                      height=self.height, avoid=self.previous.get(point.id))
        if point.item == SNAIL or point.id in self.contact_attempted:
            return [], "no_contact_stance"
        return visible_approaches(self.nav, point, start, lambda p: self.scene.target(point).grade(p, self.height),
                                  self.guard.check_manual_keys, height=self.height, avoid=self.previous.get(point.id))

    def _anchors(self):
        if self.pins is None:
            snapshot = self.session.fast_travel_points(self.nav)
            if (not snapshot["ready"] or snapshot["map_id"] != "SP_OW_Main"
                    or snapshot["generation"] != self.guard.service["generation"]):
                raise TargetRuntimeError("material_pins", "未确认当前主世界传送点。")
            self.pins = {p["id"]: p["feet_cm"] for p in snapshot["points"]
                         if p["unlocked"] is True and p["surface"] is not None}
        return self.pins

    def plan(self, point, start):
        self.guard.check_manual_keys()
        # A reachable walk-up wins even if the current street has a good
        # view of the object on the next floor. Never mix the two modes.
        reason = "no_contact_stance"
        for remote in (False, True):
            candidates, why = self.candidates(point, start, remote=remote)
            if not candidates:
                if why == "no_visible_stance" and reason != "navigation_no_route":
                    reason = why
                continue
            trip, reason = choose(self.nav, candidates, start, self._anchors(), self.access, self.guard.check)
            if trip:
                if not trip.goal.remote:
                    self.contact_attempted.add(point.id)
                self.previous[point.id] = trip.goal.feet
                return with_alternatives(trip, candidates), None
        return None, reason

    def _walk(self, goal, links=(), *, on_event=None):
        devices = tuple(dict.fromkeys(k.partition("|")[0] for k in links))
        # Evidence is directional and belongs to this bundle, never to the
        # entire hook type or a transient in-game prompt number.
        mode = "observed" if all(link in self.access.observed for link in links) else "estimated"
        self.guard.check_manual_keys()
        result = self.session.navigate(
            self.nav, goal, devices=devices, hook_map=self.hooks if links else None,
            via_devices=links or None, mode=mode, max_transfers=len(links),
            local_avoidance=True, fast_travel=False, auto_combat=True,
            timeout_ms=300000, record=False, on_event=on_event)
        if (result.get("ok") is not True or result.get("stationary") is not True
                or result.get("background") is not True or result.get("system_input") is not False):
            raise TargetRuntimeError("material_stop", "未确认后台导航已停稳。")

    def travel(self, trip, start, *, on_event=None):
        self.guard.check_manual_keys()
        if trip.pin is not None:
            self.session.fast_travel(self.nav, trip.pin)
            start = self.stand()
        # Submit one ordered trip from the actual landing. DeviceTravel owns
        # approach, prompt validation, contact recovery and post-flight replans.
        if trip.links or not trip.alternatives:
            if trip.links or dist(start, trip.goal.feet) > 20:
                self._walk(trip.goal.feet, trip.links, on_event=on_event)
            return

        # Only retry a rejected *initial* plan. Never replay an interrupted
        # walk, a device input, or a teleport to try an alternate stance.
        for index, goal in enumerate((trip.goal.feet, *trip.alternatives)):
            if dist(start, goal) <= 20:
                return
            rejected_before_motion = None

            def observe(event):
                nonlocal rejected_before_motion
                if rejected_before_motion is None and event["stage"] == "plan":
                    route = event["route"]
                    rejected_before_motion = (route.get("status") == "coverage_unknown"
                                              and route.get("reason") == "no_feasible_prediction")
                if on_event:
                    on_event(event)

            try:
                self._walk(goal, on_event=observe)
                return
            except TargetRuntimeError as exc:
                if (exc.code != "navigation_no_route" or not rejected_before_motion
                        or exc.detail.get("submitted_link_ids") or index == len(trip.alternatives)):
                    raise
                self.guard.check_manual_keys()
